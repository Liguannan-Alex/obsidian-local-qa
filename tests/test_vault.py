"""Portable vault checks. All files are created in temporary directories."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "src"))

from vault import INBOX, MAX_BYTES, Catalog, Vault, allowed


class PortableVaultChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="vault-tests-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / "摄影 Photo & Light"
        self.root.mkdir()
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), NOTES_EXCLUDE=""))
        self.vault = Vault(self.root)
        self.index = Catalog(self.vault)

    def put(self, name, contents="摄影练习样本。"):
        f = self.root / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(contents, encoding="utf-8")
        return f

    def test_empty_vault_stays_empty(self):
        self.assertEqual(self.index.refresh()["count"], 0)
        self.assertEqual(self.vault.recent(), {})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_plain_vault_root_subdirectories_and_url(self):
        top = "鸟类观察 & 小记 #1.MD"
        child = "任意分区/第二级/日落 100%.md"
        self.put(top, "\ufeff# 观察\n一只戴胜")
        self.put(child, "日落摄影的曝光三角。")
        self.put("数据.json", "ignored")
        self.put("附件/图片.png", "ignored")
        self.assertEqual(self.index.refresh()["count"], 2)
        self.assertEqual(set(self.index.docs), {top, child})
        self.assertEqual(self.index.search("曝光三角")[0][1], child)
        self.assertEqual(self.index.search("戴胜")[0][1], top)
        self.assertEqual(self.vault.read(top)[0], "# 观察\n一只戴胜")
        for name in (top, child):
            link = urlsplit(self.vault.url(name))
            self.assertEqual((link.scheme, link.netloc), ("obsidian", "open"))
            self.assertEqual(parse_qs(link.query), {"path": [str(self.root / name)]})

    def test_unsafe_roots(self):
        link = self.home / "alias"
        link.symlink_to(self.root, target_is_directory=True)
        hidden = self.root / "_secure"
        hidden.mkdir()
        fake = self.put("file.md")
        for root in ("", " ", "/", self.home, link, hidden, fake):
            with self.subTest(root=root), self.assertRaises(ValueError):
                Vault(root)

    def test_directory_replaced_after_selection(self):
        self.put("sample.md")
        self.root.rename(self.home / "saved")
        self.put("sample.md", "wrong root")
        with self.assertRaises(ValueError):
            self.vault.read("sample.md")
        with self.assertRaises(ValueError):
            self.index.refresh()
        with self.assertRaises(ValueError):
            self.vault.write_draft("forbidden")

    def test_exclusions_apply_to_refresh_read_and_write(self):
        self.put("公开.md")
        self.put("资料/客户 名单/示例.md")
        self.put("TEAM/示例.md")
        self.put("深处/Team/示例.md")
        self.put("Teams/保留.md")
        self.put("00_Inbox/临时.md")
        self.assertEqual(self.index.refresh()["count"], 5)
        self.assertEqual(len(self.vault.recent()), 1)
        os.environ["NOTES_EXCLUDE"] = " 客户 名单 :team:synthesis:00_inbox"
        self.assertEqual(self.index.refresh()["removed"], 3)
        self.assertEqual(set(self.index.docs), {"公开.md", "Teams/保留.md"})
        self.assertFalse(self.vault.recent())
        with self.assertRaises(ValueError):
            self.vault.read("深处/Team/示例.md")
        with self.assertRaises(ValueError):
            self.vault.write_draft("不可写")
        self.assertFalse((self.root / "synthesis").exists())

    def test_invalid_exclusion_fails_closed(self):
        os.environ["NOTES_EXCLUDE"] = "One/Two"
        with self.assertRaises(ValueError):
            self.index.refresh()

    def test_default_exclusions(self):
        for directory in (
            "_secure",
            "_SeCuRe",
            "＿ＳＥＣＵＲＥ",
            "_private",
            "PRIVATE",
            "隐私",
            "私密",
            "_meta",
            "node_modules",
            "缓存",
            "__pycache__",
            ".trash",
            ".obsidian",
        ):
            self.put(f"普通子目录/{directory}/unreadable.md")
        for control in (".draft.md", "AGENTS.md", "claude.md", "GEMINI.md"):
            self.put(control)
        self.assertEqual(self.index.refresh()["count"], 0)

    def test_no_path_traversal(self):
        for path in (
            "/note.md",
            "../note.md",
            "a//b.md",
            "a/../b.md",
            "a/．/b.md",
            "x/．．/y.md",
            "a/.hidden/note.md",
            "c:\\bad.md",
            "a/＿ＳＥＣＵＲＥ/x.md",
            "a／b.md",
            "line\nbreak.md",
            "nul\x00byte.md",
            ".md",
            "photo.jpg",
            "AGENTS.md",
            "x/CLAUDE.md",
            "00_inbox/typo.md",
            "x/00_Inbox/file.md",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                allowed(path)

    def test_non_documents_skipped(self):
        self.put("invalid.md").write_bytes(b"\xff")
        self.put("binary.md").write_bytes(b"test\x00binary")
        self.put("blank.md", " \n")
        with self.put("oversize.md").open("wb") as f:
            f.truncate(MAX_BYTES + 1)
        os.mkfifo(self.root / "pipe.md")
        state = self.index.refresh()
        self.assertEqual(state["count"], 0)
        self.assertEqual(state["skipped"], 5)
        with self.assertRaises(ValueError):
            self.vault.read("pipe.md")

    def test_inbox_and_draft_never_enter_main_search(self):
        self.put(f"{INBOX}/capture.md")
        self.put("synthesis/手写整理.md")
        created = self.vault.write_draft("自动整理")
        self.assertEqual(list(self.vault.recent()), [f"{INBOX}/capture.md"])
        self.assertIn("synthesis/", created)
        self.assertIn("obsidian://open?", self.vault.url(created))
        self.assertEqual(self.index.refresh()["count"], 1)
        self.assertEqual(set(self.index.docs), {"synthesis/手写整理.md"})
        with self.assertRaises(ValueError):
            self.vault.read(created)


if __name__ == "__main__":
    unittest.main()
