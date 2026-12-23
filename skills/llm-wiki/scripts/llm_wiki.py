#!/usr/bin/env python3
"""llm-wiki の機械的な定型作業を助ける同梱CLI。

Python 標準ライブラリのみで動く。既定は読み取り専用で報告だけを行い、
ファイルを書き換える操作は明示したときだけ行う。検証ゲートではない。
"""

from __future__ import annotations

import argparse
import codecs
import difflib
import fnmatch
import hashlib
import html
import http.client
import json
import os
import posixpath
import re
import shutil
import stat
import string
import subprocess
import sys
import tempfile
import unicodedata
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from urllib import request, error
from xml.etree import ElementTree as ET

LEDGER_ID_RE = re.compile(r"^## (S-\d+)\s*$")
FIELD_RE = re.compile(r"^- ([^:：]+)[:：]\s*(.*)$")
WIKILINK_RE = re.compile(r"(?<!!)\[\[([^\]]+)\]\]")
MD_LINK_RE = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)]+)\)")
REF_DEF_RE = re.compile(r"^[ \t]{0,3}\[([^\]]+)\]:\s*(<[^<>\n]+>|\S+)", re.MULTILINE)
REF_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\[([^\]]*)\]")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
HASH_RE = re.compile(r"\b([0-9a-fA-F]{64})\b")
URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def strip_code(text: str, *, preserve_offsets: bool = False, inline: bool = True) -> str:
    """コードブロックと、既定ではインラインコードを除く（行数は保つ）。"""
    out = []

    def blank(value: str) -> str:
        return " " * len(value) if preserve_offsets else ""

    in_fence = False
    fence_marker = ""
    fence_quote_depth = 0
    prev_blank = True
    list_indents: list[int] = []
    quote_depth = 0
    in_indented_code = False
    for line in text.splitlines():
        content = line.expandtabs(4)
        depth = 0
        while (prefix := re.match(r"^ {0,3}> ?", content)):
            content = content[prefix.end():]
            depth += 1
        if in_fence and depth < fence_quote_depth:
            in_fence = False
        if depth != quote_depth and content.strip():
            list_indents.clear()
            prev_blank = True
            in_indented_code = False
            quote_depth = depth
        if not content.strip():
            prev_blank = True
            out.append(blank(line))
            continue
        indent = len(content) - len(content.lstrip(" "))
        while list_indents and indent < list_indents[-1]:
            list_indents.pop()
        base_indent = list_indents[-1] if list_indents else 0
        if not in_fence and indent >= base_indent + 4 and (prev_blank or in_indented_code):
            in_indented_code = True
            prev_blank = False
            out.append(blank(line))
            continue
        in_indented_code = False
        item = re.match(r" *([-*+]|\d{1,9}[.)])( +)", content)
        if not in_fence and item and indent < base_indent + 4:
            padding = len(item.group(2))
            list_indents.append(item.end() if padding <= 4 else item.end(1) + 1)
            if padding > 4:
                in_indented_code = True
                prev_blank = False
                out.append(blank(line))
                continue
            content = content[item.end():]
        stripped = content.lstrip()
        fence = re.match(r"(`{3,}|~{3,})(.*)$", stripped)
        if fence:
            marker = fence.group(1)
            if not in_fence:
                in_fence, fence_marker = True, marker
                fence_quote_depth = depth
            elif marker.startswith(fence_marker) and not fence.group(2).strip():
                in_fence = False
            out.append(blank(line))
            continue
        if in_fence:
            out.append(blank(line))
            continue
        prev_blank = False
        out.append(line)
    if not inline:
        return "\n".join(out)
    return re.sub(r"(?<!`)(`+)(?!`)(?:(?!\n[^\S\n]*\n).)*?(?<!`)\1(?!`)",
                  lambda m: "\n".join(blank(part) for part in m.group().split("\n")),
                  "\n".join(out), flags=re.DOTALL)


def slugify(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text, flags=re.UNICODE)
    return text.replace(" ", "-")


def headings_of(text: str) -> set[str]:
    anchors: set[str] = set()
    counts: dict[str, int] = defaultdict(int)
    for line in strip_code(text, inline=False).splitlines():
        m = HEADING_RE.match(line)
        if not m:
            continue
        title = m.group(2).strip()
        anchors.add(title)
        slug = slugify(title)
        anchors.add(slug)
        if counts[slug]:
            anchors.add(f"{slug}-{counts[slug]}")
        counts[slug] += 1
    return anchors


def anchor_ok(anchor: str, anchors: set[str]) -> bool:
    anchor = unquote(anchor).strip()
    return anchor in anchors or slugify(anchor) in anchors


class Link:
    def __init__(self, source: Path, line: int, kind: str, target: str, anchor: str = "",
                 display: str | None = None, span: tuple[int, int] = (0, 0)):
        self.source = source
        self.line = line
        self.kind = kind  # wikilink / markdown
        self.target = target
        self.anchor = anchor
        self.display = display
        self.span = span


def extract_links(path: Path, text: str) -> list[Link]:
    clean = strip_code(text, preserve_offsets=True)
    links: list[Link] = []
    ref_defs = {m.group(1).strip().lower(): m.group(2) for m in REF_DEF_RE.finditer(clean) if not m.group(1).strip().startswith("^")}
    original_lines = text.splitlines()
    for lineno, line in enumerate(clean.splitlines(), 1):
        original = original_lines[lineno - 1]
        occupied = [m.span() for m in re.finditer(
            r"!\[\[[^\]]+\]\]|!\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])?", line)]

        for m in WIKILINK_RE.finditer(line):
            if m.start() and line[m.start() - 1] == "\\":
                continue
            if any(m.start() < end and start < m.end() for start, end in occupied):
                continue
            parts = re.split(r"\\?\|", original[m.start(1):m.end(1)], maxsplit=1)
            name, _, anchor = parts[0].partition("#")
            display = parts[1] if len(parts) == 2 else None
            links.append(Link(path, lineno, "wikilink", name.strip(), anchor.strip(), display, m.span()))
            occupied.append(m.span())
        for pattern in (MD_LINK_RE, REF_LINK_RE, re.compile(r"(?<!!)\[([^\]]+)\](?![\[(])")):
            if pattern is not MD_LINK_RE and REF_DEF_RE.match(line):
                continue
            for m in pattern.finditer(line):
                if any(m.start() < end and start < m.end() for start, end in occupied):
                    continue
                if pattern is MD_LINK_RE:
                    dest = m.group(2).strip()
                else:
                    label = m.group(1)
                    if pattern is REF_LINK_RE:
                        label = m.group(2) or label
                    label = label.strip().lower()
                    if label not in ref_defs or label.startswith("^"):
                        continue
                    if pattern is not REF_LINK_RE and label in ("x", ""):
                        continue
                    dest = ref_defs[label]
                if dest.startswith("<") and ">" in dest:
                    dest = dest[1:dest.index(">")]
                else:
                    dest = dest.split()[0] if dest.split() else ""
                target, _, anchor = dest.partition("#")
                links.append(Link(path, lineno, "markdown", unquote(target), unquote(anchor), original[m.start(1):m.end(1)], m.span()))
                occupied.append(m.span())
    return links


def ledger_files(root: Path) -> list[Path]:
    files = []
    main = root / "sources.md"
    if main.is_file():
        files.append(main)
    files.extend(sorted(p for p in root.glob("sources-*.md") if p.is_file()))
    return files


class Record:
    def __init__(self, sid: str, ledger: Path):
        self.sid = sid
        self.ledger = ledger
        self.fields: dict[str, str] = {}
        self.raw_lines: list[str] = []

    def field(self, name: str) -> str:
        return self.fields.get(name, "").strip()


def parse_ledger(path: Path) -> list[Record]:
    records: list[Record] = []
    current: Record | None = None
    for line in read_text(path).splitlines():
        m = LEDGER_ID_RE.match(line)
        if m:
            current = Record(m.group(1), path)
            records.append(current)
            continue
        if current is None:
            continue
        if line.startswith("## "):
            current = None
            continue
        current.raw_lines.append(line)
        fm = FIELD_RE.match(line)
        if fm:
            current.fields[fm.group(1).strip()] = fm.group(2).strip()
    return records


def md_link_dest(value: str) -> str:
    m = MD_LINK_RE.search(value)
    if m:
        dest = m.group(2).strip().split()[0]
        return unquote(dest.split("#", 1)[0])
    return value.strip().strip("`")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_manifest_rows(path: Path) -> list[dict[str, str]]:
    rows = []
    for line in read_text(path).splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", line.strip("|"))]
        if len(cells) < 3:
            continue
        if cells[0] == "ファイル（資料ルートからの相対パス）":
            continue
        if all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
            continue
        rows.append(
            {
                "path": cells[0].strip("`"),
                "size": cells[1] if len(cells) > 1 else "",
                "hash": cells[2] if len(cells) > 2 else "",
                "state": cells[4] if len(cells) > 4 else "",
            }
        )
    return rows


CATEGORIES = [
    "リンク切れ",
    "未作成ページ候補・意図の要確認",
    "index 未掲載ページ",
    "ページ名の重複",
    "出典台帳のID不存在・重複・出典リンクの所在不一致",
    "警告（reference 先の不存在）",
    "警告（ハッシュ不一致）",
    "警告（マニフェストのリンク切れ・ファイルの追加や削除）",
    "警告（台帳の分割目安超過）",
    "警告（コード由来ページの鮮度・消えたファイルに由来する記述）",
    "警告（完全削除済みIDへの参照）",
    "情報（タグ）",
    "情報（孤立ページ）",
    "未確認",
]


SECRET_NAME_RE = re.compile(
    r"(^\.env(\..*)?$|^\.envrc$|^\.netrc$|^\.git-credentials$|^\.npmrc$|^\.pypirc$"
    r"|^\.pgpass$|^kubeconfig$|^wp-config\.php$|^auth\.json$|^service-account.*\.json$"
    r"|\.pem$|\.key$|\.p12$|\.pfx$|\.jks$|\.keystore$|^id_|\.tfstate|\.tfvars(\.json)?$)",
    re.IGNORECASE,
)
# token/secret/credentials は、語幹がちょうどその語か、設定・データ系の拡張子の場合だけ秘密扱いにする。
# token-store.ts や token-design.md のような通常のコード・文書は通す。
SECRET_WORD_RE = re.compile(r"(^|[-_.])(secrets?|credentials?|tokens?)([-_.]|$)", re.IGNORECASE)
SECRET_DATA_EXTS = {"", ".txt", ".json", ".yaml", ".yml", ".toml", ".ini", ".conf", ".env"}


EXCLUDED_DIRS = {
    ".git", "node_modules", "vendor", ".venv", "dist", "build", "target",
    "__pycache__", ".ssh", ".aws", ".gnupg", "coverage", ".cache", ".terraform",
}
LOCK_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "Cargo.lock", "poetry.lock", "uv.lock", "Gemfile.lock", "composer.lock", "bun.lockb", "go.sum", "Pipfile.lock"}


def is_secret_path(rel_path: Path) -> bool:
    parts = rel_path.parts
    for i in range(len(parts) - 1):
        if (parts[i], parts[i + 1]) in ((".docker", "config.json"), (".kube", "config")):
            return True
    for part in parts:
        if part in (".ssh", ".aws", ".gnupg"):
            return True
        if SECRET_NAME_RE.search(part):
            return True
    name = rel_path.name
    stem = Path(name).stem.lower()
    if stem in ("secret", "secrets", "credential", "credentials", "token", "tokens"):
        return True
    if SECRET_WORD_RE.search(name) and Path(name).suffix.lower() in SECRET_DATA_EXTS:
        return True
    return False


def is_excluded_path(rel_path: Path) -> bool:
    if any(part in EXCLUDED_DIRS for part in rel_path.parts):
        return True
    if rel_path.name in LOCK_FILES:
        return True
    return is_secret_path(rel_path)


def _clean_tag(value: str) -> str:
    """フロントマターやSCHEMAのタグ表記から引用符等を取り除く。"""
    value = re.split(r"\s+#", value.strip(), maxsplit=1)[0].strip().strip(",")
    value = value.strip("*").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    return value.strip("`").strip()


def parse_frontmatter_tags(text: str, field: str = "tags") -> list[str]:
    """先頭フロントマターのリスト項目を、ブロック形式・インライン形式の両方で読む。

    フロントマターは任意で形式検証もしないため、読めない形は単に拾わない。
    同じページ内の重複は1件として数える。
    """
    if not text.startswith("---"):
        return []
    end = text.find("\n---", 3)
    if end < 0:
        return []
    tags: list[str] = []
    in_tags = False
    for line in text[3:end].splitlines():
        m = re.match(rf"^{re.escape(field)}\s*:\s*(.*)$", line)
        if m:
            in_tags = True
            rest = re.split(r"\s+#", m.group(1).strip(), maxsplit=1)[0].strip()
            if rest:
                if rest.startswith("[") and rest.endswith("]"):
                    rest = rest[1:-1]
                tags.extend(_clean_tag(v) for v in rest.split(","))
            continue
        if in_tags:
            item = re.match(r"^\s*[-*]\s+(.+?)\s*$", line)
            if item:
                tags.append(_clean_tag(item.group(1)))
                continue
            if re.match(r"^\S", line):
                in_tags = False
    seen: set[str] = set()
    result: list[str] = []
    for tag in tags:
        if tag and tag not in seen:
            seen.add(tag)
            result.append(tag)
    return result


def parse_schema_tags(text: str) -> set[str]:
    """SCHEMA.md のタグ一覧を読む。

    次の2形式を拾う。どちらも無ければ空集合を返し、未知タグ判定はしない。
    - `## タグ一覧` の下の箇条書き（`認証` または `認証 — 説明`）
    - `- タグ一覧: 認証、運用` の1行形式
    """
    tags: set[str] = set()
    in_section = False
    section_level = 0
    for line in text.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.*?)\s*$", line)
        if heading:
            level = len(heading.group(1))
            if "タグ一覧" in heading.group(2):
                in_section = True
                section_level = level
            elif in_section and level <= section_level:
                in_section = False
            continue
        inline = re.match(r"^\s*[-*]\s*タグ一覧\s*[:：]\s*(.+?)\s*$", line)
        if inline:
            for value in re.split(r"[、,]", inline.group(1)):
                tag = _clean_tag(value)
                if tag and tag not in ("（まだ無い）", "まだ無い", "なし"):
                    tags.add(tag)
            continue
        if in_section:
            item = re.match(r"^\s*[-*]\s+(.+?)\s*$", line)
            if not item:
                continue
            value = item.group(1).strip()
            backtick = re.match(r"^`([^`]+)`", value)
            if backtick:
                value = backtick.group(1)
            else:
                value = re.split(r"\s+(?:—|–|-)\s+|[:：]", value, maxsplit=1)[0]
            tag = _clean_tag(value)
            if tag and tag not in ("（まだ無い）", "まだ無い", "なし"):
                tags.add(tag)
    return tags


def page_names(texts: dict[Path, str]) -> dict[str, list[Path]]:
    names: dict[str, list[Path]] = defaultdict(list)
    for path, text in texts.items():
        for name in dict.fromkeys([path.stem, *parse_frontmatter_tags(text, "aliases")]):
            names[name].append(path)
    return names


def table_rows(text: str) -> set[int]:
    """Return zero-based line numbers of Markdown table headers and body rows."""
    rows = set()
    lines = [re.sub(r"^(?: {0,3}> ?)+", "", line)
             for line in strip_code(text, preserve_offsets=True).splitlines()]
    delimiter = re.compile(r"\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*")
    in_table = False
    for index, line in enumerate(lines):
        if index and "|" in lines[index - 1] and delimiter.fullmatch(line):
            rows.add(index - 1)
            in_table = True
        elif in_table and line.strip() and not re.match(r"\s*(?:#{1,6}\s|[-+*]\s|\d+[.)]\s)", line):
            rows.add(index)
        else:
            in_table = False
    return rows


def convert_links(root: Path, to: str, write: bool = False) -> int:
    root = root.resolve()
    wiki = root / "wiki"
    if not wiki.is_dir():
        raise ValueError(f"wiki/ が無い: {root}")
    # 改行や無関係な文字を維持するため、置換前の本文をそのまま読む。
    texts = {p: p.read_bytes().decode("utf-8") for p in sorted(wiki.rglob("*.md"))
             if p.is_file() and p.resolve().is_relative_to(wiki)}
    names = page_names(texts)
    anchors = {p: headings_of(t) for p, t in texts.items()}
    resolved_pages = {p.resolve(): p for p in texts}
    changes = {}
    unresolved = []
    for path, text in texts.items():
        lines = text.splitlines(keepends=True)
        replacements = defaultdict(list)
        tables = table_rows(text)
        for link in extract_links(path, text):
            if link.kind == to:
                continue
            start, end = link.span
            original = lines[link.line - 1][start:end]
            if link.kind == "wikilink":
                targets = names.get(link.target, []) if link.target else [path]
            else:
                dest = link.target
                if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", dest) or dest.startswith("//"):
                    continue
                resolved = (path.parent / dest).resolve() if dest else path.resolve()
                if dest and (not resolved.is_relative_to(wiki) or resolved.suffix != ".md"):
                    continue
                if not dest and not link.anchor:
                    continue
                targets = [resolved_pages[resolved]] if resolved in resolved_pages else []
            reason = ""
            if len(targets) != 1:
                reason = "ページが無い" if not targets else "リンク先が曖昧"
            else:
                target = targets[0]
                if link.anchor and not anchor_ok(link.anchor, anchors[target]):
                    reason = "見出しが無い"
                elif to == "wikilink" and names[target.stem] != [target]:
                    reason = "ページ名が曖昧"
            if reason:
                unresolved.append(f"{path.relative_to(root)}:{link.line} {original} — {reason}")
                continue
            display = link.display if link.display is not None else link.target or link.anchor
            if to == "markdown":
                relative = os.path.relpath(target, path.parent).replace(os.sep, "/")
                # 日本語を残し、URL の特殊文字だけエンコードする。
                dest = encode_link_path(relative)
                if link.anchor:
                    anchor = slugify(unquote(link.anchor))
                    dest += "#" + encode_link_path(anchor)
                label = display.replace("[", "\\[").replace("]", "\\]")
                replacement = f"[{label}]({dest})"
            else:
                if any(char in target.stem for char in "#|[]") or "]" in display:
                    unresolved.append(f"{path.relative_to(root)}:{link.line} {original} — wikilink で表記できない")
                    continue
                name = target.stem + ("#" + link.anchor if link.anchor else "")
                separator = r"\|" if link.line - 1 in tables else "|"
                replacement = f"[[{name}]]" if display == target.stem else f"[[{name}{separator}{display}]]"
            replacements[link.line - 1].append((start, end, replacement))
        for lineno, edits in replacements.items():
            for start, end, replacement in sorted(edits, reverse=True):
                lines[lineno] = lines[lineno][:start] + replacement + lines[lineno][end:]
        updated = "".join(lines)
        if updated != text:
            changes[path] = (text, updated)

    schema = root / "SCHEMA.md"
    if schema.is_file() and schema.resolve().is_relative_to(root):
        before = schema.read_bytes().decode("utf-8")
        after, count = re.subn(r"""(?m)^([ \t]*(?:-\s+)?link_style:[ \t]*['"`]?)(wikilink|markdown)\b""",
                               lambda m: m.group(1) + to, before)
        if not count:
            newline = "\r\n" if "\r\n" in before else "\n"
            setting = f"- link_style: {to}{newline}"
            theme = re.search(r"(?m)^- テーマ:.*(?:\n|$)", before)
            section = re.search(r"(?m)^##\s", before)
            if theme:
                pos = theme.end()
                after = before[:pos] + ("" if before[:pos].endswith("\n") else newline) + setting + before[pos:]
            elif section:
                pos = section.start()
                after = before[:pos] + setting + newline + before[pos:]
            else:
                separator = "" if not before or before.endswith(newline * 2) else (
                    newline if before.endswith(newline) else newline * 2)
                after = before + separator + setting
            count = 1
        if before != after:
            changes[schema] = (before, after)
    else:
        count = 0
    if not count:
        print("SCHEMA.md: link_style の設定が見つかりません", file=sys.stderr)

    for path, (before, after) in changes.items():
        relative = str(path.relative_to(root))
        if write:
            path.write_bytes(after.encode("utf-8"))
        else:
            for line in difflib.unified_diff(before.splitlines(), after.splitlines(),
                                             f"a/{relative}", f"b/{relative}", lineterm=""):
                print(line)
    if unresolved:
        print(f"未変換: {len(unresolved)}件", file=sys.stderr)
        for item in unresolved:
            print(item, file=sys.stderr)
    return 1 if unresolved else 0


def encode_link_path(value: str) -> str:
    return re.sub(r"[\x00-\x7f]+", lambda m: quote(m.group(), safe="/"), value)


def lint(root: Path) -> dict[str, list[str]]:
    root = root.resolve()
    findings: dict[str, list[str]] = {c: [] for c in CATEGORIES}
    if not root.is_dir():
        raise ValueError(f"ナレッジフォルダが存在しない: {root}")
    wiki = root / "wiki"
    if not wiki.is_dir():
        raise ValueError(f"wiki/ が無い: {root}")
    pages = sorted(wiki.rglob("*.md"))
    by_stem: dict[str, list[Path]] = defaultdict(list)
    for p in pages:
        by_stem[p.stem].append(p)
    for stem, paths in sorted(by_stem.items()):
        if len(paths) > 1:
            rels = ", ".join(str(p.relative_to(root)) for p in paths)
            findings["ページ名の重複"].append(f"{stem}: {rels}")

    texts = {p: read_text(p) for p in pages}
    names = page_names(texts)
    anchors = {p: headings_of(t) for p, t in texts.items()}
    all_links: list[Link] = []
    for p in pages:
        all_links.extend(extract_links(p, texts[p]))

    def rel(p: Path) -> str:
        try:
            return str(p.relative_to(root))
        except ValueError:
            return str(p)

    inbound: dict[Path, set[Path]] = defaultdict(set)
    index_targets: set[Path] = set()
    index_path = wiki / "index.md"
    log_path = wiki / "log.md"

    # 台帳
    ledgers = ledger_files(root)
    records: list[Record] = []
    for lf in ledgers:
        records.extend(parse_ledger(lf))
    by_id: dict[str, list[Record]] = defaultdict(list)
    for r in records:
        by_id[r.sid].append(r)
    for sid, recs in sorted(by_id.items()):
        if len(recs) > 1:
            where = ", ".join(rel(r.ledger) for r in recs)
            findings["出典台帳のID不存在・重複・出典リンクの所在不一致"].append(
                f"{sid} が複数ある: {where}"
            )

    # リンク解決
    for link in all_links:
        src_rel = f"{rel(link.source)}:{link.line}"
        if link.kind == "wikilink":
            if not link.target:
                if link.anchor and not anchor_ok(link.anchor, anchors[link.source]):
                    findings["リンク切れ"].append(f"{src_rel} 見出し #{link.anchor} が無い")
                continue
            targets = names.get(link.target, [])
            if not targets:
                findings["未作成ページ候補・意図の要確認"].append(
                    f"{src_rel} [[{link.target}]] のページが無い"
                )
                continue
            for t in targets:
                if t != link.source:
                    inbound[t].add(link.source)
                if link.source == index_path:
                    index_targets.add(t)
            if link.anchor and not any(anchor_ok(link.anchor, anchors[t]) for t in targets):
                findings["リンク切れ"].append(
                    f"{src_rel} [[{link.target}#{link.anchor}]] の見出しが無い"
                )
            continue
        # markdown
        dest = link.target
        if not dest:
            if link.anchor and not anchor_ok(link.anchor, anchors[link.source]):
                findings["リンク切れ"].append(f"{src_rel} 見出し #{link.anchor} が無い")
            continue
        if URL_RE.match(dest) or dest.startswith("mailto:"):
            continue
        resolved = (link.source.parent / dest).resolve()
        # 出典リンク（台帳）
        if re.fullmatch(r"sources(-[^/]+)?\.md", Path(dest).name) and link.anchor:
            if not re.fullmatch(r"s-\d+", link.anchor, re.IGNORECASE):
                if resolved.is_file() and not anchor_ok(link.anchor, headings_of(read_text(resolved))):
                    findings["リンク切れ"].append(f"{src_rel} {dest}#{link.anchor} の見出しが無い")
                elif not resolved.exists():
                    findings["リンク切れ"].append(f"{src_rel} {dest} が存在しない")
                continue
            sid = link.anchor.upper()
            recs = by_id.get(sid, [])
            if not recs:
                findings["出典台帳のID不存在・重複・出典リンクの所在不一致"].append(
                    f"{src_rel} {sid} が台帳に無い"
                )
            elif any(bool(re.match(r"完全削除済み([（\s]|$)", r.field("取り込み状態"))) for r in recs):
                findings["警告（完全削除済みIDへの参照）"].append(
                    f"{src_rel} {sid} は完全削除済みのため出典参照を外す"
                )
            elif all(r.ledger.resolve() != resolved for r in recs):
                actual = ", ".join(rel(r.ledger) for r in recs)
                findings["出典台帳のID不存在・重複・出典リンクの所在不一致"].append(
                    f"{src_rel} {sid} のリンク先 {dest} が実際の所在 {actual} と違う"
                )
            continue
        if resolved in anchors or (resolved.is_file() and resolved.suffix == ".md" and wiki in resolved.parents):
            if resolved != link.source:
                inbound[resolved].add(link.source)
            if link.source == index_path:
                index_targets.add(resolved)
            if link.anchor and resolved in anchors and not anchor_ok(link.anchor, anchors[resolved]):
                findings["リンク切れ"].append(f"{src_rel} {dest}#{link.anchor} の見出しが無い")
            continue
        if not resolved.exists():
            # wiki 内の .md を指すリンクはリンク切れ、それ以外も存在しない参照として報告
            findings["リンク切れ"].append(f"{src_rel} {dest} が存在しない")
        elif link.anchor and resolved.suffix == ".md":
            if not anchor_ok(link.anchor, headings_of(read_text(resolved))):
                findings["リンク切れ"].append(f"{src_rel} {dest}#{link.anchor} の見出しが無い")

    # 本文中の未作成ページ候補
    for p in pages:
        for lineno, line in enumerate(strip_code(texts[p]).splitlines(), 1):
            if "未作成ページ候補" in line:
                findings["未作成ページ候補・意図の要確認"].append(
                    f"{rel(p)}:{lineno} {line.strip()}"
                )

    # index 未掲載・孤立
    if not index_path.is_file():
        findings["index 未掲載ページ"].append("wiki/index.md が無い")
    for p in pages:
        if p in (index_path, log_path):
            continue
        if index_path.is_file() and p not in index_targets:
            findings["index 未掲載ページ"].append(rel(p))
        sources = {s for s in inbound.get(p, set()) if s not in (index_path, log_path)}
        if p != wiki / "overview.md" and not sources:
            findings["情報（孤立ページ）"].append(rel(p))

    # フロントマター sources のID
    for p in pages:
        text = texts[p]
        if not text.startswith("---"):
            continue
        end = text.find("\n---", 3)
        if end < 0:
            continue
        front = text[3:end]
        in_sources = False
        for line in front.splitlines():
            if re.match(r"^sources\s*:", line):
                in_sources = True
                rest = line.split(":", 1)[1]
                for sid in re.findall(r"S-\d+", rest):
                    if sid not in by_id:
                        findings["出典台帳のID不存在・重複・出典リンクの所在不一致"].append(
                            f"{rel(p)} フロントマターの {sid} が台帳に無い"
                        )
                continue
            if in_sources:
                if re.match(r"^\S", line):
                    in_sources = False
                    continue
                m = re.search(r"(S-\d+)", line)
                if m and m.group(1) not in by_id:
                    findings["出典台帳のID不存在・重複・出典リンクの所在不一致"].append(
                        f"{rel(p)} フロントマターの {m.group(1)} が台帳に無い"
                    )

    # 完全削除済みIDへのフロントマター参照
    purged_ids = {
        r.sid for r in records if bool(re.match(r"完全削除済み([（\s]|$)", r.field("取り込み状態")))
    }
    if purged_ids:
        for p in pages:
            text = texts[p]
            if not text.startswith("---"):
                continue
            end = text.find("\n---", 3)
            if end < 0:
                continue
            for sid in sorted(set(re.findall(r"S-\d+", text[3:end])) & purged_ids):
                findings["警告（完全削除済みIDへの参照）"].append(
                    f"{rel(p)} フロントマターの {sid} は完全削除済みのため出典参照を外す"
                )

    # タグ（任意項目。未知・単独使用を情報として報告するだけで、検証ゲートにしない）
    tag_pages: dict[str, list[Path]] = defaultdict(list)
    for p in pages:
        if p in (index_path, log_path):
            continue
        for tag in parse_frontmatter_tags(texts[p]):
            tag_pages[tag].append(p)
    schema_path = root / "SCHEMA.md"
    schema_tags = parse_schema_tags(read_text(schema_path)) if schema_path.is_file() else set()
    for tag in sorted(tag_pages):
        used_in = ", ".join(rel(p) for p in tag_pages[tag])
        if schema_tags and tag not in schema_tags:
            findings["情報（タグ）"].append(
                f"タグ「{tag}」はSCHEMA.mdのタグ一覧に無い: {used_in}"
            )
        if len(tag_pages[tag]) == 1:
            findings["情報（タグ）"].append(
                f"タグ「{tag}」は1ページだけに使われている: {used_in}"
            )

    # 台帳の大きさ
    limit_count, limit_lines = 200, 2000
    schema = root / "SCHEMA.md"
    if schema.is_file():
        m = re.search(r"各ファイル\s*([\d,]+)\s*件または\s*([\d,]+)\s*行", read_text(schema))
        if m:
            limit_count = int(m.group(1).replace(",", ""))
            limit_lines = int(m.group(2).replace(",", ""))
    for lf in ledgers:
        count = len(parse_ledger(lf))
        lines = len(read_text(lf).splitlines())
        if count > limit_count or lines > limit_lines:
            findings["警告（台帳の分割目安超過）"].append(
                f"{rel(lf)}: {count}件 / {lines}行（目安 {limit_count}件 / {limit_lines}行）"
            )

    # reference・ハッシュ・マニフェスト
    for r in records:
        if re.match(r"(取り下げ|完全削除済み)([（\s]|$)", r.field("取り込み状態")):
            continue
        method = r.field("方式")
        origin = r.field("元の場所")
        storage = md_link_dest(r.field("保管先")) if r.field("保管先") else ""
        if method == "reference" and origin:
            if URL_RE.match(origin):
                findings["未確認"].append(f"{r.sid} reference先URLは未確認: {origin}")
            else:
                op = Path(origin).expanduser()
                if not op.is_absolute():
                    if not (root / op).exists():
                        findings["未確認"].append(
                            f"{r.sid} reference先の相対パスの基準が不明で未確認: {origin}"
                        )
                elif not op.exists():
                    findings["警告（reference 先の不存在）"].append(
                        f"{r.sid} {origin} が存在しない"
                    )
        if method in ("copy", "extract") and storage and storage != "なし":
            if not (root / storage).exists():
                findings["リンク切れ"].append(f"{r.sid} 保管先 {storage} が存在しない")
        hash_value = r.field("ハッシュ")
        hm = HASH_RE.search(hash_value or "")
        if hm:
            target: Path | None = None
            if method == "copy" and storage and storage != "なし":
                target = root / storage
            elif origin and not URL_RE.match(origin):
                op = Path(origin).expanduser()
                target = op if op.is_absolute() else root / op
            if target is None or not target.is_file():
                findings["未確認"].append(f"{r.sid} ハッシュ照合先を確認できない")
            else:
                actual_hash = sha256_of(target)
                if actual_hash.lower() != hm.group(1).lower():
                    findings["警告（ハッシュ不一致）"].append(
                        f"{r.sid} {rel(target) if target.is_relative_to(root) else target} "
                        f"記録 {hm.group(1).lower()} / 実測 {actual_hash}"
                    )
        elif hash_value:
            findings["未確認"].append(f"{r.sid} ハッシュ不明のため未確認")

        manifest_value = r.field("マニフェスト")
        if manifest_value:
            mpath = root / md_link_dest(manifest_value)
            if not mpath.is_file():
                findings["警告（マニフェストのリンク切れ・ファイルの追加や削除）"].append(
                    f"{r.sid} マニフェスト {md_link_dest(manifest_value)} が存在しない"
                )
                rows = []
            rows = parse_manifest_rows(mpath) if mpath.is_file() else []
            # 実ファイルの基準: 保管先フォルダがあればそれ、無ければ元の場所
            base: Path | None = None
            base_is_storage = False
            if storage and storage != "なし" and (root / storage).is_dir():
                base = root / storage
                base_is_storage = True
            elif origin and not URL_RE.match(origin):
                op = Path(origin).expanduser()
                op = op if op.is_absolute() else root / op
                if op.is_dir():
                    base = op
            if not mpath.is_file():
                pass
            elif base is None:
                findings["未確認"].append(f"{r.sid} マニフェスト照合先を確認できない")
            else:
                listed = {row["path"] for row in rows}
                for missing in sorted(listed):
                    if not (base / missing).exists():
                        findings["警告（マニフェストのリンク切れ・ファイルの追加や削除）"].append(
                            f"{r.sid} マニフェストの {missing} が実ファイルに無い"
                        )
                if base_is_storage:
                    # copy保管フォルダは対象範囲そのものなので追加も照合する。
                    # reference先は対象範囲・除外条件を解釈できないため全列挙しない。
                    actual = {
                        str(p.relative_to(base))
                        for p in base.rglob("*")
                        if p.is_file() and not is_excluded_path(p.relative_to(base))
                    }
                    for added in sorted(actual - listed):
                        findings["警告（マニフェストのリンク切れ・ファイルの追加や削除）"].append(
                            f"{r.sid} 実ファイル {added} がマニフェストに無い"
                        )
                else:
                    findings["未確認"].append(
                        f"{r.sid} マニフェストの追加ファイルは対象範囲・除外条件のため未確認"
                    )
                for row in rows:
                    hm2 = HASH_RE.search(row["hash"] or "")
                    fpath = base / row["path"]
                    if hm2 and fpath.is_file():
                        actual_hash = sha256_of(fpath)
                        if actual_hash.lower() != hm2.group(1).lower():
                            findings["警告（ハッシュ不一致）"].append(
                                f"{r.sid} {row['path']} 記録 {hm2.group(1).lower()} / 実測 {actual_hash}"
                            )
                    elif not hm2:
                        findings["未確認"].append(f"{r.sid} {row['path']} ハッシュ不明のため未確認")

        # コード由来の鮮度
        if "リビジョン" in r.fields:
            findings["未確認"].append(f"{r.sid} SVNのリビジョンとの鮮度を確認できない")
        commit = r.field("対象コミット")
        if commit:
            cm = re.search(r"\b([0-9a-fA-F]{7,40})\b", commit)
            origin_path = Path(origin).expanduser() if origin and not URL_RE.match(origin) else None
            if origin_path is not None and not origin_path.is_absolute():
                origin_path = root / origin_path
            head_file = origin_path / ".git" / "HEAD" if origin_path else None
            if not cm or head_file is None or not head_file.is_file():
                findings["未確認"].append(f"{r.sid} 対象コミットとの鮮度を確認できない")
            else:
                head = read_text(head_file).strip()
                current = ""
                if head.startswith("ref:"):
                    ref = origin_path / ".git" / head[4:].strip()
                    if ref.is_file():
                        current = read_text(ref).strip()
                else:
                    current = head
                if current and not current.lower().startswith(cm.group(1).lower()):
                    findings["警告（コード由来ページの鮮度・消えたファイルに由来する記述）"].append(
                        f"{r.sid} 対象コミット {cm.group(1)} と現在のHEAD {current[:12]} が違う"
                    )
                elif not current:
                    findings["未確認"].append(f"{r.sid} 現在のコミットを確認できない")

    return findings


def source_comparison(comparisons: dict[str, bool]) -> tuple[str, str]:
    changed = [name for name, same in comparisons.items() if not same]
    if changed:
        return "変更あり", "不一致: " + "、".join(changed)
    if comparisons:
        return "変更なし", "一致: " + "、".join(comparisons)
    return "調べられない", "基準なし"


def source_baseline(value: str) -> str:
    return "" if value in ("", "不明", "なし", "未確認") else value


def check_local_source(path: Path, record: Record) -> tuple[str, str]:
    try:
        if is_secret_path(path) or is_secret_path(path.resolve()):
            return "調べられない", "秘密情報ファイルのため開かない"
        info = path.stat()
        if record.field("更新確認") == "動的":
            return "調べられない", "元の場所は存在する（更新比較なし）"
        if stat.S_ISDIR(info.st_mode):
            return "調べられない", "フォルダは存在する（マニフェスト照合を実施）"
        if not stat.S_ISREG(info.st_mode):
            return "調べられない", "通常ファイルではない"
        comparisons = {}
        digest = HASH_RE.search(record.field("ハッシュ"))
        if digest:
            comparisons["ハッシュ"] = sha256_of(path) == digest.group(1).lower()
        size = re.fullmatch(r"([\d,]+)(?:\s*bytes)?", record.field("サイズ"))
        if size:
            comparisons["サイズ"] = info.st_size == int(size.group(1).replace(",", ""))
        mtime = source_baseline(record.field("更新日時"))
        if mtime:
            expected = datetime.fromisoformat(mtime)
            actual = datetime.fromtimestamp(info.st_mtime, expected.tzinfo)
            if not expected.microsecond:
                actual = actual.replace(microsecond=0)
            comparisons["更新日時"] = actual == expected
        return source_comparison(comparisons)
    except FileNotFoundError:
        return "消えた", "元の場所が存在しない"
    except (OSError, ValueError, RuntimeError) as exc:
        return "調べられない", f"読取失敗: {exc}"


def check_url_source(url: str, record: Record, timeout: float, *, confirmation: bool = False) -> tuple[str, str]:
    try:
        url_request = request.Request(url, headers={"User-Agent": "llm-wiki-check-sources/1.0"})
        with request.urlopen(url_request, timeout=timeout) as response:
            if record.field("更新確認") == "動的" and not confirmation:
                return "調べられない", "取得成功（更新比較なし）"
            current = {name: response.headers.get(name, "") for name in ("ETag", "Last-Modified")}
            digest = hashlib.sha256()
            for chunk in iter(lambda: response.read(65536), b""):
                digest.update(chunk)
            current["SHA-256"] = digest.hexdigest()
    except error.HTTPError as exc:
        # 動的ページでも確実な不存在は通常の資料と同じように報告する。
        if exc.code in (404, 410):
            return "消えた", f"HTTP {exc.code}"
        return "調べられない", f"取得失敗: HTTP {exc.code}"
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return "調べられない", f"取得失敗: {exc}"
    comparisons = {}
    missing = []
    prefix = "確認先" if confirmation else ""
    for name in ("ETag", "Last-Modified"):
        baseline = source_baseline(record.field(prefix + name))
        if baseline:
            if current[name]:
                comparisons[name] = baseline == current[name]
            else:
                missing.append(name)
    baseline_hash = HASH_RE.search(record.field(prefix + "ハッシュ"))
    if baseline_hash:
        comparisons["SHA-256"] = baseline_hash.group(1).lower() == current["SHA-256"]
    status, reason = source_comparison(comparisons)
    if comparisons.get("SHA-256") is True and status == "変更あり":
        status, reason = "変更なし", "一致: SHA-256（ヘッダー差異あり）"
    if missing and status != "変更あり" and "SHA-256" not in comparisons:
        status, reason = "調べられない", "取得できない比較項目: " + "、".join(missing)
    return status, reason + " / 現在: " + "、".join(
        f"{name}={value or 'なし'}" for name, value in current.items()
    )


def confirmation_url_dest(value: str) -> str:
    value = value.strip().strip("`")
    # 欄全体のリンクを取り出し、URLのパーセントエンコードや括弧を保持する。
    link = re.fullmatch(r"\[[^\]]*\]\((.*)\)", value)
    if not link:
        return value
    destination = re.fullmatch(
        r'''(<[^<>]*>|\S+)(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?''',
        link.group(1).strip(),
    )
    if not destination:
        raise ValueError("不正なURL")
    url = destination.group(1)
    if url.startswith("<") and url.endswith(">"):
        url = url[1:-1]
    return re.sub(
        rf"\\([{re.escape(string.punctuation)}])|&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);",
        lambda match: match.group(1) if match.group(1) is not None else html.unescape(match.group()),
        url,
    )


def check_confirmation_url(record: Record, online: bool, timeout: float) -> tuple[str, str]:
    try:
        url = confirmation_url_dest(record.field("確認先URL"))
        if not source_baseline(url):
            return "調べられない", "不明"
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https"):
            return "調べられない", "HTTP/HTTPS URL を指定してください"
        if not parsed.hostname or re.search(r"[\s\x00-\x1f\x7f]", url):
            return "調べられない", "不正なURL"
        # ポート番号の形式・範囲も検証する。
        _ = parsed.port
    except (ValueError, IndexError):
        return "調べられない", "不正なURL"
    if not online:
        return "調べられない", "--online 未指定"
    return check_url_source(url, record, timeout, confirmation=True)


def check_sources(root: Path, online: bool = False, timeout: float = 30) -> int:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"ナレッジフォルダが存在しない: {root}")
    pages = defaultdict(list)
    for path in sorted((root / "wiki").rglob("*.md")):
        if is_secret_path(path) or is_secret_path(path.resolve()) or not path.is_file():
            continue
        for sid in {sid.upper() for sid in re.findall(r"\bS-\d+\b", read_text(path), re.IGNORECASE)}:
            pages[sid].append(str(path.relative_to(root)))
    groups = {status: [] for status in ("変更なし", "変更あり", "消えた", "調べられない")}
    excluded = 0
    for ledger in ledger_files(root):
        for record in parse_ledger(ledger):
            if re.match(r"(取り下げ|完全削除済み)([（\s]|$)", record.field("取り込み状態")):
                excluded += 1
                continue
            confirmation_url = record.field("確認先URL")
            origin = "" if confirmation_url else md_link_dest(record.field("元の場所"))
            if confirmation_url:
                status, reason = check_confirmation_url(record, online, timeout)
                reason = "確認先URL / " + reason
            elif not source_baseline(origin):
                status, reason = "調べられない", "元の場所が不明"
            elif origin.lower().startswith(("http://", "https://")):
                if online:
                    status, reason = check_url_source(origin, record, timeout)
                else:
                    status, reason = "調べられない", "--online 未指定"
            elif URL_RE.match(origin):
                status, reason = "調べられない", "未対応のURL"
            else:
                status, reason = check_local_source(root / Path(origin).expanduser(), record)
            if record.field("更新確認") == "動的" and not confirmation_url:
                reason = "動的ページ（存在確認のみ） / " + reason
            storage = source_baseline(md_link_dest(record.field("保管先")))
            if record.field("方式") == "copy" and storage:
                target = (root / storage).resolve()
                if target.is_relative_to(root):
                    reason += " / 保管先: " + ("存在する" if target.exists() else "存在しない")
            groups[status].append((record.sid, record.field("タイトル"), reason,
                                   "、".join(pages[record.sid]) or "なし"))
    print("# check-sources 取り込み元の点検")
    for status, rows in groups.items():
        print(f"\n## {status}")
        print("| ID | タイトル | 理由 | 関係ページ |")
        print("| --- | --- | --- | --- |")
        for row in rows:
            print("| " + " | ".join(value.replace("|", "\\|").replace("\n", " ") for value in row) + " |")
    print("\n" + " / ".join(f"{status}: {len(rows)}件" for status, rows in groups.items())
          + f" / 対象外: {excluded}件")
    return int(bool(groups["変更あり"] or groups["消えた"]))


def print_lint(findings: dict[str, list[str]]) -> None:
    print("# lint 機械点検の報告")
    print()
    print("| 観点 | 結果 |")
    print("| --- | --- |")
    for cat in CATEGORIES:
        items = findings.get(cat, [])
        if not items:
            print(f"| {cat} | なし |")
        else:
            joined = "<br>".join(i.replace("|", "\\|") for i in items)
            print(f"| {cat} | {joined} |")



BINARY_EXTS = {
    ".zip", ".gz", ".tar", ".xz", ".bz2", ".7z", ".exe", ".dll", ".so",
    ".dylib", ".bin", ".mp3", ".mp4", ".mov", ".wav", ".woff", ".woff2",
    ".ttf", ".otf", ".class", ".jar", ".pyc", ".o", ".a", ".sqlite", ".db",
    ".gguf",
}
GENERATED_DIRS = {"dist", "build", "target", "__pycache__", ".next", "out", "coverage", ".cache", ".terraform"}
DEPENDENCY_DIRS = {"node_modules", "vendor", ".venv", "venv"}


def exclusion_category(rel_path: Path, extra_excludes: list[str]) -> str | None:
    """除外理由の分類を返す。秘密ファイルは中身を開かず名前だけで判定する。"""
    parts = rel_path.parts
    if is_secret_path(rel_path):
        return "秘密情報を含むファイル"
    if any(part in (".git", ".hg", ".svn") for part in parts):
        return "バージョン管理の内部"
    if any(part in DEPENDENCY_DIRS for part in parts):
        return "依存ライブラリ"
    if any(part in GENERATED_DIRS for part in parts):
        return "生成物・ビルド成果物"
    if rel_path.name in LOCK_FILES:
        return "ロックファイル"
    if rel_path.suffix.lower() in BINARY_EXTS:
        return "バイナリ"
    for pattern in extra_excludes:
        pat = pattern.removeprefix("./").rstrip("/")
        if (
            fnmatch.fnmatch(str(rel_path), pat)
            or fnmatch.fnmatch(str(rel_path), pat + "/*")
            or fnmatch.fnmatch(rel_path.name, pat)
            or pat in rel_path.parts
            or str(rel_path).startswith(pat + "/")
        ):
            return "追加の除外指定"
    return None


def scan_folder(
    base: Path, recursive: bool = True, extra_excludes: list[str] | None = None
) -> tuple[list[Path], Counter]:
    """対象ファイルの相対パス一覧と、除外の分類別件数を返す。

    除外フォルダへは降りない。秘密情報を含むファイルは開かず、
    名前も返さず、分類と件数だけを数える。
    """
    import os
    import stat as stat_mod

    extra_excludes = extra_excludes or []
    if not base.is_dir():
        raise ValueError(f"フォルダが存在しない: {base}")
    included: list[Path] = []
    excluded: Counter = Counter()
    for dirpath, dirnames, filenames in os.walk(base):
        current = Path(dirpath)
        rel_dir = current.relative_to(base)
        keep_dirs = []
        for dirname in sorted(dirnames):
            rel_path = rel_dir / dirname
            if (current / dirname).is_symlink():
                excluded["シンボリックリンク"] += 1
                continue
            category = exclusion_category(rel_path, extra_excludes)
            if category:
                excluded[category] += 1
                continue
            if recursive:
                keep_dirs.append(dirname)
        dirnames[:] = keep_dirs
        for filename in sorted(filenames):
            path = current / filename
            rel_path = rel_dir / filename
            if path.is_symlink():
                excluded["シンボリックリンク"] += 1
                continue
            if not stat_mod.S_ISREG(path.lstat().st_mode):
                excluded["通常ファイル以外"] += 1
                continue
            category = exclusion_category(rel_path, extra_excludes)
            if category:
                excluded[category] += 1
                continue
            included.append(rel_path)
        if not recursive:
            break
    return sorted(included), excluded


def file_info(base: Path, rel_path: Path) -> dict[str, str]:
    path = base / rel_path
    stat = path.stat()
    return {
        "path": str(rel_path),
        "size": f"{stat.st_size} bytes",
        "hash": sha256_of(path),
        "mtime": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
    }


def render_manifest(
    base: Path,
    included: list[Path],
    excluded: Counter,
    sid: str = "",
    title: str = "",
    state: str = "未処理",
    recursive: bool = True,
    extra_excludes: list[str] | None = None,
    branch: str = "",
    commit: str = "",
    read_target: str = "",
) -> str:
    base = base.resolve()
    today = date.today().isoformat()
    name = title or base.name
    lines = [f"# {name}のマニフェスト", ""]
    if sid:
        lines.append(f"- 台帳ID: {sid}")
    lines += [
        f"- 元の場所: {base}/",
        f"- 作成日: {today}",
        f"- 更新日: {today}",
        "- 対象範囲: " + ("フォルダ全体（除外を除く）" if recursive else "フォルダ直下のみ（除外を除く）"),
        "- 除外: " + ("、".join(f"{k} {v}件" for k, v in sorted(excluded.items())) or "なし"),
        "- 追加の除外指定: " + ("、".join(
            "(秘密ファイルの指定)" if is_secret_path(Path(pat)) else pat
            for pat in (extra_excludes or [])
        ) or "なし"),
        f"- ブランチ: {branch or '不明'}",
        f"- 対象コミット: {commit or '不明'}",
        f"- 読取対象: {read_target or '不明'}",
        "- ハッシュ方式: SHA-256",
        "",
        "| ファイル（資料ルートからの相対パス） | サイズ | ハッシュ | 更新日時 | 取り込み状態・範囲 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for rel_path in included:
        info = file_info(base, rel_path)
        lines.append(
            f"| {info['path'].replace(chr(124), chr(92)+chr(124))} | {info['size']} | {info['hash']} | {info['mtime']} | {state} |"
        )
    return "\n".join(lines) + "\n"


def check_manifest(
    base: Path, manifest_path: Path, recursive: bool = True,
    extra_excludes: list[str] | None = None,
) -> dict[str, list[str]]:
    rows = parse_manifest_rows(manifest_path)
    secret_rows = [r for r in rows if is_secret_path(Path(r["path"]))]
    rows = [r for r in rows if not is_secret_path(Path(r["path"]))]
    listed = {row["path"]: row for row in rows}
    included, _ = scan_folder(base, recursive, extra_excludes)
    actual = {str(p) for p in included}
    result: dict[str, list[str]] = {
        "追加": sorted(actual - set(listed)),
        "削除": sorted(set(listed) - actual),
        "変更": [],
        "改名候補": [],
        "秘密行（要約）": [f"{len(secret_rows)}件"] if secret_rows else [],
    }
    changed_hashes: dict[str, str] = {}
    for rel_path in sorted(actual & set(listed)):
        info = file_info(base, Path(rel_path))
        row = listed[rel_path]
        row_hash = HASH_RE.search(row["hash"] or "")
        if row_hash and info["hash"].lower() != row_hash.group(1).lower():
            result["変更"].append(rel_path)
            changed_hashes[rel_path] = info["hash"]
        elif not row_hash and row["size"] not in ("", "不明") and row["size"] != info["size"]:
            result["変更"].append(rel_path)
    # 改名候補: 削除された行のハッシュと追加ファイルのハッシュが一致
    deleted_hashes = {}
    for rel_path in result["削除"]:
        hm = HASH_RE.search(listed[rel_path]["hash"] or "")
        if hm:
            deleted_hashes[hm.group(1).lower()] = rel_path
    for rel_path in result["追加"]:
        info = file_info(base, Path(rel_path))
        if info["hash"].lower() in deleted_hashes:
            result["改名候補"].append(f"{deleted_hashes[info['hash'].lower()]} → {rel_path}")
    return result


INIT_DIRS = [
    "raw", "raw/assets", "raw/extracts", "raw/manifests",
    "wiki", "wiki/concepts", "wiki/entities", "wiki/syntheses",
]


def schema_template(link_style: str, theme: str) -> str:
    return f"""# この wiki の作法

- テーマ: {theme or "未設定"}
- link_style: {link_style}
- 既定の分類は概念（wiki/concepts/）、実体（wiki/entities/）、統合見解（wiki/syntheses/）とする。分類はこのファイルで追加・変更してよい
- ページ名（拡張子なしのファイル名）は wiki 全体で一意とする
- 資料は copy / reference / extract の3方式で管理し、直下の sources.md と必要に応じて sources-*.md に資料単位で記録する
- フォルダ・リポジトリは原則1件とし、ファイル単位の詳細は raw/manifests/ に置く
- 台帳の分割の目安は各ファイル200件または2,000行とし、超過は lint で警告する
- copy した資料は raw/ にID付きファイル名で保存し、書き換えない
- 付随画像は raw/assets/、作り直せる抽出テキストは raw/extracts/ に置く。抽出テキストとマニフェストにも台帳IDを付ける
- 新規ページを作る前にページ名と別名（任意の `aliases` を含む）で既存ページを探す。別名の衝突に注意し、ページリンクは link_style に従う
- 検索用タグはフロントマターの任意項目 `tags` とし、分類を横断するテーマに1ページに5個程度まで（通常2〜5個）付ける。新しいタグの前に既存タグを検索して再利用を優先し、よく使うタグは末尾のタグ一覧へ記録する。別名・略称は `aliases` に入れ、分類と重複するだけのタグは付けない
- 出典は既定では各ページ末尾に台帳IDへのリンクと根拠箇所（節・ページ番号など）を残す。フロントマターは任意とし、フロントマターだけに台帳IDと根拠箇所を残してもよい
- フォルダ指定の取り込みでは資料を移動せず、マニフェストで変更と未取り込み範囲を照合する。部分取り込みは同じ版のIDで指定範囲の未取り込み部分（指定がなければ残り全て）を取り込む。inbox は設けない
- ソースコードはコードの地図と意図を残す形で取り込み、コードの転載や関数仕様の写しはしない。秘密情報を含むファイルは読まず記録しない。台帳には版（Git のブランチと対象コミット、SVN の対象パスとリビジョン）・取り込み範囲を記録する
- 構造・関係・流れが要のページや、デザイン・画面・動きなど画像の方が分かりやすい内容には、SVGの概念図を raw/assets/ に置いて代替テキスト付きで埋め込む。図はスライド化せず、具体例の絵より関係そのもの（器・部品・選別など）を描いて概念の動きを1枚で示す。動きは概念の核（振り分け、選別、付け外し、流れ、循環、境界、圧縮、ゲートなど）を示すためにSMILアニメーションで再現してよいが、静止状態でも意味が通る形にし、図だけに情報を置かない。デザイン見本など具体が本質の場合は画面モックでよく、動きが意味を持たないページは無理にアニメーション化しない。文章だけで十分なページでは省略する
- 削除は種類で分ける。ページ削除は参照を直して記録し、資料の取り下げは台帳記録を残して状態を変え、台帳IDは再利用しない。個人情報・秘密情報の完全削除では内容を記録に残さない

## タグ一覧

- （まだ無い）
"""


def init_templates(link_style: str, theme: str) -> dict[str, str]:
    overview_link = "[[overview]]" if link_style == "wikilink" else "[overview](overview.md)"
    return {
        "SCHEMA.md": schema_template(link_style, theme),
        "sources.md": "# 出典台帳\n\n## 分割先\n\n- なし\n",
        "wiki/index.md": (
            "# 目次\n\n## 概要\n\n"
            f"- {overview_link} - wiki 全体の統合見解\n\n"
            "## 概念\n\n<!-- 例: - ページ名へのリンク - 一行要約 -->\n（まだ無い）\n\n"
            "## 実体\n\n<!-- 例: - ページ名へのリンク - 一行要約 -->\n（まだ無い）\n\n"
            "## 統合見解\n\n<!-- 例: - ページ名へのリンク - 一行要約 -->\n（まだ無い）\n"
        ),
        "wiki/log.md": "# ログ\n",
        "wiki/overview.md": "# 概要\n\n（まだ資料の取り込みは無い）\n",
    }


def init_wiki(root: Path, link_style: str = "wikilink", theme: str = "") -> dict:
    """フォルダ構成と雛形を作る。既存のファイル・フォルダには触らない。"""
    if root.exists() and not root.is_dir():
        raise ValueError(f"対象がフォルダではない: {root}")
    templates = init_templates(link_style, theme)
    conflicts = []
    for rel in INIT_DIRS:
        target = root / rel
        if target.exists() and not target.is_dir():
            conflicts.append(f"{rel}（フォルダの場所にファイルがある）")
    for rel in templates:
        target = root / rel
        if target.exists() and not target.is_file():
            conflicts.append(f"{rel}（ファイルの場所にフォルダ等がある）")
    if conflicts:
        raise ValueError("同名の衝突があるため何も作らない: " + "、".join(conflicts))
    created: list[str] = []
    existing: list[str] = []
    for rel in INIT_DIRS:
        target = root / rel
        if target.is_dir():
            existing.append(rel + "/")
        elif target.exists():
            raise ValueError(f"フォルダを作れない（同名のファイルがある）: {target}")
        else:
            target.mkdir(parents=True)
            created.append(rel + "/")
    for rel, text in templates.items():
        target = root / rel
        if target.exists():
            existing.append(rel)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as fh:
            fh.write(text)
        created.append(rel)
    return {"created": created, "existing": existing}


def next_id(root: Path) -> str:
    if not root.is_dir():
        raise ValueError(f"ナレッジフォルダが見つからない: {root}")
    numbers = []
    for ledger in ledger_files(root):
        numbers.extend(int(r.sid.split("-")[1]) for r in parse_ledger(ledger))
    return f"S-{max(numbers, default=0) + 1:03d}"


def search_ledger(root: Path, query: str) -> list[dict]:
    """ID（完全一致）・タイトル・元の場所・元のURL・リポジトリURL（部分一致、大文字小文字を区別しない）で記録を抜き出す。"""
    if not root.is_dir():
        raise ValueError(f"ナレッジフォルダが見つからない: {root}")
    q = query.strip().lower()
    if not q:
        raise ValueError("検索語が空")
    hits = []
    for ledger in ledger_files(root):
        for record in parse_ledger(ledger):
            if (
                q == record.sid.lower()
                or q in record.field("タイトル").lower()
                or q in record.field("元の場所").lower()
                or q in record.field("元のURL").lower()
                or q in record.field("リポジトリURL").lower()
            ):
                hits.append({
                    "id": record.sid,
                    "ledger": ledger.name,
                    "text": f"## {record.sid}\n" + "\n".join(record.raw_lines).strip() + "\n",
                })
    return hits


TEXT_EXTS = {
    ".md", ".markdown", ".mdx", ".txt", ".json", ".ipynb", ".yaml", ".yml",
    ".toml", ".ini", ".conf", ".csv", ".tsv", ".html", ".htm", ".xml", ".svg",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".rb", ".go", ".rs", ".java", ".c",
    ".h", ".cpp", ".cs", ".php", ".sh", ".sql", ".log", ".eml", ".vcf", ".ics",
    ".rst", ".tex", "",
}


def _decode_candidates(raw):
    """厳密に復号できた候補をすべて返す。空なら文字コード不明として未検索に数える。

    早期リターンしない。NUL入りUTF-8やBOMなしUTF-16のように、
    別の文字コードとして偶然復号できてしまうファイルでも、
    本来の候補を検索対象から外さないため。
    """
    if raw.startswith(codecs.BOM_UTF32_LE) or raw.startswith(codecs.BOM_UTF32_BE):
        encodings = ("utf-32",)
    elif raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        encodings = ("utf-16",)
    elif raw.startswith(codecs.BOM_UTF8):
        encodings = ("utf-8-sig",)
    else:
        encodings = (
            "utf-8", "cp932", "euc_jp", "iso2022_jp",
            "utf-32-le", "utf-32-be", "utf-16-le", "utf-16-be",
        )
    texts = []
    for encoding in encodings:
        if encoding == "iso2022_jp" and b"\x1b" not in raw:
            continue
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            # 不正バイト混入・末尾切断でも、読める部分は検索対象にする。
            # 厳密復号の失敗を理由に候補から外すと黙って見落とすため。
            text = raw.decode(encoding, errors="replace")
        if text not in texts:
            texts.append(text)
    return texts

def _line_variants(line: str) -> list[str]:
    variants = [
        unicodedata.normalize("NFC", line),
        unicodedata.normalize("NFKC", line),
    ]
    decoded = unquote(line)
    if decoded != line:
        variants.append(unicodedata.normalize("NFC", decoded))
        variants.append(unicodedata.normalize("NFKC", decoded))
    if "\\u" in line:
        def _pair(m):
            hi, lo = int(m.group(1), 16), int(m.group(2), 16)
            return chr(0x10000 + ((hi - 0xD800) << 10) + (lo - 0xDC00))
        text = re.sub(
            r"\\u([dD][89aAbB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})",
            _pair,
            line,
        )
        text = re.sub(
            r"\\u([0-9a-fA-F]{4})",
            lambda m: chr(int(m.group(1), 16)),
            text,
        )
        variants.append(unicodedata.normalize("NFC", text))
        variants.append(unicodedata.normalize("NFKC", text))
    return [v.casefold() for v in variants]


def find_refs(root: Path, terms: list[str]) -> dict:
    """検索語への参照を洗い出す（読み取り専用）。

    一致した行の本文は返さない（パスと行番号だけ）。
    秘密情報を含む名前のファイルは中身を開かず、件数だけを数える。
    ファイル名自体が検索語に一致する場合はパスを報告し、中身未確認も併記する。
    パーセントエンコード（大小混在・NFD含む）とJSONのunicodeエスケープも探す。
    中身を検索していないファイルは拡張子別に数え、黙って落とさない。
    """
    if not root.is_dir():
        raise ValueError(f"ナレッジフォルダが見つからない: {root}")
    needles = [
        unicodedata.normalize("NFKC", t.strip()).casefold()
        for t in terms if t.strip()
    ]
    if not needles:
        raise ValueError("検索語が空")
    import os
    import stat as stat_mod

    hits = []
    skipped_secret = 0
    unsearched: Counter = Counter()
    for dirpath, dirnames, filenames in os.walk(
        root, onerror=lambda e: unsearched.__setitem__(
            "読めないフォルダ", unsearched["読めないフォルダ"] + 1)
    ):
        current = Path(dirpath)
        rel_dir = current.relative_to(root)
        keep = []
        for d in sorted(dirnames):
            rel_d = rel_dir / d
            if any(n in v for n in needles for v in _line_variants(str(rel_d))):
                hits.append({
                    "path": str(rel_d) + "/",
                    "filename_match": True,
                    "lines": [],
                    "content_unsearched": True,
                })
            if d in (".git", ".hg", ".svn", "__pycache__"):
                unsearched[f"{d}/（内部フォルダ）"] += 1
            elif (current / d).is_symlink():
                unsearched["シンボリックリンク（フォルダ）"] += 1
            else:
                keep.append(d)
        dirnames[:] = keep
        for filename in sorted(filenames):
            path = current / filename
            rel_path = rel_dir / filename
            if path.is_symlink() or not stat_mod.S_ISREG(path.lstat().st_mode):
                unsearched["シンボリックリンク・通常ファイル以外"] += 1
                if any(n in v for n in needles for v in _line_variants(str(rel_path))):
                    hits.append({
                        "path": str(rel_path),
                        "filename_match": True,
                        "lines": [],
                        "content_unsearched": True,
                    })
                continue
            name_variants = _line_variants(str(rel_path))
            filename_match = any(n in v for n in needles for v in name_variants)
            lines: list[int] = []
            content_unsearched = False
            if is_secret_path(rel_path):
                skipped_secret += 1
                content_unsearched = True
            elif path.suffix.lower() in TEXT_EXTS:
                try:
                    raw = path.read_bytes()
                except OSError:
                    unsearched["読めないファイル"] += 1
                    content_unsearched = True
                    raw = None
                if raw is not None:
                    texts = _decode_candidates(raw)
                    if not texts:
                        unsearched["文字コード不明"] += 1
                        content_unsearched = True
                    matched: set[int] = set()
                    for text in texts:
                        for lineno, line in enumerate(text.splitlines(), 1):
                            if any(
                                n in v for n in needles for v in _line_variants(line)
                            ):
                                matched.add(lineno)
                    lines = sorted(matched)
            else:
                unsearched[path.suffix.lower() or "(拡張子なし)"] += 1
                content_unsearched = True
            if filename_match or lines:
                hits.append({
                    "path": str(rel_path),
                    "filename_match": filename_match,
                    "lines": lines,
                    "content_unsearched": content_unsearched,
                })
    return {
        "hits": hits,
        "skipped_secret_files": skipped_secret,
        "unsearched": dict(sorted(unsearched.items())),
    }


def xml_text(element: ET.Element) -> str:
    return "".join(node.text or "" for node in element.findall(".//{*}t"))


def docx_paragraph_text(paragraph: ET.Element) -> str:
    # 段落のタブ位置設定を本文のタブと混同しないよう、run 内の制御文字を拾う。
    namespace = paragraph.tag.rsplit("}", 1)[0] + "}"
    controls = {namespace + "br": "\n", namespace + "tab": "\t"}
    run_controls = {node: controls[node.tag]
                    for run in paragraph.iter(namespace + "r")
                    for node in run if node.tag in controls}
    parts = []
    for node in paragraph.iter():
        if node in run_controls:
            parts.append(run_controls[node])
        elif node.tag.endswith("}t"):
            parts.append(node.text or "")
    return "".join(parts)


def extract_docx(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    body = ET.fromstring(archive.read("word/document.xml")).find(".//{*}body")
    if body is None:
        raise ValueError("Word 文書に本文がありません")
    paragraphs = []
    for element in body:
        if element.tag.endswith("}p"):
            paragraphs.append(docx_paragraph_text(element))
        elif element.tag.endswith("}tbl"):
            for row in element.findall("{*}tr"):
                cells = [" ".join(docx_paragraph_text(p) for p in cell.findall(".//{*}p"))
                         for cell in row.findall("{*}tc")]
                if any(cell.strip() for cell in cells):
                    paragraphs.append(" | ".join(cells))
    return [("", "\n\n".join(paragraphs))]


def extract_xlsx(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels}
    strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        strings = [xml_text(item) for item in shared.findall("{*}si")]
    sections = []
    for sheet in workbook.findall(".//{*}sheet"):
        rel_id = next(value for key, value in sheet.attrib.items() if key.endswith("}id"))
        target = targets[rel_id]
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/")
                                  else posixpath.join("xl", target))
        data = ET.fromstring(archive.read(path))
        rows = []
        for row in data.findall(".//{*}sheetData/{*}row"):
            cells = []
            column = 0
            for cell in row.findall("{*}c"):
                value = cell.findtext("{*}v", default="")
                if cell.get("t") == "s":
                    value = strings[int(value)]
                elif cell.get("t") == "inlineStr":
                    value = xml_text(cell)
                reference = re.fullmatch(r"([A-Z]{1,3})[1-9]\d*", cell.get("r", ""))
                if reference:
                    column = 0
                    for letter in reference.group(1):
                        column = column * 26 + ord(letter) - ord("A") + 1
                    column -= 1
                    if column >= 16384:
                        raise ValueError("Excel のセル参照が列範囲を超えています")
                if column >= len(cells):
                    cells.extend([""] * (column + 1 - len(cells)))
                cells[column] = value
                column += 1
            if any(cell.strip() for cell in cells):
                rows.append(" | ".join(cells))
        sections.append((sheet.attrib["name"], "\n".join(rows)))
    return sections


def extract_pptx(archive: zipfile.ZipFile) -> list[tuple[str, str]]:
    names = set(archive.namelist())
    try:
        presentation = ET.fromstring(archive.read("ppt/presentation.xml"))
        rels = ET.fromstring(archive.read("ppt/_rels/presentation.xml.rels"))
        targets = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels
                   if rel.get("TargetMode") != "External"}
        ordered = []
        for slide_id in presentation.findall("{*}sldIdLst/{*}sldId"):
            rel_id = next(value for key, value in slide_id.attrib.items() if key.endswith("}id"))
            target = targets[rel_id]
            path = posixpath.normpath(target.lstrip("/") if target.startswith("/")
                                      else posixpath.join("ppt", target))
            if path not in names:
                raise KeyError(path)
            ordered.append(path)
        slides = list(enumerate(ordered, 1))
    except (KeyError, StopIteration, ET.ParseError):
        slides = []
    if not slides:
        for name in names:
            match = re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name)
            if match:
                slides.append((int(match.group(1)), name))
    sections = []
    for number, name in sorted(slides):
        slide = ET.fromstring(archive.read(name))
        paragraphs = [xml_text(p) for p in slide.findall(".//{*}p")]
        sections.append((f"スライド {number}", "\n\n".join(paragraphs)))
    return sections


def extract_pdf(source: Path) -> list[tuple[str, str]]:
    executable = shutil.which("pdftotext")
    if executable is None:
        raise ValueError("PDF の抽出には pdftotext（Poppler）が必要です。インストールしてください")
    result = subprocess.run(
        [executable, "-enc", "UTF-8", str(source), "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    )
    pages = result.stdout.decode("utf-8").split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return [(f"ページ {number}", page.strip()) for number, page in enumerate(pages, 1)]


def extract_source(root: Path, source: Path, source_id: str, force: bool = False) -> int:
    if not re.fullmatch(r"S-\d+", source_id):
        raise ValueError("台帳IDは S-001 の形式で指定してください")
    if is_secret_path(source.absolute()) or is_secret_path(source.resolve()):
        raise ValueError("秘密情報ファイルは抽出対象外です")
    source = source.absolute()
    suffix = source.suffix.lower()
    extractors = {".docx": extract_docx, ".xlsx": extract_xlsx, ".pptx": extract_pptx}
    if suffix not in extractors and suffix != ".pdf":
        raise ValueError("未対応の拡張子です。対応形式: .docx, .xlsx, .pptx, .pdf")
    if not root.is_dir():
        raise ValueError("ナレッジフォルダが存在しません")
    if not source.is_file():
        raise ValueError("資料ファイルが存在しません")
    output = root / "raw" / "extracts" / f"{source_id}-{source.stem}.md"
    if (output.exists() or output.is_symlink()) and not force:
        raise ValueError(f"既存ファイルがあるため上書きしない: {output}（上書きは --force）")
    if source.resolve() == output.resolve():
        raise ValueError("抽出先と原本が同じファイルを指しています")
    if suffix == ".pdf":
        sections = extract_pdf(source)
    else:
        with zipfile.ZipFile(source) as archive:
            sections = extractors[suffix](archive)
    text = [
        f"# {source.stem}（抽出テキスト）",
        f"- 台帳ID: {source_id}\n- 元の場所: {source}\n- 抽出日: {date.today().isoformat()}",
    ]
    for heading, body in sections:
        if heading:
            text.append(f"## {heading}")
        text.append(body.strip())
    output.parent.mkdir(parents=True, exist_ok=True)
    content = "\n\n".join(text).rstrip() + "\n"
    if force:
        # 派生物が原本へのハードリンク等でも、原本を書き換えない。
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output.parent, delete=False
        ) as temp:
            temp_path = Path(temp.name)
            try:
                temp.write(content)
                temp.close()
                os.replace(temp_path, output)
            finally:
                temp_path.unlink(missing_ok=True)
    else:
        with output.open("x", encoding="utf-8") as file:
            file.write(content)
    print(f"抽出テキストを書きました: {output}")
    if len(re.sub(r"\s+", "", "".join(body for _, body in sections))) < 10:
        print("警告: 抽出本文が少なすぎます。スキャンPDFなど、OCR が必要な可能性があります", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="llm_wiki.py", description="llm-wiki 同梱CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_lint = sub.add_parser("lint", help="機械的な点検を行い報告する（読み取り専用）")
    p_lint.add_argument("root", nargs="?", default=".", help="ナレッジフォルダ（既定: カレント）")
    p_lint.add_argument("--json", action="store_true", help="JSONで出力する")
    p_lint.add_argument(
        "--strict", action="store_true", help="情報・未確認以外の指摘があれば終了コード1にする（既定は常に0）"
    )

    p_convert = sub.add_parser("convert-links", help="wiki のページリンク形式を変換する（既定は差分表示）")
    p_convert.add_argument("root", help="ナレッジフォルダ")
    p_convert.add_argument("--to", required=True, choices=["wikilink", "markdown"])
    p_convert.add_argument("--write", action="store_true", help="変換結果を書き込む")

    p_check = sub.add_parser("check-sources", help="取り込み元の更新を調べる（読み取り専用）")
    p_check.add_argument("root", help="ナレッジフォルダ")
    p_check.add_argument("--online", action="store_true", help="URLへのアクセスを許可する")
    p_check.add_argument("--timeout", type=float, default=30, help="URL取得のタイムアウト（秒）")

    p_scan = sub.add_parser("scan", help="フォルダの一覧・件数・内訳と除外要約を表示する（読み取り専用）")
    p_scan.add_argument("path", help="資料フォルダ")
    p_scan.add_argument("--no-recursive", action="store_true", help="サブフォルダを含めない")
    p_scan.add_argument("--exclude", action="append", default=[], help="追加の除外パターン（複数可）")
    p_scan.add_argument("--json", action="store_true", help="JSONで出力する")

    p_manifest = sub.add_parser("manifest", help="マニフェストの生成・照合を行う")
    p_manifest.add_argument("path", help="資料フォルダ")
    p_manifest.add_argument("--write", metavar="FILE", help="マニフェストをこのファイルへ書く（明示したときだけ書き込む）")
    p_manifest.add_argument("--check", metavar="FILE", help="既存マニフェストと照合して差分を報告する")
    p_manifest.add_argument("--id", default="", help="台帳ID（生成時に記録）")
    p_manifest.add_argument("--title", default="", help="資料名（生成時に記録）")
    p_manifest.add_argument("--state", default="未処理", help="取り込み状態（生成時に記録）")
    p_manifest.add_argument("--branch", default="", help="ブランチ（生成時に記録）")
    p_manifest.add_argument("--commit", default="", help="対象コミット（生成時に記録）")
    p_manifest.add_argument("--read-target", default="", help="読取対象（生成時に記録）")
    p_manifest.add_argument("--force", action="store_true", help="既存マニフェストへの上書きを明示する")
    p_manifest.add_argument("--no-recursive", action="store_true", help="サブフォルダを含めない")
    p_manifest.add_argument("--exclude", action="append", default=[], help="追加の除外パターン（複数可）")
    p_manifest.add_argument("--json", action="store_true", help="JSONで出力する（照合時）")

    p_init = sub.add_parser("init", help="ナレッジフォルダの構成と雛形を作る（既存ファイルは上書きしない）")
    p_init.add_argument("root", help="ナレッジフォルダ")
    p_init.add_argument("--link-style", choices=["wikilink", "markdown"], default="wikilink", help="リンク形式（既定: wikilink）")
    p_init.add_argument("--theme", default="", help="テーマ（SCHEMA.md 雛形へ反映）")
    p_init.add_argument("--json", action="store_true", help="JSONで出力する")

    p_next = sub.add_parser("next-id", help="台帳の次のIDを返す（読み取り専用）")
    p_next.add_argument("root", nargs="?", default=".", help="ナレッジフォルダ（既定: カレント）")

    p_search = sub.add_parser("ledger-search", help="台帳記録をID・タイトル・元の場所・元のURL・リポジトリURLで抜き出す（読み取り専用）")
    p_search.add_argument("root", help="ナレッジフォルダ")
    p_search.add_argument("query", help="ID・タイトル・元の場所・元のURL・リポジトリURLの検索語")
    p_search.add_argument("--json", action="store_true", help="JSONで出力する")

    p_refs = sub.add_parser("refs", help="検索語への参照を洗い出す（読み取り専用、行の本文は出さない）")
    p_refs.add_argument("root", help="ナレッジフォルダ")
    p_refs.add_argument("terms", nargs="+", help="ページ名・台帳ID・資料名などの検索語（複数可）")
    p_refs.add_argument("--json", action="store_true", help="JSONで出力する")

    p_extract = sub.add_parser("extract", help="PDF・Office 文書からテキストを抽出する")
    p_extract.add_argument("root", help="ナレッジフォルダ")
    p_extract.add_argument("source", help="資料ファイル")
    p_extract.add_argument("--id", required=True, help="台帳ID")
    p_extract.add_argument("--force", action="store_true", help="既存の抽出テキストへの上書きを明示する")

    args = parser.parse_args(argv)
    if args.command == "extract":
        try:
            return extract_source(Path(args.root), Path(args.source), args.id, args.force)
        except (OSError, ValueError, KeyError, IndexError, StopIteration, RuntimeError,
                ET.ParseError, zipfile.BadZipFile, subprocess.CalledProcessError) as exc:
            print(f"エラー: 抽出に失敗しました（{exc}）", file=sys.stderr)
            return 2
    if args.command == "check-sources":
        try:
            return check_sources(Path(args.root), args.online, args.timeout)
        except (OSError, ValueError) as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
    if args.command == "convert-links":
        try:
            return convert_links(Path(args.root), args.to, args.write)
        except (OSError, ValueError) as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
    if args.command == "lint":
        try:
            findings = lint(Path(args.root))
        except ValueError as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(findings, ensure_ascii=False, indent=2))
        else:
            print_lint(findings)
        if args.strict and any(findings[c] for c in CATEGORIES if c not in ("未確認", "情報（タグ）", "情報（孤立ページ）")):
            return 1
        return 0
    if args.command == "scan":
        try:
            included, excluded = scan_folder(
                Path(args.path), not args.no_recursive, args.exclude
            )
        except ValueError as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
        breakdown = Counter(p.suffix.lower() or "(拡張子なし)" for p in included)
        if args.json:
            print(json.dumps({
                "count": len(included),
                "files": [str(p) for p in included],
                "breakdown": dict(sorted(breakdown.items())),
                "excluded": dict(sorted(excluded.items())),
            }, ensure_ascii=False, indent=2))
        else:
            print(f"# 走査結果: {args.path}")
            print()
            print(f"- 対象ファイル: {len(included)}件")
            print("- 内訳: " + ("、".join(f"{k} {v}件" for k, v in sorted(breakdown.items())) or "なし"))
            print("- 除外: " + ("、".join(f"{k} {v}件" for k, v in sorted(excluded.items())) or "なし"))
            print()
            for p in included:
                print(f"- {p}")
        return 0
    if args.command == "manifest":
        base = Path(args.path)
        if args.write and args.check:
            print("エラー: --write と --check は同時に指定できない", file=sys.stderr)
            return 2
        if args.json and not args.check:
            print("エラー: --json は --check のときだけ使える", file=sys.stderr)
            return 2
        try:
            if args.check:
                result = check_manifest(
                    base, Path(args.check), not args.no_recursive, args.exclude
                )
                if args.json:
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                else:
                    print(f"# マニフェスト照合: {args.check}")
                    print()
                    for key in ("追加", "削除", "変更", "改名候補", "秘密行（要約）"):
                        items = result[key]
                        print(f"- {key}: {len(items)}件" + ("" if not items else " — " + "、".join(items)))
                return 0
            included, excluded = scan_folder(base, not args.no_recursive, args.exclude)
        except (ValueError, FileNotFoundError) as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
        text = render_manifest(base, included, excluded, args.id, args.title, args.state, not args.no_recursive, args.exclude, args.branch, args.commit, args.read_target)
        if args.write:
            out = Path(args.write)
            if out.exists() and not args.force:
                print(f"エラー: 既存ファイルがあるため上書きしない: {out}（上書きは --force）", file=sys.stderr)
                return 2
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
            print(f"マニフェストを書きました: {out}（{len(included)}件）")
        else:
            print(text, end="")
        return 0
    if args.command == "init":
        try:
            result = init_wiki(Path(args.root), args.link_style, " ".join(args.theme.split()))
        except (ValueError, OSError) as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"# 初期化: {args.root}")
            print()
            print("- 作成: " + ("、".join(result["created"]) or "なし"))
            print("- 既存（変更なし）: " + ("、".join(result["existing"]) or "なし"))
        return 0
    if args.command == "next-id":
        try:
            print(next_id(Path(args.root)))
        except ValueError as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.command == "ledger-search":
        try:
            hits = search_ledger(Path(args.root), args.query)
        except ValueError as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(hits, ensure_ascii=False, indent=2))
        elif not hits:
            print("該当する記録はありません")
        else:
            for hit in hits:
                print(f"<!-- {hit['ledger']} -->")
                print(hit["text"])
        return 0
    if args.command == "refs":
        try:
            result = find_refs(Path(args.root), args.terms)
        except ValueError as exc:
            print(f"エラー: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print("# 参照の洗い出し")
            print()
            if not result["hits"]:
                print("- 該当なし")
            for hit in result["hits"]:
                parts = []
                if hit["filename_match"]:
                    parts.append("ファイル名が一致")
                if hit["lines"]:
                    parts.append("行: " + "、".join(str(n) for n in hit["lines"]))
                if hit.get("content_unsearched"):
                    parts.append("中身未確認")
                print(f"- {hit['path']}（{' / '.join(parts)}）")
            if result["skipped_secret_files"]:
                print(f"- 中身を開かなかった秘密情報ファイル: {result['skipped_secret_files']}件（件数のみ）")
            if result["unsearched"]:
                detail = "、".join(f"{k} {v}件" for k, v in result["unsearched"].items())
                print(f"- 中身を検索していないファイル: {detail}（該当なしでも未検索分は別途確認）")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
