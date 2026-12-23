import hashlib
import io
from contextlib import redirect_stdout, redirect_stderr
from datetime import date
from zipfile import ZipFile
from unittest.mock import patch
from urllib.error import HTTPError
import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "llm_wiki", ROOT / "skills/llm-wiki/scripts/llm_wiki.py"
)
llm_wiki = importlib.util.module_from_spec(SPEC)
sys.modules["llm_wiki"] = llm_wiki
SPEC.loader.exec_module(llm_wiki)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_wiki(base: Path) -> Path:
    write(base / "SCHEMA.md", "# 作法\n\n- link_style: wikilink\n")
    write(
        base / "sources.md",
        "# 出典台帳\n\n## S-001\n\n- タイトル: 資料\n- 方式: copy\n"
        "- 元の場所: /sample/a.md\n- 保管先: [raw/S-001-a.md](raw/S-001-a.md)\n"
        "- ハッシュ: 不明\n- 取り込み状態: 取り込み済み\n",
    )
    write(base / "raw/S-001-a.md", "資料\n")
    write(
        base / "wiki/index.md",
        "# 目次\n\n- [[overview]] - 概要\n- [[概念A]] - A\n",
    )
    write(base / "wiki/log.md", "# ログ\n")
    write(base / "wiki/overview.md", "# 概要\n\n[[概念A]] を参照。\n")
    write(
        base / "wiki/concepts/概念A.md",
        "---\nsources:\n  - \"S-001 — 節\"\n---\n\n# 概念A\n\n## 詳細\n\n本文。[[overview]] も参照。\n\n"
        "## 出典\n\n- [S-001](../../sources.md#s-001) — 節\n",
    )
    return base


class ConvertLinksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = make_wiki(Path(self.tmp.name))

    def run_convert(self, to, *args):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = llm_wiki.main(["convert-links", str(self.base), "--to", to, *args])
        return code, output.getvalue(), errors.getvalue()

    def test_preview_and_write_roundtrip(self):
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.base.rglob("*") if p.is_file()}
        code, diff, errors = self.run_convert("markdown")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("--- a/wiki/index.md", diff)
        self.assertIn("+[概念A](concepts/概念A.md) を参照。", diff)
        self.assertIn("+- link_style: markdown", diff)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                  for p in self.base.rglob("*") if p.is_file()})
        self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
        self.assertIn("link_style: markdown", (self.base / "SCHEMA.md").read_text())
        self.assertIn("[overview](../overview.md)",
                      (self.base / "wiki/concepts/概念A.md").read_text())
        self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
        self.assertEqual({p: data for p, (data, _) in before.items()},
                         {p: p.read_bytes() for p in before})

    def test_alias_display_heading_and_encoding(self):
        write(self.base / "wiki/entities/認証 トークン(旧).md",
              "---\naliases: [token, 旧認証]\n---\n# 認証\n## More Details\n")
        log = self.base / "wiki/log.md"
        write(log, "[[token]] [[旧認証#More Details|保管の注意]]\n")
        self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
        self.assertEqual(log.read_text(),
                         "[token](entities/認証%20トークン%28旧%29.md) "
                         "[保管の注意](entities/認証%20トークン%28旧%29.md#more-details)\n")
        self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
        self.assertEqual(log.read_text(),
                         "[[認証 トークン(旧)|token]] [[認証 トークン(旧)#more-details|保管の注意]]\n")

    def test_preserve_code_and_non_page_links(self):
        log = self.base / "wiki/log.md"
        protected = (
            "`[[概念A]]` ``[A](concepts/概念A.md)``\n"
            "````md\n```\n[[概念A]] [A](concepts/概念A.md)\n````\n"
            "~~~\n[[概念A]] [A](concepts/概念A.md)\n~~~\n"
            "> ```md\n> [[概念A]] [A](concepts/概念A.md)\n> ```\n"
            "`複数行\n[[概念A]] [A](concepts/概念A.md)`\n"
            "\n    [[概念A]] [A](concepts/概念A.md)\n\n"
            "[web](https://example.test/a.md) [S-001](../sources.md#s-001) "
            "[raw](../raw/S-001-a.md) [extract](../raw/extracts/example.md)\n"
            "![A](concepts/概念A.md) ![[概念A]]\n"
        )
        write(log, protected + "[[概念A]]\n")
        self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
        self.assertEqual(log.read_text(), protected + "[概念A](concepts/概念A.md)\n")
        self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
        self.assertEqual(log.read_text(), protected + "[[概念A]]\n")

    def test_unclosed_fence_ends_with_blockquote(self):
        log = self.base / "wiki/log.md"
        for protected, prefix in (
            ("> ```md\n> [[overview]] [overview](overview.md)\n", ""),
            ("> ~~~\n> [[overview]] [overview](overview.md)\n\n", ""),
            ("> > ```\n> > [[overview]] [overview](overview.md)\n", "> "),
            ("> ```\n> [[overview]] [overview](overview.md)\n\n", "> "),
        ):
            with self.subTest(protected=protected, prefix=prefix):
                write(log, protected + prefix + "[[overview]]\n")
                self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
                self.assertEqual(log.read_text(), protected + prefix + "[overview](overview.md)\n")
                self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
                self.assertEqual(log.read_text(), protected + prefix + "[[overview]]\n")

    def test_inline_code_does_not_cross_blank_paragraph_boundary(self):
        log = self.base / "wiki/log.md"
        for blank_line in ("\n", " \t\n", ">\n"):
            with self.subTest(blank_line=blank_line):
                prefix = "> " if blank_line.startswith(">") else ""
                before = prefix + "unmatched `\n" + blank_line
                after = " ` unmatched\n"
                write(log, before + prefix + "[[overview]]" + after)
                self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
                self.assertEqual(log.read_text(), before + prefix + "[overview](overview.md)" + after)
                self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
                self.assertEqual(log.read_text(), before + prefix + "[[overview]]" + after)

    def test_unresolved_and_ambiguous_links(self):
        log = self.base / "wiki/log.md"
        write(self.base / "wiki/entities/duplicate.md", "---\naliases:\n  - 概念A\n---\n")
        write(log, "[[未作成]] [[概念A]] [[overview#missing]] [[overview]]\n")
        code, _, errors = self.run_convert("markdown", "--write")
        self.assertEqual(code, 1)
        for item in ("未変換: 5件", "wiki/log.md:1", "[[未作成]]", "曖昧", "見出しが無い"):
            self.assertIn(item, errors)
        self.assertEqual(log.read_text(),
                         "[[未作成]] [[概念A]] [[overview#missing]] [overview](overview.md)\n")
        write(log, "[missing](absent.md) [ambiguous](concepts/概念A.md)\n")
        code, _, errors = self.run_convert("wikilink", "--write")
        self.assertEqual(code, 1)
        self.assertIn("absent.md", errors)
        self.assertIn("曖昧", errors)
        self.assertEqual(log.read_text(), "[missing](absent.md) [ambiguous](concepts/概念A.md)\n")

    def test_preserve_indented_code_in_lists_and_quotes(self):
        log = self.base / "wiki/log.md"
        for prefix, indent in (("- item\n\n", "      "),
                               ("10. item\n\n", "        "),
                               ("> paragraph\n>\n", ">     "),
                               ("> - item\n>\n", ">       "),
                               ("- outer\n  - inner\n\n", "        ")):
            with self.subTest(prefix=prefix):
                protected = prefix + indent + "[[overview]] [overview](overview.md)\n" + indent + "- [[overview]]\n\n"
                write(log, protected + "[[overview]]\n")
                self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
                self.assertEqual(log.read_text(), protected + "[overview](overview.md)\n")
                self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
                self.assertEqual(log.read_text(), protected + "[[overview]]\n")
        write(log, "- item\n\n  [[overview]]\n\n> [[overview]]\n")
        self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
        self.assertEqual(log.read_text(), "- item\n\n  [overview](overview.md)\n\n> [overview](overview.md)\n")

    def test_table_display_separator_roundtrip(self):
        log = self.base / "wiki/log.md"
        before = ("| [label](overview.md) | Other |\n| --- | --- |\n"
                  "| [shown](overview.md) | [overview](overview.md) |\n\n"
                  "Name | Other\n--- | ---\n[shown](overview.md) | text\n"
                  "[single](overview.md)\n\n"
                  "[shown](overview.md)\n")
        write(log, before)
        self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
        self.assertEqual(log.read_text(),
                         "| [[overview\\|label]] | Other |\n| --- | --- |\n"
                         "| [[overview\\|shown]] | [[overview]] |\n\n"
                         "Name | Other\n--- | ---\n[[overview\\|shown]] | text\n"
                         "[[overview\\|single]]\n\n"
                         "[[overview|shown]]\n")
        self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
        self.assertEqual(log.read_text(), before)

    def test_heading_with_inline_code(self):
        write(self.base / "wiki/overview.md", "# 概要\n\n## Use `foo`\n\n## Use `foo`\n")
        log = self.base / "wiki/log.md"
        write(log, "[[overview#Use foo|first]] [[overview#use-foo-1|second]]\n")
        self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
        self.assertEqual(log.read_text(), "[first](overview.md#use-foo) [second](overview.md#use-foo-1)\n")
        self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
        self.assertEqual(log.read_text(), "[[overview#use-foo|first]] [[overview#use-foo-1|second]]\n")

    def test_reference_destination_with_spaces(self):
        write(self.base / "wiki/認証 トークン.md", "# 認証\n")
        log = self.base / "wiki/log.md"
        definition = "\n[id]: <認証 トークン.md>\n"
        write(log, "[label][id] [id][] [id]\n" + definition)
        self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
        self.assertEqual(log.read_text(), "[[認証 トークン|label]] [[認証 トークン|id]] [[認証 トークン|id]]\n" + definition)
        missing = "[label][id]\n\n[id]: <存在しない ページ.md>\n"
        write(log, missing)
        code, _, errors = self.run_convert("wikilink", "--write")
        self.assertEqual(code, 1)
        self.assertIn("wiki/log.md:1 [label][id]", errors)
        self.assertEqual(log.read_text(), missing)

    def test_missing_schema_setting_and_invalid_input(self):
        schema = self.base / "SCHEMA.md"
        write(schema, "# 作法\n")
        code, diff, errors = self.run_convert("markdown")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("+- link_style: markdown", diff)
        self.assertEqual(schema.read_text(), "# 作法\n")
        self.assertEqual(self.run_convert("markdown", "--write")[0], 0)
        self.assertEqual(schema.read_text(), "# 作法\n\n- link_style: markdown\n")
        write(schema, "# 作法\n\n- テーマ: 認証\n- 既存ルール\n\n## タグ一覧\n\n- 認証\n")
        self.assertEqual(self.run_convert("wikilink", "--write")[0], 0)
        self.assertEqual(schema.read_text(), "# 作法\n\n- テーマ: 認証\n- link_style: wikilink\n- 既存ルール\n\n## タグ一覧\n\n- 認証\n")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(llm_wiki.main(["convert-links", str(self.base / "absent"),
                                            "--to", "markdown"]), 2)

class CheckSourcesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        write(self.base / "wiki/page.md", "sources: [S-001]\n[同じ資料](../sources.md#s-001)\n[資料](../sources.md#s-002)\nS-003")

    def run_check(self, *args):
        output = io.StringIO()
        with redirect_stdout(output):
            code = llm_wiki.main(["check-sources", str(self.base), *args])
        return code, output.getvalue()

    def assert_url_request(self, opener, url, timeout=30):
        opener.assert_called_once()
        args, kwargs = opener.call_args
        self.assertEqual(len(args), 1)
        self.assertIsInstance(args[0], llm_wiki.request.Request)
        self.assertEqual(args[0].full_url, url)
        self.assertEqual(args[0].get_header("User-agent"), "llm-wiki-check-sources/1.0")
        self.assertEqual(kwargs, {"timeout": timeout})

    def test_local_sources(self):
        write(self.base / "a.txt", "abc")
        digest = hashlib.sha256(b"abc").hexdigest()
        write(self.base / "sources.md",
              f"## S-001\n- 元の場所: a.txt\n- ハッシュ: {digest}\n- サイズ: 3 bytes\n"
              "## S-002\n- 元の場所: a.txt\n- サイズ: 4 bytes\n"
              "## S-003\n- 元の場所: absent.txt\n")
        write(self.base / "sources-extra.md",
              "## S-004\n- 元の場所: a.txt\n"
              "## S-005\n- 取り込み状態: 取り下げ\n")
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.base.rglob("*") if p.is_file()}
        code, output = self.run_check()
        self.assertEqual(code, 1)
        for item in ("変更なし: 1件", "変更あり: 1件", "消えた: 1件",
                     "調べられない: 1件", "対象外: 1件", "基準なし"):
            self.assertIn(item, output)
        self.assertEqual(output.count("wiki/page.md"), 3)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                 for p in self.base.rglob("*") if p.is_file()})

    def test_excluded_sources_with_details(self):
        write(self.base / "sources.md",
              "## S-001\n- 元の場所: absent.txt\n- 取り込み状態: 取り下げ（2026-12-19、理由）\n"
              "## S-002\n- 元の場所: absent.txt\n- 取り込み状態: 完全削除済み（2026-12-19）\n"
              "## S-003\n- 元の場所: absent.txt\n- 取り込み状態: 取り下げ 2026-12-19\n")
        code, output = self.run_check()
        self.assertEqual(code, 0)
        self.assertIn("対象外: 3件", output)
        for sid in ("S-001", "S-002", "S-003"):
            self.assertNotIn(sid, output)

    def test_online_matching_headers_changed_body(self):
        digest = hashlib.sha256(b"old").hexdigest()
        modified = "Wed, 21 Oct 2015 07:28:00 GMT"
        write(self.base / "sources.md",
              '## S-001\n- 元の場所: https://example.test/\n- ETag: "same"\n'
              f"- Last-Modified: {modified}\n- ハッシュ: {digest}\n")
        body = io.BytesIO(b"new")
        body.headers = {"ETag": '"same"', "Last-Modified": modified}
        with patch.object(llm_wiki.request, "urlopen", return_value=body):
            code, output = self.run_check("--online")
        self.assertEqual(code, 1)
        self.assertIn("変更あり: 1件", output)
        self.assertIn("不一致: SHA-256", output)

    def test_online_matching_body_changed_headers(self):
        digest = hashlib.sha256(b"abc").hexdigest()
        modified = "Wed, 21 Oct 2015 07:28:00 GMT"
        for confirmation in (False, True):
            prefix = "確認先" if confirmation else ""
            url_field = "確認先URL" if confirmation else "元の場所"
            for headers in (
                    {"ETag": '"new"', "Last-Modified": modified},
                    {"ETag": '"old"', "Last-Modified": "Thu, 22 Oct 2015 07:28:00 GMT"},
                    {"ETag": '"new"', "Last-Modified": "Thu, 22 Oct 2015 07:28:00 GMT"},
                    {"ETag": '"new"'}):
                with self.subTest(confirmation=confirmation, headers=headers):
                    write(self.base / "sources.md",
                          f"## S-001\n- {url_field}: https://example.test/\n"
                          f'- {prefix}ETag: "old"\n- {prefix}Last-Modified: {modified}\n'
                          f"- {prefix}ハッシュ: {digest}\n")
                    body = io.BytesIO(b"abc")
                    body.headers = headers
                    with patch.object(llm_wiki.request, "urlopen", return_value=body) as opener:
                        code, output = self.run_check("--online")
                    self.assert_url_request(opener, "https://example.test/")
                    self.assertEqual(code, 0)
                    self.assertIn("変更なし: 1件", output)
                    self.assertIn("変更あり: 0件", output)
                    self.assertIn("一致: SHA-256（ヘッダー差異あり）", output)

    def test_online_without_hash_uses_headers(self):
        for etag, expected_code, expected in (
                ('"old"', 0, "一致: ETag"),
                ('"new"', 1, "不一致: ETag"),
                (None, 0, "取得できない比較項目: ETag")):
            with self.subTest(etag=etag):
                write(self.base / "sources.md",
                      '## S-001\n- 確認先URL: https://example.test/\n'
                      '- 確認先ETag: "old"\n- 確認先ハッシュ: 不明\n')
                body = io.BytesIO(b"abc")
                body.headers = {"ETag": etag} if etag else {}
                with patch.object(llm_wiki.request, "urlopen", return_value=body):
                    code, output = self.run_check("--online")
                self.assertEqual(code, expected_code)
                self.assertIn(expected, output)

    def test_dynamic_online_source(self):
        digest = hashlib.sha256(b"old").hexdigest()
        write(self.base / "sources-extra.md",
              '## S-001\n- 元の場所: https://example.test/\n- ETag: "old"\n'
              f"- ハッシュ: {digest}\n- 更新確認: 動的\n")
        body = io.BytesIO(b"new")
        body.headers = {"ETag": '"new"'}
        with patch.object(llm_wiki.request, "urlopen", return_value=body) as opener, \
                patch.object(body, "read", wraps=body.read) as read:
            code, output = self.run_check("--online")
        self.assert_url_request(opener, "https://example.test/")
        read.assert_not_called()
        self.assertEqual(code, 0)
        for item in ("変更あり: 0件", "消えた: 0件", "調べられない: 1件",
                     "動的ページ", "取得成功"):
            self.assertIn(item, output)

    def test_confirmation_url(self):
        digest = hashlib.sha256(b"old").hexdigest()
        modified = "Wed, 21 Oct 2015 07:28:00 GMT"
        for dynamic in ("", "- 更新確認: 動的\n"):
            with self.subTest(dynamic=dynamic):
                write(self.base / "sources.md",
                      "## S-001\n- 元の場所: https://example.test/\n"
                      "- 確認先URL: [README](https://example.test/README.md)\n"
                      f'- 確認先ETag: "old"\n- 確認先Last-Modified: {modified}\n- 確認先ハッシュ: {digest}\n'
                      + dynamic)
                body = io.BytesIO(b"new")
                body.headers = {"ETag": '"new"', "Last-Modified": "Thu, 22 Oct 2015 07:28:00 GMT"}
                with patch.object(llm_wiki.request, "urlopen", return_value=body) as opener:
                    code, output = self.run_check("--online")
                self.assert_url_request(opener, "https://example.test/README.md")
                self.assertEqual(code, 1)
                self.assertIn("変更あり: 1件", output)
                self.assertIn("確認先URL / 不一致: ETag、Last-Modified、SHA-256", output)
                self.assertNotIn("存在確認のみ", output)

    def test_confirmation_url_local_source(self):
        write(self.base / "raw/a.txt", "abc")
        digest = hashlib.sha256(b"abc").hexdigest()
        confirmation_digest = hashlib.sha256(b"remote").hexdigest()
        write(self.base / "sources.md",
              "## S-001\n- 元の場所: absent.txt\n- 方式: copy\n- 保管先: raw/a.txt\n"
              f"- 確認先URL: http://example.test/a.txt\n- ハッシュ: {digest}\n"
              '- ETag: "original"\n- Last-Modified: Wed, 21 Oct 2015 07:28:00 GMT\n'
              f'- 確認先ハッシュ: {confirmation_digest}\n- 確認先ETag: "remote"\n'
              '- 確認先Last-Modified: Thu, 22 Oct 2015 07:28:00 GMT\n')
        body = io.BytesIO(b"remote")
        body.headers = {"ETag": '"remote"', "Last-Modified": "Thu, 22 Oct 2015 07:28:00 GMT"}
        with patch.object(llm_wiki.request, "urlopen", return_value=body) as opener, \
                patch.object(llm_wiki, "check_local_source") as local:
            code, output = self.run_check("--online")
        self.assert_url_request(opener, "http://example.test/a.txt")
        local.assert_not_called()
        self.assertEqual(code, 0)
        self.assertIn("変更なし: 1件", output)
        self.assertIn("確認先URL / 一致: ETag、Last-Modified、SHA-256", output)
        self.assertIn("保管先: 存在する", output)
        self.assertEqual(llm_wiki.lint(self.base)["警告（ハッシュ不一致）"], [])
        write(self.base / "raw/a.txt", "remote")
        findings = llm_wiki.lint(self.base)["警告（ハッシュ不一致）"]
        self.assertEqual(len(findings), 1)
        self.assertIn(f"記録 {digest} / 実測 {confirmation_digest}", findings[0])

    def test_confirmation_url_preserves_destination(self):
        for url in (
                "https://en.wikipedia.org/w/api.php?action=query&prop=info%7Crevisions&titles=Example",
                "https://example.test/Example%20page.md?q=a%26b",
                "https://example.test/Example_(example).md",
                "https://example.test/Example_(a_(b)).md?q=x%28y%29#section"):
            for value in (url, f"[資料]({url})", f'[資料]({url} "title")',
                          f'[資料](<{url}> "title")'):
                with self.subTest(value=value):
                    write(self.base / "sources.md", f"## S-001\n- 確認先URL: {value}\n")
                    body = io.BytesIO(b"abc")
                    body.headers = {}
                    with patch.object(llm_wiki.request, "urlopen", return_value=body) as opener:
                        code, output = self.run_check("--online")
                    self.assert_url_request(opener, url)
                    self.assertEqual(code, 0)
                    self.assertIn("確認先URL / 基準なし", output)

    def test_confirmation_url_resolves_markdown_escapes(self):
        escaped = r"https://example.test/Example_\(a\).md?q=a%20b%26c%7Cd&amp;page=2&#38;sort=asc"
        decoded = "https://example.test/Example_(a).md?q=a%20b%26c%7Cd&page=2&sort=asc"
        for value, expected in (
                (f"[資料]({escaped})", decoded),
                (f'[資料](<{escaped}> "title")', decoded),
                (escaped, escaped)):
            with self.subTest(value=value):
                write(self.base / "sources.md", f"## S-001\n- 確認先URL: {value}\n")
                body = io.BytesIO(b"abc")
                body.headers = {}
                with patch.object(llm_wiki.request, "urlopen", return_value=body) as opener:
                    code, output = self.run_check("--online")
                self.assert_url_request(opener, expected)
                self.assertEqual(code, 0)
                self.assertIn("確認先URL / 基準なし", output)

    def test_empty_confirmation_url_preserves_original_comparison(self):
        write(self.base / "a b.txt", "abc")
        digest = hashlib.sha256(b"abc").hexdigest()
        other_digest = hashlib.sha256(b"other").hexdigest()
        write(self.base / "sources.md",
              f"## S-001\n- 元の場所: [資料](a%20b.txt)\n- ハッシュ: {digest}\n"
              f"- 確認先URL: \n- 確認先ハッシュ: {other_digest}\n"
              "## S-002\n- 元の場所: https://example.test/\n- 確認先URL:\n"
              f"- ハッシュ: {digest}\n- 確認先ハッシュ: {other_digest}\n"
              "## S-003\n- 元の場所: a b.txt\n- 確認先URL:\n- 更新確認: 動的\n")
        body = io.BytesIO(b"abc")
        body.headers = {}
        with patch.object(llm_wiki.request, "urlopen", return_value=body) as opener:
            code, output = self.run_check("--online")
        self.assert_url_request(opener, "https://example.test/")
        self.assertEqual(code, 0)
        self.assertIn("変更なし: 2件", output)
        self.assertIn("調べられない: 1件", output)
        self.assertIn("動的ページ（存在確認のみ）", output)
        self.assertNotIn("確認先URL /", output)

    def test_confirmation_url_not_found(self):
        url = "https://example.test/absent.md"
        write(self.base / "sources.md",
              f"## S-001\n- 元の場所: https://example.test/\n- 確認先URL: {url}\n"
              "- 更新確認: 動的\n")
        failure = HTTPError(url, 404, "error", {}, None)
        with patch.object(llm_wiki.request, "urlopen", side_effect=failure) as opener:
            code, output = self.run_check("--online")
        self.assert_url_request(opener, url)
        self.assertEqual(code, 1)
        self.assertIn("消えた: 1件", output)
        self.assertIn("確認先URL / HTTP 404", output)

    def test_confirmation_url_without_baseline(self):
        digest = hashlib.sha256(b"abc").hexdigest()
        write(self.base / "sources.md",
              "## S-001\n- 元の場所: https://example.test/\n"
              "- 確認先URL: https://example.test/a.md\n"
              f'- ハッシュ: {digest}\n- ETag: "original"\n'
              '- Last-Modified: Wed, 21 Oct 2015 07:28:00 GMT\n')
        body = io.BytesIO(b"abc")
        body.headers = {"ETag": '"remote"', "Last-Modified": "Thu, 22 Oct 2015 07:28:00 GMT"}
        with patch.object(llm_wiki.request, "urlopen", return_value=body) as opener:
            code, output = self.run_check("--online")
        self.assert_url_request(opener, "https://example.test/a.md")
        self.assertEqual(code, 0)
        self.assertIn("調べられない: 1件", output)
        self.assertIn("確認先URL / 基準なし", output)
        self.assertIn(f'現在: ETag="remote"、Last-Modified=Thu, 22 Oct 2015 07:28:00 GMT、SHA-256={digest}', output)

    def test_confirmation_url_offline(self):
        write(self.base / "sources.md",
              "## S-001\n- 元の場所: absent.txt\n- 更新確認: 動的\n"
              "- 確認先URL: https://example.test/a.txt\n")
        with patch.object(llm_wiki.request, "urlopen") as opener, \
                patch.object(llm_wiki, "check_local_source") as local:
            code, output = self.run_check()
        opener.assert_not_called()
        local.assert_not_called()
        self.assertEqual(code, 0)
        self.assertIn("調べられない: 1件", output)
        self.assertIn("確認先URL / --online 未指定", output)

    def test_invalid_confirmation_url(self):
        for url, reason in (("不明", "不明"), ("なし", "不明"), ("未確認", "不明"),
                            ("ftp://example.test/", "HTTP/HTTPS URL"),
                            ("a.txt", "HTTP/HTTPS URL"), ("https://", "不正なURL"),
                            ("https://example.test:invalid/", "不正なURL"),
                            ("https://[invalid", "不正なURL"), ("[空]( )", "不正なURL")):
            with self.subTest(url=url):
                write(self.base / "sources.md",
                      "## S-001\n- 元の場所: https://example.test/\n"
                      f"- 確認先URL: {url}\n")
                with patch.object(llm_wiki.request, "urlopen") as opener, \
                        patch.object(llm_wiki, "check_local_source") as local:
                    code, output = self.run_check("--online")
                opener.assert_not_called()
                local.assert_not_called()
                self.assertEqual(code, 0)
                self.assertIn("調べられない: 1件", output)
                self.assertIn("確認先URL / " + reason, output)

    def test_dynamic_online_failure(self):
        write(self.base / "sources.md",
              "## S-001\n- 元の場所: https://example.test/\n- 更新確認: 動的\n")
        for http_status, expected_code, expected_count in (
                (403, 0, "調べられない: 1件"),
                (404, 1, "消えた: 1件"),
                (410, 1, "消えた: 1件")):
            with self.subTest(http_status=http_status):
                failure = HTTPError("https://example.test/", http_status, "error", {}, None)
                with patch.object(llm_wiki.request, "urlopen", side_effect=failure):
                    code, output = self.run_check("--online")
                self.assertEqual(code, expected_code)
                self.assertIn(expected_count, output)
                self.assertIn("動的ページ", output)
                self.assertIn(f"HTTP {http_status}", output)

    def test_dynamic_offline_source(self):
        write(self.base / "sources.md",
              "## S-001\n- 元の場所: https://example.test/\n- 更新確認: 動的\n")
        with patch.object(llm_wiki.request, "urlopen") as opener:
            code, output = self.run_check()
        opener.assert_not_called()
        self.assertEqual(code, 0)
        for item in ("変更あり: 0件", "消えた: 0件", "調べられない: 1件",
                     "動的ページ", "--online 未指定"):
            self.assertIn(item, output)

    def test_dynamic_local_source(self):
        write(self.base / "a.txt", "new")
        digest = hashlib.sha256(b"old").hexdigest()
        write(self.base / "sources.md",
              f"## S-001\n- 元の場所: a.txt\n- ハッシュ: {digest}\n"
              "- サイズ: 100 bytes\n- 更新日時: 2020-01-01T00:00:00\n- 更新確認: 動的\n")
        with patch.object(llm_wiki, "sha256_of") as digest_file:
            code, output = self.run_check()
        digest_file.assert_not_called()
        self.assertEqual(code, 0)
        for item in ("変更あり: 0件", "消えた: 0件", "調べられない: 1件",
                     "動的ページ", "元の場所は存在する"):
            self.assertIn(item, output)
        (self.base / "a.txt").unlink()
        code, output = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("消えた: 1件", output)
        self.assertIn("動的ページ", output)

    def test_secret_and_offline(self):
        write(self.base / ".env", "secret")
        write(self.base / "wiki/secret.md", "S-001")
        write(self.base / "sources.md",
              "## S-001\n- 元の場所: .env\n- ハッシュ: " + "0" * 64 +
              "\n## S-002\n- 元の場所: https://example.test/\n")
        original = llm_wiki.read_text
        def safe_read(path):
            self.assertNotIn(path.name, (".env", "secret.md"))
            return original(path)
        with patch.object(llm_wiki, "read_text", side_effect=safe_read), \
                patch.object(llm_wiki, "sha256_of") as digest, \
                patch.object(llm_wiki.request, "urlopen") as opener:
            code, output = self.run_check()
        digest.assert_not_called()
        opener.assert_not_called()
        self.assertEqual(code, 0)
        self.assertIn("秘密情報ファイルのため開かない", output)
        self.assertIn("--online 未指定", output)

    def test_online(self):
        write(self.base / "sources.md",
              '## S-001\n- 元の場所: https://example.test/1\n- ETag: "old"\n'
              '## S-002\n- 元の場所: https://example.test/2\n'
              '## S-003\n- 元の場所: https://example.test/3\n')
        def response():
            body = io.BytesIO(b"abc")
            body.headers = {"ETag": '"new"', "Last-Modified": "Wed, 21 Oct 2015 07:28:00 GMT"}
            return body
        with patch.object(llm_wiki.request, "urlopen", side_effect=[
            response(), HTTPError("https://example.test/2", 404, "missing", {}, None), response()
        ]) as opener:
            code, output = self.run_check("--online", "--timeout", "5")
        self.assertEqual(code, 1)
        self.assertEqual(opener.call_count, 3)
        self.assertEqual(opener.call_args.kwargs["timeout"], 5)
        for item in ("変更あり: 1件", "消えた: 1件", "基準なし",
                     'ETag="new"', hashlib.sha256(b"abc").hexdigest()):
            self.assertIn(item, output)


class LintTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = make_wiki(Path(self.tmp.name) / "kb")

    def tearDown(self):
        self.tmp.cleanup()

    def test_clean_wiki_has_no_findings(self):
        findings = llm_wiki.lint(self.base)
        for cat, items in findings.items():
            if cat == "未確認":
                continue
            self.assertEqual(items, [], cat)

    def test_broken_link_index_and_ledger_id(self):
        write(
            self.base / "wiki/concepts/概念B.md",
            "# 概念B\n\n[無い](無い.md) と [[未作成]]。\n\n"
            "- [S-999](../../sources.md#s-999) — 節\n",
        )
        findings = llm_wiki.lint(self.base)
        self.assertTrue(any("無い.md" in x for x in findings["リンク切れ"]))
        self.assertTrue(
            any("未作成" in x for x in findings["未作成ページ候補・意図の要確認"])
        )
        self.assertTrue(any("概念B" in x for x in findings["index 未掲載ページ"]))
        self.assertTrue(
            any(
                "S-999" in x
                for x in findings["出典台帳のID不存在・重複・出典リンクの所在不一致"]
            )
        )

    def test_lint_does_not_write(self):
        before = {
            p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in self.base.rglob("*")
            if p.is_file()
        }
        llm_wiki.lint(self.base)
        after = {
            p: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in self.base.rglob("*")
            if p.is_file()
        }
        self.assertEqual(before, after)

    def test_samples_match_report(self):
        for name in ("examples", "examples-markdown"):
            findings = llm_wiki.lint(ROOT / name)
            self.assertEqual(findings["リンク切れ"], [], name)
            self.assertEqual(findings["index 未掲載ページ"], [], name)
            self.assertEqual(
                findings["情報（孤立ページ）"], ["wiki/concepts/認証監査ログ.md"], name
            )
            self.assertEqual(len(findings["警告（reference 先の不存在）"]), 2, name)
            self.assertEqual(findings["警告（ハッシュ不一致）"], [], name)
            self.assertTrue(any("鮮度" in x for x in findings["未確認"]), name)
            self.assertEqual(findings["情報（タグ）"], [], name)

    def test_lint_orphan_info_and_exit_code(self):
        write(
            self.base / "wiki/index.md",
            "# 目次\n\n- [[overview]]\n- [[概念A]]\n- [[概念B]]\n- [[概念C]]\n- [[孤立]]\n",
        )
        write(self.base / "wiki/log.md", "# ログ\n\n[[孤立]]\n")
        write(self.base / "wiki/overview.md", "# 概要\n\n[[概念A]]\n")
        write(self.base / "wiki/concepts/概念A.md", "# 概念A\n\n[[概念B]]\n[概念C](概念C.md)\n")
        write(self.base / "wiki/concepts/概念B.md", "# 概念B\n")
        write(self.base / "wiki/concepts/概念C.md", "# 概念C\n")
        write(self.base / "wiki/concepts/孤立.md", "# 孤立\n\n[[孤立]]\n")

        findings = llm_wiki.lint(self.base)
        self.assertEqual(findings["情報（孤立ページ）"], ["wiki/concepts/孤立.md"])
        for cat, items in findings.items():
            if cat not in ("情報（孤立ページ）", "未確認"):
                self.assertEqual(items, [], cat)

        for args in ([], ["--strict"]):
            with self.subTest(args=args), redirect_stdout(io.StringIO()) as output:
                self.assertEqual(llm_wiki.main(["lint", str(self.base), *args]), 0)
                self.assertIn("| 情報（孤立ページ） | wiki/concepts/孤立.md |", output.getvalue())

        write(self.base / "wiki/concepts/孤立.md", "# 孤立\n\n[リンク切れ](無い.md)\n")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(llm_wiki.main(["lint", str(self.base), "--strict"]), 1)

    def test_nested_list_embed_escape_and_shortcut_ref(self):
        write(
            self.base / "wiki/index.md",
            "# 目次\n\n- [[overview]] - 概要\n    - [[概念A]] - A\n",
        )
        write(
            self.base / "wiki/concepts/概念A.md",
            "# 概念A\n\n![[assets/図.png]] と [[overview|概要]]。\n\n"
            "| リンク |\n| --- |\n| [[overview\\|概要]] |\n\n"
            "[概念A] への参照。\n\n[概念A]: 概念A.md\n\n"
            "[分割先](../../sources.md#分割先) も参照。\n",
        )
        write(self.base / "sources.md", "# 出典台帳\n\n## 分割先\n\n- なし\n")
        findings = llm_wiki.lint(self.base)
        self.assertEqual(findings["index 未掲載ページ"], [])
        self.assertEqual(findings["未作成ページ候補・意図の要確認"], [])
        self.assertEqual(
            findings["出典台帳のID不存在・重複・出典リンクの所在不一致"], []
        )


    def test_lint_tag_info_unknown_and_single_use(self):
        write(
            self.base / "SCHEMA.md",
            "# 作法\n\n- link_style: wikilink\n\n## タグ一覧\n\n- `認証` — 認証まわり\n- 運用\n",
        )
        write(
            self.base / "wiki/concepts/概念A.md",
            "---\ntags:\n  - 認証\n  - 運用\n  - 認証\n---\n\n# 概念A\n\n[[overview]] 参照。\n",
        )
        write(
            self.base / "wiki/overview.md",
            "---\ntags: [認証, 未登録]\n---\n\n# 概要\n\n[[概念A]] を参照。\n",
        )
        findings = llm_wiki.lint(self.base)
        info = findings["情報（タグ）"]
        self.assertTrue(any("「運用」" in x and "1ページだけ" in x for x in info))
        self.assertTrue(any("「未登録」" in x and "タグ一覧に無い" in x for x in info))
        self.assertTrue(any("「未登録」" in x and "1ページだけ" in x for x in info))
        self.assertFalse(any("「認証」" in x for x in info))
        # 情報は警告ではない（他の観点に混ざらない）
        for cat, items in findings.items():
            if cat not in ("情報（タグ）", "未確認"):
                self.assertFalse(any("未登録" in x for x in items), cat)

    def test_lint_tags_without_schema_list_only_single_use(self):
        write(
            self.base / "wiki/concepts/概念A.md",
            "---\ntags: [自由タグ]\n---\n\n# 概念A\n\n[[overview]] 参照。\n",
        )
        findings = llm_wiki.lint(self.base)
        info = findings["情報（タグ）"]
        self.assertEqual(len(info), 1)
        self.assertIn("1ページだけ", info[0])
        self.assertNotIn("タグ一覧に無い", info[0])

    def test_parse_tags_forms(self):
        self.assertEqual(
            llm_wiki.parse_frontmatter_tags("---\ntags:\n  - 認証\n  - '運用'\n---\n# x\n"),
            ["認証", "運用"],
        )
        self.assertEqual(
            llm_wiki.parse_frontmatter_tags('---\ntags: [認証, "運用"]\n---\n# x\n'),
            ["認証", "運用"],
        )
        self.assertEqual(llm_wiki.parse_frontmatter_tags("# x\n"), [])
        # インデントなしのブロック形式とYAMLコメント
        self.assertEqual(
            llm_wiki.parse_frontmatter_tags("---\ntags:\n- 認証 # 横断\n- 運用\n---\n# x\n"),
            ["認証", "運用"],
        )
        self.assertEqual(
            llm_wiki.parse_frontmatter_tags("---\ntags: [認証, 運用] # 横断\n---\n# x\n"),
            ["認証", "運用"],
        )
        self.assertEqual(
            llm_wiki.parse_schema_tags("## タグ一覧\n\n* **認証** — 説明\n\n### 運用系\n\n- 運用\n\n## 次\n\n- 対象外\n"),
            {"認証", "運用"},
        )
        self.assertEqual(
            llm_wiki.parse_schema_tags("## タグ一覧\n\n- （まだ無い）\n"),
            set(),
        )
        self.assertEqual(
            llm_wiki.parse_schema_tags("- タグ一覧: 認証、運用\n"),
            {"認証", "運用"},
        )

    def test_refs_finds_references_without_line_text(self):
        result = llm_wiki.find_refs(self.base, ["概念A", "S-001"])
        paths = {h["path"]: h for h in result["hits"]}
        self.assertIn("wiki/index.md", paths)
        self.assertIn("wiki/overview.md", paths)
        self.assertIn("sources.md", paths)
        self.assertTrue(paths["wiki/concepts/概念A.md"]["filename_match"])
        self.assertTrue(paths["raw/S-001-a.md"]["filename_match"])
        # 行の本文は返さない
        for hit in result["hits"]:
            self.assertEqual(set(hit), {"path", "filename_match", "lines", "content_unsearched"})
        self.assertEqual(result["skipped_secret_files"], 0)

    def test_refs_skips_secret_content_and_finds_encoded(self):
        write(self.base / ".env", "概念A=秘密の値\n")
        write(
            self.base / "wiki/concepts/概念B.md",
            "# 概念B\n\n[概念A](%E6%A6%82%E5%BF%B5A.md) へのリンク。\n",
        )
        result = llm_wiki.find_refs(self.base, ["概念A"])
        paths = {h["path"] for h in result["hits"]}
        self.assertNotIn(".env", paths)
        self.assertEqual(result["skipped_secret_files"], 1)
        self.assertIn("wiki/concepts/概念B.md", paths)
        with self.assertRaises(ValueError):
            llm_wiki.find_refs(self.base, ["  "])


    def test_refs_reports_unsearched_and_lowercase_encoding(self):
        write(self.base / "wiki/concepts/概念B.md", "# 概念B\n\n[概念A](%e6%a6%82%e5%bf%b5a.md)\n")
        write(self.base / "raw/資料.pdf", "概念A\n")
        write(self.base / "raw/図.svg", "<svg>概念A</svg>\n")
        result = llm_wiki.find_refs(self.base, ["概念A"])
        paths = {h["path"] for h in result["hits"]}
        self.assertIn("wiki/concepts/概念B.md", paths)
        self.assertIn("raw/図.svg", paths)
        self.assertNotIn("raw/資料.pdf", paths)
        self.assertEqual(result["unsearched"].get(".pdf"), 1)

    def test_lint_withdrawn_and_tombstone(self):
        write(
            self.base / "sources.md",
            "# 出典台帳\n\n## S-001\n\n- タイトル: 資料\n- 方式: copy\n"
            "- 元の場所: /sample/a.md\n- 保管先: なし\n- ハッシュ: " + "a" * 64 + "\n"
            "- 取り込み状態: 取り下げ（2026-12-19、理由）\n\n"
            "## S-002\n\n- 取り込み状態: 完全削除済み（2026-12-19）\n",
        )
        write(
            self.base / "wiki/concepts/概念A.md",
            "# 概念A\n\n## 出典\n\n- [S-002](../../sources.md#s-002) — 節\n",
        )
        findings = llm_wiki.lint(self.base)
        self.assertEqual(findings["リンク切れ"], [])
        self.assertEqual(findings["警告（ハッシュ不一致）"], [])
        self.assertTrue(any("S-002" in x for x in findings["警告（完全削除済みIDへの参照）"]))


    def test_refs_encodings_and_unsearched_filename_match(self):
        (self.base / "raw/utf16.txt").write_bytes("概念Aの記録\n".encode("utf-16"))
        (self.base / "raw/euc.txt").write_bytes("概念Aの記録\n".encode("euc_jp"))
        write(self.base / "wiki/concepts/概念B.md", "# 概念B\n\n[概念A](%E6%a6%82%E5%bf%b5A.md) と [S-001](../../sources.md#s-001)。\n")
        write(self.base / "raw/概念A資料.pdf", "概念A\n")
        write(self.base / "raw/data.json", '{"name": "\\u6982\\u5ff5A"}\n')
        result = llm_wiki.find_refs(self.base, ["概念A", "S-001"])
        paths = {h["path"]: h for h in result["hits"]}
        self.assertIn("raw/utf16.txt", paths)
        self.assertIn("raw/euc.txt", paths)
        self.assertIn("wiki/concepts/概念B.md", paths)
        self.assertIn("raw/data.json", paths)
        self.assertTrue(paths["raw/概念A資料.pdf"]["filename_match"])
        self.assertTrue(paths["raw/概念A資料.pdf"]["content_unsearched"])
        self.assertEqual(result["unsearched"].get(".pdf"), 1)


    def test_refs_iso2022_utf16_no_bom_surrogate_and_dirname(self):
        (self.base / "raw/iso.txt").write_bytes("概念Aの記録\n".encode("iso2022_jp"))
        (self.base / "raw/utf16le.txt").write_bytes("S-001 record\n".encode("utf-16-le"))
        write(self.base / "raw/name.json", '{"name": "\\ud842\\udfb7田"}\n')
        (self.base / "raw/概念Aフォルダ").mkdir(parents=True)
        result = llm_wiki.find_refs(self.base, ["概念A", "S-001", "𠮷田"])
        paths = {h["path"] for h in result["hits"]}
        self.assertIn("raw/iso.txt", paths)
        self.assertIn("raw/utf16le.txt", paths)
        self.assertIn("raw/name.json", paths)
        self.assertIn("raw/概念Aフォルダ/", paths)


    def test_refs_nul_utf8_and_utf16le_japanese_no_nul(self):
        (self.base / "raw/nul.txt").write_bytes("概念Aの記録".encode() + b"\x00\n")
        (self.base / "raw/utf16jp.txt").write_bytes("概念概念".encode("utf-16-le"))
        write(self.base / "raw/full.json", '{"id": "\\uff33-001"}\n')
        result = llm_wiki.find_refs(self.base, ["概念A", "概念", "S-001"])
        paths = {h["path"] for h in result["hits"]}
        self.assertIn("raw/nul.txt", paths)
        self.assertIn("raw/utf16jp.txt", paths)
        self.assertIn("raw/full.json", paths)


    def test_refs_ansi_utf16le(self):
        (self.base / "raw/ansi.log").write_bytes(
            ("\x1b[31m概念A error\x1b[0m\n" * 3).encode("utf-16-le"))
        result = llm_wiki.find_refs(self.base, ["概念A"])
        self.assertIn("raw/ansi.log", {h["path"] for h in result["hits"]})


    def test_refs_broken_bytes(self):
        (self.base / "raw/broken.log").write_bytes(
            b"start \xff\xfe binary junk\n" + "概念A record\n".encode())
        (self.base / "raw/truncated.txt").write_bytes(
            "概念Aの記録".encode()[:-1])
        result = llm_wiki.find_refs(self.base, ["概念A"])
        paths = {h["path"] for h in result["hits"]}
        self.assertIn("raw/broken.log", paths)
        self.assertIn("raw/truncated.txt", paths)

    def test_missing_root_raises(self):
        with self.assertRaises(ValueError):
            llm_wiki.lint(self.base / "nope")

    def test_manifest_reference_does_not_enumerate_excluded(self):
        repo = Path(self.tmp.name) / "repo"
        write(repo / "src/a.py", "x = 1\n")
        write(repo / ".env", "SECRET=1\n")
        write(repo / "node_modules/pkg/index.js", "x\n")
        write(
            self.base / "raw/manifests/S-002-repo-manifest.md",
            "# マニフェスト\n\n| ファイル | サイズ | ハッシュ | 更新日時 | 状態 |\n"
            "| --- | --- | --- | --- | --- |\n| src/a.py | 不明 | 不明 | 不明 | 済 |\n",
        )
        write(
            self.base / "sources.md",
            "# 出典台帳\n\n## S-002\n\n- タイトル: repo\n- 方式: reference\n"
            f"- 元の場所: {repo}/\n- 保管先: なし\n- 対象コミット: abc1234\n"
            "- マニフェスト: [raw/manifests/S-002-repo-manifest.md](raw/manifests/S-002-repo-manifest.md)\n"
            "- 取り込み状態: 取り込み済み\n",
        )
        findings = llm_wiki.lint(self.base)
        joined = str(findings)
        self.assertNotIn(".env", joined)
        self.assertNotIn("node_modules", joined)
        self.assertTrue(any("鮮度" in x for x in findings["未確認"]))

    def test_svn_revision_freshness_is_unconfirmed(self):
        repo = Path(self.tmp.name) / "svn"
        repo.mkdir()
        for revision in ("1234", "trunk/a: 1234、trunk/b: 1235", "不明", ""):
            with self.subTest(revision=revision):
                write(
                    self.base / "sources-svn.md",
                    "# 出典台帳\n\n## S-002\n\n- 方式: reference\n"
                    f"- 元の場所: {repo}\n- リビジョン: {revision}\n",
                )
                findings = llm_wiki.lint(self.base)
                self.assertIn("S-002 SVNのリビジョンとの鮮度を確認できない", findings["未確認"])
                self.assertEqual(findings["警告（コード由来ページの鮮度・消えたファイルに由来する記述）"], [])

    def test_footnote_and_indented_code(self):
        write(
            self.base / "wiki/concepts/概念A.md",
            "# 概念A\n\n本文[^1]。[[overview]] 参照。\n\n[^1]: 出典の説明文である\n\n"
            "    [[存在しない例]] と [例](missing.md)\n\n"
            "- [x] 済んだ項目\n\n[x]: 概念A.md\n",
        )
        findings = llm_wiki.lint(self.base)
        self.assertEqual(findings["リンク切れ"], [])
        self.assertEqual(findings["未作成ページ候補・意図の要確認"], [])

class ScanManifestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        write(self.repo / "src/a.py", "x = 1\n")
        write(self.repo / "README.md", "# repo\n")
        write(self.repo / ".env", "SECRET=should-not-appear\n")
        write(self.repo / "node_modules/pkg/index.js", "x\n")
        write(self.repo / "package-lock.json", "{}\n")
        write(self.repo / "dist/bundle.js", "x\n")
        (self.repo / "image.png").parent.mkdir(parents=True, exist_ok=True)
        (self.repo / "image.png").write_bytes(b"\x89PNG")

    def tearDown(self):
        self.tmp.cleanup()

    def test_scan_excludes_secret_and_generated(self):
        included, excluded = llm_wiki.scan_folder(self.repo)
        names = [str(p) for p in included]
        self.assertEqual(names, ["README.md", "image.png", "src/a.py"])
        self.assertEqual(excluded["秘密情報を含むファイル"], 1)
        self.assertEqual(excluded["依存ライブラリ"], 1)
        self.assertEqual(excluded["ロックファイル"], 1)
        self.assertNotIn(".env", str(names))

    def test_manifest_generate_and_check_diff(self):
        included, excluded = llm_wiki.scan_folder(self.repo)
        text = llm_wiki.render_manifest(self.repo, included, excluded, "S-001", "repo")
        self.assertNotIn(".env", text)
        self.assertNotIn("should-not-appear", text)
        manifest = Path(self.tmp.name) / "manifest.md"
        manifest.write_text(text, encoding="utf-8")
        result = llm_wiki.check_manifest(self.repo, manifest)
        self.assertEqual(result, {"追加": [], "削除": [], "変更": [], "改名候補": [], "秘密行（要約）": []})
        write(self.repo / "src/a.py", "x = 2\n")
        write(self.repo / "src/b.py", "y = 1\n")
        (self.repo / "README.md").rename(self.repo / "README2.md")
        result = llm_wiki.check_manifest(self.repo, manifest)
        self.assertEqual(result["変更"], ["src/a.py"])
        self.assertIn("src/b.py", result["追加"])
        self.assertIn("README.md", result["削除"])
        self.assertTrue(any("README" in x for x in result["改名候補"]))

    def test_scan_sample_folder(self):
        included, excluded = llm_wiki.scan_folder(ROOT / "examples/raw/S-006-auth-docs")
        self.assertEqual([str(p) for p in included], ["docs/auth.md", "docs/session.md"])
        self.assertEqual(dict(excluded), {})

    def test_secret_names_and_folder_exclude(self):
        for name in (".envrc", ".netrc", ".git-credentials", "cert.pfx", "my-secret.txt", "token.txt"):
            write(self.repo / name, "x\n")
        write(self.repo / ".docker/config.json", "{}\n")
        write(self.repo / "docs/drafts/note.md", "draft\n")
        write(self.repo / "docs/keep.md", "keep\n")
        included, excluded = llm_wiki.scan_folder(self.repo, True, ["docs/drafts/"])
        names = [str(p) for p in included]
        for name in (".envrc", ".netrc", ".git-credentials", "cert.pfx", "my-secret.txt", "token.txt", ".docker/config.json", "docs/drafts/note.md"):
            self.assertNotIn(name, names)
        self.assertIn("docs/keep.md", names)
        self.assertGreaterEqual(excluded["秘密情報を含むファイル"], 7)

    def test_manifest_header_records_scope(self):
        included, excluded = llm_wiki.scan_folder(self.repo, False, ["src"])
        text = llm_wiki.render_manifest(
            self.repo, included, excluded, "S-001", "", "未処理",
            recursive=False, extra_excludes=["src"],
            branch="main", commit="abc1234", read_target="コミット済み",
        )
        self.assertIn("フォルダ直下のみ", text)
        self.assertIn("追加の除外指定: src", text)
        self.assertIn("ブランチ: main", text)
        self.assertIn(str(self.repo.resolve()), text)

    def test_normal_token_code_included_and_known_secrets_excluded(self):
        write(self.repo / "src/token-store.ts", "export {}\n")
        write(self.repo / "docs/token-design.md", "# design\n")
        for name in (".pgpass", "kubeconfig", "service-account.json", "wp-config.php", "auth.json"):
            write(self.repo / name, "x\n")
        write(self.repo / "sub/.docker/config.json", "{}\n")
        write(self.repo / "ファイル一覧.md", "x\n")
        write(self.repo / "a---b.md", "x\n")
        included, _ = llm_wiki.scan_folder(self.repo)
        names = [str(p) for p in included]
        self.assertIn("src/token-store.ts", names)
        self.assertIn("docs/token-design.md", names)
        for name in (".pgpass", "kubeconfig", "service-account.json", "wp-config.php", "auth.json", "sub/.docker/config.json"):
            self.assertNotIn(name, names)
        text = llm_wiki.render_manifest(self.repo, included, llm_wiki.Counter(), "S-001")
        manifest = Path(self.tmp.name) / "m.md"
        manifest.write_text(text, encoding="utf-8")
        result = llm_wiki.check_manifest(self.repo, manifest)
        self.assertEqual(result["追加"], [])
        self.assertEqual(result["削除"], [])

    def test_init_next_id_and_ledger_search(self):
        root = Path(self.tmp.name) / "wiki1"
        result = llm_wiki.init_wiki(root, "markdown", "認証")
        self.assertIn("SCHEMA.md", result["created"])
        self.assertIn("link_style: markdown", (root / "SCHEMA.md").read_text(encoding="utf-8"))
        for style in ("markdown", "wikilink"):
            with self.subTest(link_style=style):
                target = root if style == "markdown" else Path(self.tmp.name) / "wikilink"
                if style == "wikilink":
                    llm_wiki.init_wiki(target)
                index = (target / "wiki/index.md").read_text(encoding="utf-8")
                overview = "[overview](overview.md)" if style == "markdown" else "[[overview]]"
                self.assertIn(f"- {overview} - wiki 全体の統合見解", index)
                for section in ("概念", "実体", "統合見解"):
                    self.assertIn(f"## {section}\n\n<!-- 例: - ページ名へのリンク - 一行要約 -->\n（まだ無い）\n", index)
                findings = llm_wiki.lint(target)
                self.assertEqual(findings["リンク切れ"], [])
                self.assertEqual(findings["未作成ページ候補・意図の要確認"], [])
        schema_text = (root / "SCHEMA.md").read_text(encoding="utf-8")
        self.assertIn("## タグ一覧", schema_text)
        self.assertIn("SVGの概念図", schema_text)
        self.assertIn("具体例の絵より関係そのもの", schema_text)
        self.assertIn("動きは概念の核", schema_text)
        self.assertIn("図はスライド化せず", schema_text)
        self.assertIn("具体が本質の場合は画面モックでよく", schema_text)
        self.assertIn("無理にアニメーション化しない", schema_text)
        self.assertIn("SMILアニメーション", schema_text)
        for rel in ("raw/assets", "raw/extracts", "raw/manifests", "wiki/concepts", "wiki/entities", "wiki/syntheses"):
            self.assertTrue((root / rel).is_dir())
        # 既存ファイルは上書きしない
        (root / "SCHEMA.md").write_text("既存\n", encoding="utf-8")
        again = llm_wiki.init_wiki(root)
        self.assertEqual(again["created"], [])
        self.assertEqual((root / "SCHEMA.md").read_text(encoding="utf-8"), "既存\n")
        # 空台帳は S-001、分割台帳をまたいで最大+1
        self.assertEqual(llm_wiki.next_id(root), "S-001")
        (root / "sources.md").write_text("# 出典台帳\n\n## S-002\n\n- タイトル: 認証ガイド\n- 元の場所: /docs/auth.md\n", encoding="utf-8")
        (root / "sources-archive.md").write_text("# 出典台帳（旧版）\n\n## S-007\n\n- タイトル: 旧資料\n- 元の場所: /old/x.md\n", encoding="utf-8")
        self.assertEqual(llm_wiki.next_id(root), "S-008")
        self.assertEqual([h["id"] for h in llm_wiki.search_ledger(root, "S-007")], ["S-007"])
        self.assertEqual([h["id"] for h in llm_wiki.search_ledger(root, "認証")], ["S-002"])
        self.assertEqual([h["id"] for h in llm_wiki.search_ledger(root, "auth.md")], ["S-002"])
        self.assertEqual(llm_wiki.search_ledger(root, "存在しない"), [])

    def test_ledger_search_remote_urls(self):
        root = Path(self.tmp.name) / "wiki-urls"
        write(
            root / "sources.md",
            "## S-001\n\n- タイトル: Git\n- 元の場所: /local/a\n"
            "- 元のURL: https://git.example.test/Sales.git\n",
        )
        write(
            root / "sources-archive.md",
            "## S-002\n\n- タイトル: SVN\n- 元の場所: /local/b\n"
            "- リポジトリURL: https://svn.example.test/Inventory\n",
        )
        for query, sid in (("https://git.example.test/Sales.git", "S-001"),
                           ("sales.GIT", "S-001"), ("https://svn.example.test/Inventory", "S-002"),
                           ("inventory", "S-002")):
            with self.subTest(query=query):
                self.assertEqual([h["id"] for h in llm_wiki.search_ledger(root, query)], [sid])
        output = io.StringIO()
        with redirect_stdout(output):
            code = llm_wiki.main(["ledger-search", str(root), "inventory"])
        self.assertEqual(code, 0)
        self.assertIn("## S-002", output.getvalue())
        self.assertNotIn("## S-001", output.getvalue())

    def test_init_conflicts_create_nothing(self):
        root = Path(self.tmp.name) / "wiki2"
        (root / "SCHEMA.md").mkdir(parents=True)
        with self.assertRaises(ValueError):
            llm_wiki.init_wiki(root)
        self.assertFalse((root / "raw").exists())
        root2 = Path(self.tmp.name) / "wiki3"
        root2.mkdir()
        (root2 / "wiki").write_text("x\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            llm_wiki.init_wiki(root2)
        self.assertFalse((root2 / "raw").exists())
        with self.assertRaises(ValueError):
            llm_wiki.search_ledger(root2, "  ")


class ExtractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "wiki"
        self.root.mkdir()

    def make_zip(self, name, parts):
        path = self.base / name
        with ZipFile(path, "w") as archive:
            for member, xml in parts.items():
                archive.writestr(member, xml)
        return path

    def make_docx(self, body, name="資料.docx"):
        return self.make_zip(name, {
            "word/document.xml": f'<w:document xmlns:w="urn:word"><w:body>{body}</w:body></w:document>',
        })

    def run_extract(self, source, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = llm_wiki.main(["extract", str(self.root), str(source), "--id", "S-123", *args])
        return code, stderr.getvalue()

    def output(self, source):
        return self.root / "raw/extracts" / f"S-123-{source.stem}.md"

    def test_docx(self):
        source = self.make_docx(
            "<w:p><w:r><w:t>First </w:t></w:r><w:r><w:t>paragraph</w:t></w:r></w:p>"
            "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Cell A</w:t></w:r></w:p></w:tc>"
            "<w:tc><w:p><w:r><w:t>Cell B</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
            "<w:p><w:r><w:t>Last paragraph</w:t></w:r></w:p>"
        )
        before = source.read_bytes(), source.stat().st_mtime_ns
        self.assertEqual(self.run_extract(source), (0, ""))
        text = self.output(source).read_text(encoding="utf-8")
        self.assertIn(f"- 台帳ID: S-123\n- 元の場所: {source}\n- 抽出日: {date.today()}", text)
        self.assertIn("First paragraph\n\nCell A | Cell B\n\nLast paragraph", text)
        self.assertEqual(before, (source.read_bytes(), source.stat().st_mtime_ns))

    def test_xlsx(self):
        source = self.make_zip("book.xlsx", {
            "xl/workbook.xml": '<workbook xmlns="urn:sheet" xmlns:r="urn:rel"><sheets>'
                '<sheet name="First" r:id="r2"/><sheet name="Second" r:id="r1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships xmlns="urn:package">'
                '<Relationship Id="r1" Target="/xl/worksheets/sheet1.xml"/>'
                '<Relationship Id="r2" Target="worksheets/sheet2.xml"/></Relationships>',
            "xl/sharedStrings.xml": '<sst xmlns="urn:sheet"><si><r><t>Shared </t></r>'
                '<r><t>text</t></r></si></sst>',
            "xl/worksheets/sheet2.xml": '<worksheet xmlns="urn:sheet"><sheetData><row>'
                '<c t="s"><v>0</v></c><c t="inlineStr"><is><t>Inline text</t></is></c>'
                '<c><v>42</v></c></row></sheetData></worksheet>',
            "xl/worksheets/sheet1.xml": '<worksheet xmlns="urn:sheet"><sheetData><row>'
                '<c t="inlineStr"><is><t>Second sheet data</t></is></c></row></sheetData></worksheet>',
        })
        self.assertEqual(self.run_extract(source), (0, ""))
        text = self.output(source).read_text(encoding="utf-8")
        self.assertIn("## First\n\nShared text | Inline text | 42\n\n## Second\n\nSecond sheet data", text)

    def test_docx_breaks_and_tabs(self):
        source = self.make_docx(
            '<w:p><w:pPr><w:tabs><w:tab w:pos="720"/></w:tabs></w:pPr>'
            '<w:r><w:t>First line</w:t><w:br/><w:t>Second line</w:t></w:r>'
            '<w:r><w:tab/><w:t>Tabbed text</w:t></w:r></w:p>'
            '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Cell</w:t><w:br/>'
            '<w:t>line</w:t><w:tab/><w:t>tab</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        )
        self.assertEqual(self.run_extract(source), (0, ""))
        text = self.output(source).read_text(encoding="utf-8")
        self.assertIn("First line\nSecond line\tTabbed text\n\nCell\nline\ttab", text)

    def test_xlsx_sparse_columns(self):
        source = self.make_zip("sparse.xlsx", {
            "xl/workbook.xml": '<workbook xmlns="urn:sheet" xmlns:r="urn:rel"><sheets>'
                '<sheet name="Sparse" r:id="r1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships xmlns="urn:package">'
                '<Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>',
            "xl/worksheets/sheet1.xml": '<worksheet xmlns="urn:sheet"><sheetData>'
                '<row><c r="B1" t="inlineStr"><is><t>Column B</t></is></c>'
                '<c r="D1"><v>42</v></c><c r="E1"/><c><v>43</v></c></row>'
                '<row><c r="Z2"><v>26</v></c><c r="AB2"><v>28</v></c></row>'
                '</sheetData></worksheet>',
        })
        self.assertEqual(self.run_extract(source), (0, ""))
        text = self.output(source).read_text(encoding="utf-8")
        self.assertIn("| Column B |  | 42 |  | 43\n" + " | " * 25 + "26 |  | 28", text)

    def test_pptx(self):
        def slide(content):
            return f'<p:sld xmlns:p="urn:ppt" xmlns:a="urn:drawing"><a:p><a:r><a:t>{content}</a:t></a:r></a:p></p:sld>'
        source = self.make_zip("slides.pptx", {
            "ppt/slides/slide10.xml": slide("Tenth slide"),
            "ppt/slides/slide2.xml": slide("Second slide"),
        })
        self.assertEqual(self.run_extract(source), (0, ""))
        text = self.output(source).read_text(encoding="utf-8")
        self.assertIn("## スライド 2\n\nSecond slide\n\n## スライド 10\n\nTenth slide", text)

    def test_pptx_presentation_order(self):
        def slide(content):
            return f'<p:sld xmlns:p="urn:ppt" xmlns:a="urn:drawing"><a:p><a:r><a:t>{content}</a:t></a:r></a:p></p:sld>'
        parts = {
            "ppt/presentation.xml": '<p:presentation xmlns:p="urn:ppt" xmlns:r="urn:rel">'
                '<p:sldIdLst><p:sldId id="256" r:id="r10"/><p:sldId id="257" r:id="r2"/>'
                '</p:sldIdLst></p:presentation>',
            "ppt/_rels/presentation.xml.rels": '<Relationships xmlns="urn:package">'
                '<Relationship Id="r2" Target="/ppt/slides/slide2.xml"/>'
                '<Relationship Id="r10" Target="slides/slide10.xml"/></Relationships>',
            "ppt/slides/slide2.xml": slide("Second slide"),
            "ppt/slides/slide10.xml": slide("Tenth slide"),
        }
        source = self.make_zip("ordered.pptx", parts)
        self.assertEqual(self.run_extract(source), (0, ""))
        text = self.output(source).read_text(encoding="utf-8")
        self.assertIn("## スライド 1\n\nTenth slide\n\n## スライド 2\n\nSecond slide", text)

        # 一部の relationship が解決できない場合も全スライドを番号順に抽出する。
        parts["ppt/_rels/presentation.xml.rels"] = parts["ppt/_rels/presentation.xml.rels"].replace(
            'Id="r2"', 'Id="missing"')
        source = self.make_zip("unresolved.pptx", parts)
        self.assertEqual(self.run_extract(source), (0, ""))
        text = self.output(source).read_text(encoding="utf-8")
        self.assertIn("## スライド 2\n\nSecond slide\n\n## スライド 10\n\nTenth slide", text)

    @unittest.skipUnless(shutil.which("pdftotext"), "pdftotext が必要")
    def test_pdf(self):
        source = self.base / "pages.pdf"
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ]
        for message in (b"First page text", b"Second page text"):
            stream = b"BT /F1 12 Tf 72 720 Td (" + message + b") Tj ET"
            objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
        pdf = b"%PDF-1.4\n"
        offsets = []
        for number, obj in enumerate(objects, 1):
            offsets.append(len(pdf))
            pdf += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
        xref = len(pdf)
        pdf += f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode()
        for offset in offsets:
            pdf += f"{offset:010d} 00000 n \n".encode()
        pdf += f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        source.write_bytes(pdf)
        self.assertEqual(self.run_extract(source), (0, ""))
        self.assertIn("## ページ 1\n\nFirst page text\n\n## ページ 2\n\nSecond page text",
                      self.output(source).read_text(encoding="utf-8"))

    def test_pdf_without_pdftotext(self):
        source = self.base / "file.pdf"
        source.touch()
        with patch.object(llm_wiki.shutil, "which", return_value=None):
            code, stderr = self.run_extract(source)
        self.assertEqual(code, 2)
        self.assertIn("pdftotext", stderr)
        self.assertFalse(self.output(source).exists())

    def test_empty_warning(self):
        source = self.make_zip("empty.pptx", {
            "ppt/slides/slide1.xml": '<p:sld xmlns:p="urn:ppt" xmlns:a="urn:drawing"><a:p><a:r><a:t>    短い </a:t></a:r></a:p></p:sld>',
        })
        code, stderr = self.run_extract(source)
        self.assertEqual(code, 1)
        self.assertIn("警告", stderr)
        self.assertIn("スキャンPDF", stderr)
        self.assertTrue(self.output(source).exists())

    def test_overwrite(self):
        source = self.make_docx("<w:p><w:r><w:t>Document text</w:t></w:r></w:p>")
        output = self.output(source)
        write(output, "existing")
        code, stderr = self.run_extract(source)
        self.assertEqual(code, 2)
        self.assertIn("--force", stderr)
        self.assertEqual(output.read_text(), "existing")
        self.assertEqual(self.run_extract(source, "--force"), (0, ""))
        self.assertIn("Document text", output.read_text())

    def test_unsupported(self):
        source = self.base / "file.txt"
        source.touch()
        code, stderr = self.run_extract(source)
        self.assertEqual(code, 2)
        for suffix in (".docx", ".xlsx", ".pptx", ".pdf"):
            self.assertIn(suffix, stderr)
        self.assertFalse(self.output(source).exists())

    def test_secret_file(self):
        source = self.make_docx("<w:p/>", ".env.docx")
        code, stderr = self.run_extract(source)
        self.assertEqual(code, 2)
        self.assertIn("秘密情報", stderr)
        self.assertFalse(self.output(source).exists())


if __name__ == "__main__":
    unittest.main()
