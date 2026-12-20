import hashlib
import io
from contextlib import redirect_stdout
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
                findings["孤立ページ"], ["wiki/concepts/認証監査ログ.md"], name
            )
            self.assertEqual(len(findings["警告（reference 先の不存在）"]), 2, name)
            self.assertEqual(findings["警告（ハッシュ不一致）"], [], name)
            self.assertTrue(any("鮮度" in x for x in findings["未確認"]), name)
            self.assertEqual(findings["情報（タグ）"], [], name)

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
        self.assertIn("[overview](overview.md)", (root / "wiki/index.md").read_text(encoding="utf-8"))
        self.assertIn("## タグ一覧", (root / "SCHEMA.md").read_text(encoding="utf-8"))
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


if __name__ == "__main__":
    unittest.main()
