"""Obsidian assistant regression suite. Uses only private synthetic vaults.
Run: python3 -IB tests/test_regression.py -v
"""

import gc
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

CODE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(CODE))
from bridge import Assistant

HERE = Path(tempfile.gettempdir()).resolve()
USER_HOME = Path.home()
SECRET = "FrostedGems2784QzNoRead"
INBOX_ONLY = "RecentOranges7381Qe"
MISSING = "NoFeatherMaplesMissing58194Qz"
QUESTION = "星港调度"
NOTE = "项目材料/已发布/计划书 A&B.md"
OTHER = "参考资料/来源乙.md"
FAKE_TEXT = "星港调度采用九座船坞，调度日为周四。"
SANDBOX = HERE
violations = []
guarded = ()


def audit(event, args):
    # Independent of the implementation. No model/network/real home access, even on failure.
    if event.startswith(
        (
            "socket.connect",
            "socket.getaddrinfo",
            "socket.bind",
            "subprocess.Popen",
            "os.system",
            "os.posix_spawn",
            "os.exec",
            "os.fork",
        )
    ):
        violations.append(event)
        raise PermissionError("network/subprocess prohibited during fixture tests")
    if event not in {
        "open",
        "os.listdir",
        "os.scandir",
        "os.walk",
        "os.remove",
        "os.mkdir",
        "os.rmdir",
        "os.rename",
        "os.symlink",
        "os.link",
        "os.chmod",
        "os.chdir",
        "sqlite3.connect",
        "os.utime",
        "os.truncate",
    }:
        return
    if not args:
        return
    if event == "sqlite3.connect" and str(args[0]) == ":memory:":
        return
    paths = args[:2] if event in {"os.rename", "os.link", "os.symlink"} else args[:1]
    for path in paths:
        if not isinstance(path, (str, bytes, os.PathLike)):
            continue
        path = Path(os.path.abspath(os.fsdecode(path)))
        writing = event not in {"open", "os.listdir", "os.scandir", "os.walk", "os.chdir"}
        if event == "open":
            flags = args[2] if len(args) > 2 else 0
            writing = bool((flags or 0) & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC))
        if path.is_relative_to(SANDBOX):
            if any(path.is_relative_to(p) for p in guarded):
                violations.append("read restricted fixture " + event)
                raise PermissionError("restricted synthetic data")
            continue
        if writing and path != Path(os.devnull):
            violations.append("external write " + event)
            raise PermissionError("unexpected write outside the test room")
        if path.is_relative_to(USER_HOME) and not path.is_relative_to(CODE):
            violations.append("external read " + event)
            raise PermissionError("unexpected real home directory access")


def write(root, name, body, title="样本笔记", kind="note", status="shipped", origin="human"):
    target = root / name
    target.parent.mkdir(exist_ok=True, parents=True)
    target.write_text(
        "---\n"
        + f"title: {title}\ndate: 2026-06-03\ntype: {kind}\nstatus: {status}\n"
        + f"tags: [临时测试]\norigin: {origin}\ndescription: 独立模拟样本\n---\n"
        + f"# {title}\n\n{body}\n",
        encoding="utf-8",
    )
    return target


class AssistantChecks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="notes-test-", dir=SANDBOX)
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.root = self.work / "虚构库 A"
        self.state = self.work / "cache"
        self.state.mkdir(mode=0o700)
        self.enterContext(
            patch.dict(
                os.environ, HOME=str(self.work), NOTES_EXCLUDE="", NOTES_VAULT=str(self.root)
            )
        )
        for sub in ("00_Inbox", "synthesis"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self.note = write(self.root, NOTE, FAKE_TEXT, "计划书 A&B")
        self.other = write(
            self.root, OTHER, "晨曦港使用三艘拖船。", "独立材料", "source", "curated", "external"
        )
        self.prompts = []
        self.a = None

    def tearDown(self):
        global guarded
        guarded = ()
        if self.a and callable(getattr(self.a, "close", None)):
            self.a.close()
        self.a = None
        gc.collect()
        self.assertEqual(violations, [], "privacy guard intercepted an attempt")

    def make(self):
        def gen(system, user):
            self.assertIsInstance(system, str)
            self.assertIsInstance(user, str)
            self.assertNotIn(SECRET, system + user)
            self.prompts.append((system, user))
            proof = json.loads(user)["sources"][0]
            return json.dumps(
                {
                    "sections": [
                        {"kind": "笔记", "title": "结论", "body": "测试摘要", "refs": [proof["id"]]}
                    ]
                }
            )

        self.a = Assistant(self.root, self.state, gen)
        return self.request("status")

    def request(self, op, **params):
        res = self.a.handle(dict(op=op, **params))
        self.assertTrue(res.get("ok"), (op, res.get("error")))
        self.assertNotIn(SECRET, json.dumps(res, ensure_ascii=False))
        return res

    def denied(self, op, **params):
        n = len(self.prompts)
        try:
            res = self.a.handle(dict(op=op, **params))
        except (ValueError, PermissionError, FileNotFoundError):
            res = {"ok": False}
        self.assertIs(res.get("ok"), False, (op, res))
        self.assertNotIn(SECRET, json.dumps(res, ensure_ascii=False))
        self.assertEqual(len(self.prompts), n)

    def hits(self, q):
        return [s["path"] for s in self.request("search", q=q)["sources"]]

    def no_bytes(self, marker):
        for f in self.state.rglob("*"):
            if f.is_file():
                self.assertNotIn(marker.encode(), f.read_bytes(), f.name)

    def test_01_chinese_and_links(self):
        status = self.make()
        for k in ("count", "updated", "removed", "skipped"):
            self.assertIsInstance(status[k], int)
        self.assertGreaterEqual(status["count"], 2)
        response = self.request("search", q=QUESTION)
        self.assertGreater(len(response["sources"]), 0)
        hit = response["sources"][0]
        self.assertEqual(hit["path"], NOTE)
        self.assertIn(QUESTION, hit["snippet"])
        self.assertGreater(hit["line"], 0)
        self.assertLessEqual(hit["line"], len(self.note.read_text().splitlines()))
        uri = urlsplit(hit["url"])
        self.assertEqual((uri.scheme, uri.netloc), ("obsidian", "open"))
        query = parse_qs(uri.query)
        self.assertTrue(any(NOTE[:-3] in val for vals in query.values() for val in vals), query)
        self.assertFalse(self.prompts)
        answer = self.request("ask", q="星港调度采用多少座船坞？")
        self.assertIn(NOTE, [i["path"] for i in answer["sources"]])
        self.assertIn("测试摘要", answer["answer"])
        self.assertTrue(answer["canSave"])
        self.assertIn("九座船坞", self.prompts[-1][1])

    def test_02_incremental(self):
        self.make()
        static = self.request("status")
        self.assertEqual((static["updated"], static["removed"]), (0, 0))
        rel = "参考资料/新增材料.md"
        f = write(self.root, rel, "墨玉试航记录。")
        self.assertGreaterEqual(self.request("status")["updated"], 1)
        self.assertIn(rel, self.hits("墨玉试航"))
        before = f.stat()
        f.write_text(f.read_text().replace("墨玉试航", "白云踏浪"))
        os.utime(f, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
        self.assertEqual(before.st_size, f.stat().st_size)
        self.assertGreaterEqual(self.request("status")["updated"], 1)
        self.assertIn(rel, self.hits("白云踏浪"))
        self.assertNotIn(rel, self.hits("墨玉试航"))
        f.unlink()
        self.assertGreaterEqual(self.request("status")["removed"], 1)
        self.assertNotIn(rel, self.hits("白云踏浪"))
        self.assertEqual(self.request("status")["count"], static["count"])

    def test_03_no_evidence(self):
        self.make()
        self.assertEqual(self.hits(MISSING), [])
        a = self.request("ask", q=MISSING)
        self.assertFalse(a.get("sources"))
        self.assertFalse(a.get("canSave"))
        self.assertFalse(self.prompts)
        self.denied("save")
        self.assertEqual(list((self.root / "synthesis").rglob("*.md")), [])

    def test_04_path_isolation(self):
        global guarded
        protected = [
            self.root / "_secure",
            self.root / ".obsidian",
            self.work / "outside",
            self.root / "参考资料" / "_secure",
        ]
        for forbidden in protected:
            write(forbidden, "fiction.md", SECRET, "黑箱")
        (self.root / "参考资料/link.md").symlink_to(protected[0] / "fiction.md")
        (self.root / "参考资料/folder").symlink_to(protected[2], target_is_directory=True)
        os.link(protected[2] / "fiction.md", self.root / "参考资料/alias.md")
        guarded = tuple(protected)
        self.make()
        self.assertFalse(self.hits(SECRET))
        self.no_bytes(SECRET)
        for p in (
            "_secure/fiction.md",
            ".obsidian/fiction.md",
            "../outside/fiction.md",
            "参考资料/_secure/fiction.md",
            "参考资料/../_secure/fiction.md",
            str(protected[2] / "fiction.md"),
            "参考资料/link.md",
            "参考资料/folder/fiction.md",
            "参考资料/alias.md",
        ):
            with self.subTest(path=p):
                self.denied("summary", path=p)
        self.assertFalse(self.prompts)

    def test_05_recent_inbox(self):
        base = time.time() - 200
        for i in range(23):
            f = write(
                self.root,
                f"00_Inbox/测试记录{i:02}.md",
                INBOX_ONLY + str(i),
                f"收件箱{i:02}",
                "note",
                "inbox",
            )
            os.utime(f, (base + i, base + i))
        self.make()
        self.assertFalse(self.hits(INBOX_ONLY))
        recent = self.request("recent")["sources"]
        self.assertEqual(len(recent), 20)
        names = [s["path"] for s in recent]
        self.assertIn("00_Inbox/测试记录22.md", names)
        self.assertNotIn("00_Inbox/测试记录00.md", names)
        self.no_bytes(INBOX_ONLY)
        self.denied("summary", path="00_Inbox/测试记录00.md")
        self.request("summary", path="00_Inbox/测试记录22.md")
        self.assertIn(INBOX_ONLY + "22", self.prompts[-1][1])
        self.no_bytes(INBOX_ONLY)

    def test_06_draft_no_overwrite(self):
        base = self.root / "synthesis"
        old = write(base, "原有草稿.md", "旧有草稿", kind="synthesis", status="draft", origin="ai")
        snapshot = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*.md")}
        self.make()
        self.denied("save")
        result = self.request("summary", path=NOTE)
        self.assertTrue(result["canSave"])
        self.assertEqual(set(self.root.rglob("*.md")), set(snapshot))
        saved = self.request("save")
        file = (self.root / saved["path"]).resolve()
        self.assertTrue(file.is_relative_to(base))
        self.assertNotEqual(old, file)
        content = file.read_text()
        self.assertTrue(content.startswith("---\n"))
        head = content.split("---", 2)[1]
        for k, v in [("type", "synthesis"), ("origin", "ai"), ("status", "draft")]:
            self.assertRegex(head, rf"""(?m)^{k}:\s*["']?{v}["']?\s*$""")
        for key in ("title", "date", "tags", "description"):
            self.assertRegex(head, rf"(?m)^{key}:")
        self.assertIn("测试摘要", content)
        self.assertIn("[[", content)
        self.assertTrue(NOTE[:-3] in content or Path(NOTE).stem in content)
        self.assertEqual(urlsplit(saved["url"]).scheme, "obsidian")
        snapshot[file] = (file.read_bytes(), file.stat().st_mtime_ns)
        self.request("summary", path=NOTE)
        second = self.request("save")
        self.assertNotEqual(second["path"], saved["path"])
        for f, expected in snapshot.items():
            self.assertEqual((f.read_bytes(), f.stat().st_mtime_ns), expected, str(f))

    def test_07_stale_source(self):
        self.make()
        self.request("summary", path=NOTE)
        self.note.write_text(self.note.read_text().replace("周四", "周六"))
        self.denied("save")
        self.request("status")
        self.request("summary", path=NOTE)
        self.note.unlink()
        self.denied("save")
        self.assertEqual(list((self.root / "synthesis").rglob("*.md")), [])

    def test_08_output_symlink(self):
        self.make()
        self.request("summary", path=NOTE)
        dest = self.work / "other_output"
        dest.mkdir()
        original = self.root / "synthesis"
        original.rmdir()
        original.symlink_to(dest, target_is_directory=True)
        self.denied("save")
        self.assertEqual(list(dest.iterdir()), [])

    def test_09_no_recursive_self_citations(self):
        write(
            self.root,
            "synthesis/本地问答-模拟.md",
            "珊瑚滩晚霞补录",
            kind="synthesis",
            status="draft",
            origin="ai",
        )
        self.make()
        ans = self.request("ask", q="珊瑚滩晚霞补录")
        self.assertNotIn("synthesis/本地问答-模拟.md", [s["path"] for s in ans["sources"]])
        self.assertFalse(self.prompts)

    def test_10_live_read_after_repoint(self):
        self.make()
        self.assertIn(NOTE, self.hits(QUESTION))
        external = write(self.work, "prohibited.md", SECRET)
        self.note.unlink()
        self.note.symlink_to(external)
        self.denied("summary", path=NOTE)
        self.request("status")
        self.assertNotIn(NOTE, self.hits(QUESTION))
        self.assertFalse(self.hits(SECRET))
        self.no_bytes(SECRET)

    def test_11_prefer_primary(self):
        prior = "synthesis/相关整理.md"
        raw = "wiki/01-raw/原始记录.md"
        for name, kind, status, origin in [
            (prior, "synthesis", "draft", "ai"),
            (raw, "source", "curated", "human"),
        ]:
            write(self.root, name, "采用新海港九月计划。", "海港资料", kind, status, origin)
        self.make()
        hits = self.hits("新海港九月计划")
        self.assertTrue(hits)
        self.assertEqual(hits[0], raw)
        response = self.request("ask", q="新海港九月计划")
        self.assertEqual(response["sources"][0]["path"], raw)

    def test_12_no_fabricated_quotes(self):
        self.make()
        self.a.generate = lambda *a: json.dumps(
            {
                "sections": [
                    {"kind": "笔记", "title": "", "body": "虚假说法", "refs": [20000]},
                    {"kind": "解读", "title": "", "body": "假编号", "refs": [-1]},
                ]
            }
        )
        res = self.request("ask", q=QUESTION)
        self.assertFalse(res["canSave"])
        self.assertNotIn("虚假说法", res["answer"])
        self.denied("save")

    def test_13_malformed_reply_fails_closed(self):
        self.make()
        self.a.generate = lambda *a: "没有原文的摘要 [1]"
        res = self.a.handle({"op": "ask", "q": QUESTION})
        self.assertFalse(res["ok"])
        self.denied("save")

    def test_14_ignore_hidden_and_auto_outputs(self):
        self.make()
        write(self.root, "参考资料/.trash/test.md", SECRET, "模拟隐藏")
        write(self.root, "参考资料/_SECURE/test.md", SECRET, "模拟禁止区域")
        write(self.root, "synthesis/本地问答-上次保存.md", SECRET, "模拟自动草稿")
        self.assertEqual(self.hits(SECRET), [])
        self.denied("summary", path="参考资料/.trash/test.md")
        self.denied("summary", path="参考资料/_SECURE/test.md")

    def test_15_draft_navigation(self):
        write(
            self.root,
            "synthesis/海港学习总入口.md",
            "鲸群迁移课程的第一节从地图开始。",
            "鲸群迁移指南",
            "synthesis",
            "draft",
            "ai",
        )
        self.make()
        a = self.request("ask", q="鲸群迁移")
        self.assertIn("草稿导读", a["answer"])
        self.assertEqual("综合草稿", a["sources"][0]["kind"])

    def test_16_followup_context(self):
        self.make()
        self.denied("ask", q="举个例子", followup=True)
        r = self.request("ask", q=QUESTION)
        self.assertTrue(r["canFollow"])
        self.request("save")
        x = self.request("ask", q="给个例子", followup=True)
        self.assertEqual(json.loads(self.prompts[-1][1])["previous"]["topic"], QUESTION)
        self.assertIn(FAKE_TEXT, self.prompts[-1][1])
        self.assertTrue(x.get("sections"))
        self.request("ask", q="晨曦港")
        self.assertNotIn("previous", json.loads(self.prompts[-1][1]))
        self.request("search", q=QUESTION)
        self.denied("ask", q="给个例子", followup=True)

    def test_17_quotes_and_repeat(self):
        self.make()

        def gen(system, user):
            i = next(o["id"] for o in json.loads(user)["sources"] if FAKE_TEXT in o["text"])
            return json.dumps(
                {
                    "sections": [
                        {
                            "kind": "解读",
                            "title": "起点",
                            "body": "同样的正文 [828]",
                            "refs": [i, i],
                            "quote": "假引文",
                        },
                        {"kind": "练习", "title": "数字", "body": "同样的正文", "refs": [i]},
                    ]
                }
            )

        self.a.generate = gen
        a = self.request("ask", q=QUESTION)
        self.assertIn("解读", a["sections"][0]["title"])
        self.assertNotIn("828", a["answer"])
        self.assertEqual(1, len(a["sections"]))
        self.assertEqual(1, len(a["sources"]))
        source = a["sources"][0]
        self.assertNotIn("假引文", source["snippet"])
        self.assertIn(FAKE_TEXT, source["snippet"])
        self.assertIn(
            source["snippet"], "\n".join(self.note.read_text().split("\n")[source["line"] - 1 :])
        )

    def test_18_followup_revalidation(self):
        self.make()
        self.request("summary", path=NOTE)
        self.note.write_text("原笔记已经改变")
        self.denied("ask", q="为什么", followup=True)

    def test_19_evidence_spread(self):
        self.make()
        write(
            self.root,
            "参考资料/纸艺.md",
            "## 纸艺练习\n初学纸艺要先认识纸纹。\n\n"
            + ("普通段落与纸艺材料背景。" * 42 + "\n\n") * 60
            + "## 实践\n折出小船后检验两侧是否对称，掌握对称折法。",
            "纸艺学习路线",
        )
        self.request("ask", q="针对纸艺怎么学习")
        self.assertIn("小船", self.prompts[-1][1])
        self.assertIn("纸纹", self.prompts[-1][1])
        self.assertRegex(self.prompts[-1][0], r"(换个|不同)情境.{0,8}自测")

    def test_20_avoids_generic(self):
        write(self.root, "参考资料/其他.md", "每周学习三小时，学习计划，开始学习。", "学习指南")
        self.make()
        r = self.request("ask", q="针对镜霜树栖球怎么学习？")
        self.assertFalse(r["sources"])
        self.assertFalse(self.prompts)

    def test_21_inbox_only_follow(self):
        p = "00_Inbox/星港.md"
        write(self.root, p, "临时记录里的星港调度与鲸群迁移", "收集记录")
        self.make()
        self.request("summary", path=p)
        self.request("ask", q="星港调度的建议", followup=True)
        self.assertNotIn(FAKE_TEXT, self.prompts[-1][1])
        self.assertIn("临时记录", self.prompts[-1][1])

    def test_22_table_line_identity(self):
        self.make()
        from reading import chunks

        original = "## 区域记录\n本部分表格含一条已核对记录\n| 区域 | 船只 |\n|---|---|\n| 星港 | 9 |\n  \n在周四交付。"
        lines = original.split("\n")
        segments = list(chunks(lines, 0, None))
        self.assertTrue(segments)
        for n, block, _, _ in segments:
            self.assertIn(block, "\n".join(lines[n : n + block.count("\n") + 1]))
        self.assertTrue(any("星港" in block for _, block, _, _ in segments))

    def test_23_topic_separation(self):
        self.make()
        write(self.root, "参考资料/学习计划.md", "学习方法与日程管理。", "学习指南")
        write(self.root, "参考资料/光圈.md", "曝光三角包括光圈、快门及感光度。", "曝光三角入门")
        hits = self.hits("我应该怎么学习摄影")
        self.assertIn("参考资料/光圈.md", hits)
        self.assertNotIn("参考资料/学习计划.md", hits)

    def test_24_source_cannot_supply_action(self):
        self.make()
        self.a.generate = lambda *args: json.dumps(
            {
                "sections": [
                    {"kind": "练习", "title": "试一试", "body": "写一份简明的复盘", "refs": [1]}
                ],
                "action": "save",
            }
        )
        r = self.request("ask", q=QUESTION)
        self.assertTrue(r["canSave"])
        self.assertEqual(list((self.root / "synthesis").rglob("*.md")), [])
        self.assertIn("练习", r["sections"][0]["title"])


if __name__ == "__main__":
    # Standalone runs add a process-global audit hook in this disposable process.
    # Discovery imports these tests without modifying the caller's audit policy.
    with tempfile.TemporaryDirectory(prefix="fake-ob-", dir=HERE) as tmp:
        SANDBOX = Path(tmp)
        os.chdir(tmp)
        os.environ.update(HOME=tmp, TMPDIR=tmp, XDG_CACHE_HOME=tmp, XDG_DATA_HOME=tmp)
        tempfile.tempdir = tmp
        sys.addaudithook(audit)
        unittest.main()
