"""Local JSON-lines bridge for the desktop app. No tool execution and no chat history."""

import datetime
import json
import os
import re
import signal
import sys
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).absolute().parent))
from inference import LocalModel, ModelError
from reading import decode, evidence_for, instructions, intent
from vault import INBOX, Catalog, Entry, Vault, allowed, digest, fold

BASE = Path(__file__).absolute().parent


def pick(text, entry, hits, summary=False):
    # Score exact line matches, then include neighboring lines within a bounded context.
    lines = text.split("\n")
    ids = [i for i in range(min(entry.start, len(lines) - 1), len(lines)) if lines[i].strip()]
    if not ids:
        ids = [0]
    if summary or not hits:
        return ids[0], lines

    def weight(i):
        s = fold(lines[i])
        a = sum(w * (1 + 0.12 * min(3, s.count(t))) for t, w in hits if t in s)
        if s.lstrip().startswith("#"):
            a *= 1.18
        if s.lstrip().startswith(("|", "[[")):
            a *= 0.8
        return a

    return max(ids, key=weight), lines


def snippet(s, hits=(), length=160):
    s = s.strip()
    marks = [fold(s).find(t) for t, w in hits if t in fold(s)]
    pos = max(0, (marks[0] if marks else 0) - 40)
    if len(s) <= length:
        return s
    return ("…" if pos else "") + s[pos : pos + length] + ("…" if pos + length < len(s) else "")


def inert(s):
    # Draft content cannot embed remote media, transclude notes, or run code blocks.
    safe = s.translate(
        str.maketrans(
            {
                "[": "［",
                "]": "］",
                "<": "＜",
                ">": "＞",
                "{": "｛",
                "}": "｝",
                "`": "｀",
                "~": "～",
                "!": "！",
                "%": "％",
            }
        )
    )
    safe = re.sub(r"［([1-9][0-9]?)］", r"[\1]", safe)
    return "\n".join("> " + x[:1600] for x in safe.splitlines())


class Assistant:
    def __init__(self, root, state, generate):
        self.v = Vault(root)
        self.c = Catalog(self.v)
        self.generate = generate
        self.context = None
        self.last = None

    def source(self, path, hits=(), single=False):
        text, st = self.v.read(path)
        entry = self.c.docs.get(path)
        if entry is None:
            if not path.startswith(INBOX + "/"):
                raise ValueError("笔记已变更，请刷新。")
            entry = Entry.build(path, text, st)
        elif st != entry.stamp or digest(text) != entry.sha:
            raise ValueError("笔记已变更，请刷新。")
        line, lines = pick(text, entry, hits, single)
        link = {
            "title": entry.title,
            "kind": entry.kind,
            "path": path,
            "line": line + 1,
            "snippet": snippet(lines[line], hits),
            "url": self.v.url(path),
        }
        return link, entry, text, lines

    def packet(self, answer="", sources=None, canSave=False, **extra):
        return {
            "ok": True,
            "count": len(self.c.docs),
            "answer": answer,
            "sources": sources or [],
            "canSave": canSave,
            **extra,
        }

    def ensure_fresh(self, refs):
        for path, sha in refs:
            value, _ = self.v.read(path)
            if digest(value) != sha:
                raise ValueError("来源已变更，请重新提问后再保存。")

    def save(self):
        if not self.last:
            raise ValueError("暂无可保存的回答。")
        question, answer, links, refs = self.last
        self.ensure_fresh(refs)
        stamp = datetime.datetime.now()
        title = "笔记整理 · " + stamp.strftime("%Y-%m-%d %H:%M")
        md = [
            "---",
            "title: " + json.dumps(title, ensure_ascii=False),
            "date: " + stamp.date().isoformat(),
            "type: synthesis",
            "status: draft",
            "tags:",
            "  - 本地问答",
            "origin: ai",
            "description: 由本机模型根据笔记整理，保留原文位置，供人工核对。",
            "---",
            "",
            "# " + title,
            "",
            "## 提问",
            "",
            inert(question),
            "",
            "## 整理结果",
            "",
            inert(answer),
            "",
            "## 原文依据",
            "",
        ]
        for i, src in enumerate(links, 1):
            target = src["path"][:-3]
            if any(ch in target for ch in ("#", "^", "[", "]", "|", "<", ">", "`")):
                link = "[打开原笔记](../" + quote(src["path"], safe="/") + ")"
            else:
                link = "[[" + target + "]]"
            md.extend(
                [
                    f"{i}. {link} · {src['kind']} · 第 {src['line']} 行",
                    "",
                    inert(src["snippet"]),
                    "",
                ]
            )
        path = self.v.write_draft("\n".join(md))
        self.last = None
        return self.packet(path=path, url=self.v.url(path))

    def handle(self, req):
        try:
            return self.action(req)
        except (
            OSError,
            ValueError,
            RuntimeError,
            TimeoutError,
            IndexError,
            KeyError,
            TypeError,
        ) as ex:
            self.last = None
            msg = (
                str(ex)
                if type(ex) in (ValueError, RuntimeError, ModelError)
                else "无法读取笔记或完成本机请求，请刷新后重试。"
            )
            return {"ok": False, "error": msg, "canSave": False}

    def action(self, req):
        op = req.get("op")
        if op == "save":
            return self.save()
        history = self.context if op == "ask" and req.get("followup") is True else None
        if op != "status":
            self.last = None
            self.context = None
        if op == "ask" and req.get("followup") is True and not history:
            raise ValueError("上一条问答已结束，请重新输入完整问题。")
        if history:
            self.ensure_fresh(history["checked"])
        state = self.c.refresh()
        if op == "status":
            return {"ok": True, **state}
        if op == "recent":
            cards = []
            for path in self.v.recent():
                try:
                    cards.append(self.source(path, single=True)[0])
                except (OSError, ValueError):
                    continue
            return self.packet(
                f"按修改时间列出最近 {len(cards)} 篇。选择一篇整理，收件箱内容不进入常规检索。",
                cards,
            )
        draft_guide = False
        main_path = None
        if op == "summary":
            path = req.get("path", "")
            main_path = path
            allowed(path)
            if path not in self.c.docs and path not in self.v.recent():
                raise ValueError("这篇笔记不在当前可读范围。")
            items = [self.source(path, single=True)]
            question = (
                "整理《"
                + items[0][0]["title"]
                + "》。提炼主题、核心观点和明确的待确认事项。不要加任务。"
            )
        elif op in ("ask", "search"):
            question = req.get("q", "").strip()
            if not question or len(question) > 800:
                raise ValueError("请输入 1 到 800 字的问题或关键词。")
            lookup = question if not history else history["topic"]
            if history and history["path"]:
                main_path = history["path"]
                allowed(main_path)
                selected_item = self.source(main_path, single=True)
                items = [selected_item]
                draft_guide = selected_item[1].kind == "综合草稿"
                results = None
            else:
                results = self.c.search(lookup, 24)
                if history:
                    # Only add supplemental matches that overlap the original topic.
                    sub = {p: sc for sc, p, _ in self.c.search(question, 24)}
                    results.sort(
                        key=lambda x: -(
                            x[0] * (1.0 + 0.5 * sub.get(x[1], 0) / max([1, *sub.values()]))
                        )
                    )
            if results is not None:
                if not results:
                    return self.packet(
                        "没有找到匹配的笔记。可试试原文里的专有名词，或从最近收件箱单独选择一篇。"
                    )
                if op == "search":
                    cards = [self.source(path, hits)[0] for _, path, hits in results]
                    return self.packet(
                        f"列出最相关的 {len(cards)} 篇。可打开原文核对，或选择一篇整理。", cards
                    )
                best = results[0][0]
                useful = [r for r in results if r[0] >= best * 0.23]
                # A draft-only result is a reading guide and cannot establish facts.
                filtered = [x for x in useful if self.c.docs[x[1]].kind != "综合草稿"]
                draft_guide = not filtered or (
                    filtered[0][0] < 0.48 * best and self.c.docs[useful[0][1]].kind == "综合草稿"
                )
                if draft_guide:
                    selected = [row for row in useful if self.c.docs[row[1]].kind == "综合草稿"][:3]
                else:
                    selected = filtered[:5]
                    raws = [row for row in filtered if self.c.docs[row[1]].kind == "原始资料"]
                    if raws and raws[0] not in selected:
                        selected[-1] = raws[0]
                items = [self.source(path, hits) for _, path, hits in selected]
        else:
            raise ValueError("不支持此操作。")
        topic = history["topic"] if history else question
        mode = "summary" if op == "summary" else intent(question)
        if history and mode == "explain":
            mode = "continue"
        if op == "summary":
            draft_guide = items[0][1].kind == "综合草稿"
        notes, blocks, by_id, partial = evidence_for(
            items, topic, mode, question if history else "", draft_guide
        )
        if not blocks:
            return self.packet(
                "只找到目录或无关内容，暂时缺少原文依据。", [item[0] for item in items]
            )
        request = {"question": question, "notes": notes, "sources": blocks}
        if history:
            request["previous"] = {k: history[k] for k in ("topic", "question", "answer")}
        refs = [(card["path"], entry.sha) for card, entry, _, _ in items]
        instruction = instructions(mode, topic + " " + question, draft_guide, history)
        raw = self.generate(instruction, json.dumps(request, ensure_ascii=False))
        self.ensure_fresh(refs)
        sections, cards = decode(raw, by_id)
        if not sections:
            return self.packet(
                "尚无足够的原文支持回答。下面是检索到的相关笔记。", [item[0] for item in items]
            )
        warning = []
        if draft_guide:
            warning.append("草稿导读 · 以下仅概括已有草稿，未按原始资料核实。")
        elif any("草稿" in x["kind"] or x["kind"] == "最近收集" for x in cards):
            warning.append("含草稿或收集材料，请核实其中的观点和计划。")
        if partial:
            warning.append("长笔记按段选读，以下仅整理选中的片段。")
        if warning:
            sections.insert(0, dict(title="", body=" ".join(warning)))
        body = "\n\n".join((s["title"] + "\n" if s["title"] else "") + s["body"] for s in sections)
        saved_question = question if not history else topic + "\n追问　" + question
        self.last = (saved_question, body, cards, refs)
        self.context = dict(
            topic=topic, question=question, answer=body[:1100], path=main_path, checked=refs
        )
        return self.packet(body, cards, True, sections=sections, canFollow=True)


def main():
    os.umask(0o077)
    model = LocalModel()
    target = os.environ.get("NOTES_VAULT", "").strip()
    try:
        if not target or not Path(target).is_absolute():
            raise ValueError("请先指定笔记库。")
        assistant = Assistant(Path(target), BASE, model)
    except (ValueError, OSError):
        error = {
            "ok": False,
            "error": "请指定一个有效、可读取的绝对笔记库路径，不能选择主目录、文件系统根或符号链接。",
        }
        for _ in sys.stdin:
            print(json.dumps(error, ensure_ascii=False), flush=True)
        return

    def terminate(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, terminate)
    try:
        for line in sys.stdin:
            try:
                data = json.loads(line)
                response = (
                    assistant.handle(data)
                    if isinstance(data, dict)
                    else {"ok": False, "error": "输入格式错误。"}
                )
            except Exception:
                response = {"ok": False, "error": "本地请求失败。请刷新索引或重新打开助手。"}
            print(json.dumps(response, ensure_ascii=False), flush=True)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    finally:
        model.close()


if __name__ == "__main__":
    main()
