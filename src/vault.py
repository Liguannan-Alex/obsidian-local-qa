"""Descriptor-relative note access and an incremental, in-memory Markdown index."""

import hashlib
import math
import os
import re
import stat
import unicodedata
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

INBOX = "00_Inbox"
DRAFTS = "synthesis"
SELF = "本地问答-"
MAX_BYTES = 8 * 1024 * 1024
SKIP = frozenset(
    {
        "_secure",
        "_private",
        "private",
        "私密",
        "隐私",
        "私有",
        "_assets",
        "_exports",
        "_meta",
        "__macosx",
        "node_modules",
        "__pycache__",
        "cache",
        "_cache",
        "caches",
        "缓存",
    }
)
CONTROL_FILES = {"agents.md", "claude.md", "gemini.md", "copilot-instructions.md"}
GUIDE_FILES = {"wiki/schema.md", "wiki/02-wiki/index.md", "wiki/02-wiki/log.md"}


def fold(s):
    return unicodedata.normalize("NFKC", s).casefold()


def extra_exclusions():
    """NOTES_EXCLUDE holds directory names, not paths or glob expressions."""
    names = set()
    for name in os.environ.get("NOTES_EXCLUDE", "").split(":"):
        name = fold(name.strip())
        if not name:
            continue
        if "/" in name or "\\" in name or name in (".", ".."):
            raise ValueError("NOTES_EXCLUDE 请填写目录名，多个名称用冒号分隔。")
        names.add(name)
    return names


def valid_name(name, excluded=None):
    """Reject aliases of control names before inspecting a filesystem entry."""
    if not isinstance(name, str):
        return False
    s = fold(name)
    return (
        bool(s)
        and not s.startswith(".")
        and s not in SKIP
        and s not in (extra_exclusions() if excluded is None else excluded)
        and "/" not in s
        and "\\" not in s
        and not any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in s)
    )


def parts_of(path):
    if not isinstance(path, str):
        raise ValueError("需要相对笔记路径。")
    parts = path.split("/")
    excluded = extra_exclusions()
    if not all(valid_name(x, excluded) for x in parts):
        raise ValueError("该路径不在允许范围内。")
    return parts


def note_path(path, *, draft_link=False):
    parts = parts_of(path)
    name = fold(parts[-1])
    # Reserve the first-level inbox and canonicalize its spelling.
    if any(fold(x) == INBOX.casefold() and (i or x != INBOX) for i, x in enumerate(parts[:-1])):
        raise ValueError("只能使用库根目录的 00_Inbox。")
    if (
        not parts[-1].casefold().endswith(".md")
        or name in CONTROL_FILES
        or fold(path) in GUIDE_FILES
        or (not draft_link and name.startswith(SELF))
    ):
        raise ValueError("该路径不在笔记范围内。")
    return parts


def allowed(path):
    return note_path(path)


def stamp(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def regular(st):
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1


def digest(s):
    return hashlib.sha256(s.encode("utf8")).hexdigest()


def label(s):
    return re.sub(r"[\x00-\x1f\x7f]", " ", s).strip()[:150]


class Vault:
    """Scan only the selected directory; never infer a path from the current session."""

    def __init__(self, root):
        if not root or not os.fspath(root).strip():
            raise ValueError("请显式指定笔记库目录。")
        candidate = Path(root).expanduser().absolute()
        if not valid_name(candidate.name):
            raise ValueError("笔记库路径无效或已排除。")

        def check_ancestors(directory):
            for part in directory.parts:
                if fold(part).startswith(".") or fold(part) in {
                    "_secure",
                    "_private",
                    "node_modules",
                }:
                    raise ValueError("笔记库路径已排除。")

        # Resolve parent aliases such as /tmp on macOS. Never follow the final component.
        check_ancestors(candidate)
        self.root = candidate.parent.resolve(strict=True) / candidate.name
        check_ancestors(self.root)
        st = self.root.lstat()
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError("笔记库路径必须是实际目录，不能是符号链接。")
        self.identity = stamp(st)[:2]
        home = Path.home().resolve()
        if (
            self.root == self.root.parent
            or home.is_relative_to(self.root)
            or (home.exists() and stamp(home.stat())[:2] == self.identity)
        ):
            raise ValueError("请选择具体的笔记库，不能选择主目录或其上级目录。")
        self.skipped = 0

    @contextmanager
    def folder(self, parts=()):
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(self.root, flags)
        try:
            if stamp(os.fstat(fd))[:2] != self.identity:
                raise ValueError("笔记库位置已变化，请重启。")
            for name in parts:
                if not valid_name(name):
                    raise ValueError("目录已排除。")
                child = os.open(name, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def walk(self, zone=None):
        """Yield eligible relative paths and stat fingerprints. The inbox is opt-in."""
        excluded = extra_exclusions()
        if zone is not None:
            if not valid_name(zone, excluded) or (fold(zone) == INBOX.casefold() and zone != INBOX):
                raise ValueError("此目录不可读取。")

        def descend(fd, prefix):
            with os.scandir(fd) as it:
                names = sorted(e.name for e in it if valid_name(e.name, excluded))
            for name in names:
                if fold(name) == INBOX.casefold():
                    continue
                path = prefix + name
                try:
                    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode):
                        child = os.open(
                            name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                        )
                        try:
                            yield from descend(child, path + "/")
                        finally:
                            os.close(child)
                    elif name.casefold().endswith(".md"):
                        if not regular(st) or st.st_size > MAX_BYTES:
                            self.skipped += 1
                            continue
                        try:
                            allowed(path)
                        except ValueError:
                            continue
                        yield path, stamp(st)
                except OSError:
                    self.skipped += 1

        try:
            with self.folder([zone] if zone else ()) as fd:
                yield from descend(fd, zone + "/" if zone else "")
        except FileNotFoundError:
            if zone is None:
                raise ValueError("笔记库已移除。")
        except OSError:
            if zone is None:
                raise ValueError("笔记库当前不可访问。")
            self.skipped += 1

    def recent(self):
        if not valid_name(INBOX):
            return {}
        return dict(sorted(self.walk(INBOX), key=lambda x: (-x[1][3], x[0]))[:20])

    def read(self, path):
        parts = allowed(path)
        if parts[0] == INBOX and path not in self.recent():
            raise ValueError("只能读取最近 20 篇收件箱笔记。")
        with self.folder(parts[:-1]) as d:
            st = os.stat(parts[-1], dir_fd=d, follow_symlinks=False)
            if not regular(st) or st.st_size > MAX_BYTES:
                raise ValueError("跳过链接、特殊文件或过大的文件。")
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            fd = os.open(parts[-1], flags, dir_fd=d)
            with os.fdopen(fd, "rb") as f:
                opened = os.fstat(fd)
                if stamp(st) != stamp(opened) or not regular(opened):
                    raise ValueError("文件已变更，请刷新。")
                text = f.read(MAX_BYTES + 1)
                if len(text) != st.st_size or stamp(os.fstat(fd)) != stamp(st) or b"\x00" in text:
                    raise ValueError("文件正在变更或不可读，请刷新。")
        return text.decode("utf-8-sig"), stamp(st)

    def url(self, path):
        note_path(path, draft_link=True)
        return "obsidian://open?path=" + quote(str(self.root / path), safe="")

    def write_draft(self, md):
        if not valid_name(DRAFTS):
            raise ValueError("草稿目录已排除，无法保存。")
        name = SELF + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:7] + ".md"
        with self.folder() as base:
            try:
                os.mkdir(DRAFTS, 0o700, dir_fd=base)
            except FileExistsError:
                pass
        with self.folder([DRAFTS]) as fd:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            h = os.open(name, flags, 0o600, dir_fd=fd)
            with os.fdopen(h, "w", encoding="utf8") as f:
                f.write(md)
                f.flush()
                os.fsync(h)
        return DRAFTS + "/" + name


def meta_parts(s):
    # Parse single-line frontmatter and simple lists, never construct YAML objects.
    head = re.match(r"\A---[ \t]*\r?\n(.*?)\r?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)", s[:32768], re.S)
    if not head:
        return {}, 0
    meta = {}
    key = ""
    for line in head.group(1).splitlines():
        m = re.match(r"^(title|type|tags|status|date|description|aliases|origin)\s*:\s*(.*)", line)
        if m:
            key = m.group(1)
            meta[key] = m.group(2).strip(" \t\"'[]")[:400]
        elif key in ("tags", "aliases") and re.match(r"^\s*- ", line):
            meta[key] += " " + line.lstrip(" -")[:100]
        else:
            key = ""
    return meta, s[: head.end()].count("\n")


def classify(path, meta):
    """Optional labels influence ranking; all other layouts are ordinary notes."""
    parts = fold(path).split("/")[:-1]
    status = meta.get("status")
    if path.startswith(INBOX + "/"):
        return "最近收集", 0.90
    if DRAFTS in parts or "syntheses" in parts or meta.get("type") == "synthesis":
        return "综合草稿", 0.58
    if status in ("draft", "in-progress") or "drafts" in parts:
        return "写作草稿", 0.84
    if "01-raw" in parts or status == "raw":
        return "原始资料", 1.36
    if "shipped" in parts or status in ("shipped", "published"):
        return "已发布", 1.30
    if "concepts" in parts:
        return "Wiki 概念", 1.25
    if "sources" in parts:
        return "Wiki 摘要", 1.02
    if "wiki" in parts:
        return "Wiki 资料", 1.01
    if any(part.endswith("library") for part in parts):
        return "资料库", 1.10
    return "普通笔记", 1.00


@dataclass
class Entry:
    stamp: tuple
    title: str
    kind: str
    weight: float
    head: str
    meta: str
    text: str
    start: int
    date: str
    sha: str

    @classmethod
    def build(cls, path, data, st, catalog=""):
        meta, offset = meta_parts(data)
        kind, w = classify(path, meta)
        title = label(meta.get("title", "")) or Path(path).stem
        keys = fold(
            " ".join(
                [meta.get(k, "") for k in ["tags", "type", "status", "description", "aliases"]]
            )
            + " "
            + catalog[:450]
        )
        return cls(
            st,
            title,
            kind,
            w,
            fold(title + " " + Path(path).stem),
            keys,
            fold(data),
            offset,
            label(meta.get("date", ""))[:10],
            digest(data),
        )


# Separate topic from intent. A "how do I learn X" request must match X
# before the presence of exercises or a roadmap can affect the ranking.
REQUEST = re.compile(
    r"请问|请帮我|请查|请根据|针对|应该|从哪里|从哪|从头|开始|继续|入门|不存在|关键词|"
    r"查询一下|能否帮忙|为什么|多少|怎么看待|看待|你觉得|我想|我该|建议|如果|帮我|"
    r"有没有|能否|能不能|能给我|有哪些|是什么|什么是|有什么|如何|怎样|怎么样|怎么|到底|"
    r"具体|我的|我在|我对|我曾经|曾经|了解|关于|有关|结合|根据|检索|查找|查询|找找|"
    r"整理一下|介绍一下|总结一下|概括一下|解释一下|说说|里面|之间|分别|笔记中|"
    r"笔记里|笔记库|文中|哪几|哪些|什么|哪里|提到过|提到|提过|写过|记录过|理解|"
    r"一下|相关|内容|定义|观点|关系|区别|差异|联系|对比|比较|零基础|小白|的|和|跟|与|"
    r"以及|还是|是否|在(?=哪)|有(?=多少)|吗|呢|请|我|^对|^从",
    re.I,
)
QUOTED = re.compile(r'\[\[([^\]\n|#]+)(?:[#|][^\]\n]*)?\]\]|“([^”\n]+)”|"([^"\n]+)"|《([^》\n]+)》')
WORD = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+(?:[.\-+#_][a-z0-9]+)*(?:\+\+|#)?")
LEARN = re.compile(
    r"学习|自学|怎么学|入门|开始学|先学|练习|零基础|先修|第一课|课程|学起|从哪.{0,4}学"
)
GUIDE = re.compile(
    r"总入口|全景地图|知识地图|训练|自学|学习|路径|路线|课程|先修|练习|入门|第[一二三四五1-5][课步]|阶段|实操|实战|新手|基础"
)
GENERIC = {
    "学习",
    "练习",
    "学习路径",
    "学习计划",
    "学习路线",
    "路线",
    "笔记",
    "方法",
    "资料",
    "计划",
    "记录",
    "总结",
    "整理",
    "有哪些",
    "想要",
    "路径",
    "自学",
    "相关",
    "步骤",
    "课程",
    "核心",
    "应该",
    "一下",
    "指南",
    "推荐",
    "建议",
    "初学者",
}
LEARN_COMPOUNDS = (
    "机器学习",
    "深度学习",
    "强化学习",
    "监督学习",
    "迁移学习",
    "元学习",
    "联邦学习",
    "终身学习",
    "自主学习",
    "学习率",
    "学习能力",
    "学习方法",
    "学习系统",
    "学习习惯",
    "学习效率",
)
EQUIVALENTS = (
    ("人工智能", "ai"),
    ("大语言模型", "大模型", "llm"),
    ("机器学习", "machine learning"),
    ("操作系统", "operating system"),
    ("图形处理器", "gpu"),
    ("网络安全", "信息安全", "网安", "cybersecurity", "cyber security"),
    ("摄影", "摄影术", "photography"),
    ("快门", "shutter"),
    ("光圈", "aperture"),
)
ALIASES = {
    term: tuple(other for other in group if other != term)
    for group in EQUIVALENTS
    for term in group
}


# A related field is useful for learning plans, but never treated as an exact mention.
def related(term, study):
    if study and term in ("摄影", "摄影术", "photography"):
        return ALIASES[term] + ("曝光三角", "构图基础")
    return ALIASES.get(term, ())


def literal_terms(query):
    return list(
        dict.fromkeys(
            x.strip().removesuffix(".md")
            for row in QUOTED.findall(query)
            for x in row
            if x.strip().removesuffix(".md")
        )
    )[:12]


def terms(query):
    q = fold(query).strip()[:400]
    exact = literal_terms(q)
    if exact:
        return exact, []
    chunks = []
    for t in WORD.findall(REQUEST.sub(" ", q)):
        t = re.sub(r"^(?:从|把|在)|(?:中|里|很重要)$", "", t)
        if not t.startswith(LEARN_COMPOUNDS):
            t = re.sub(
                r"^(?:想要|先学|自学|学习|学好|学会|练习|学(?!生|术|校|科|院|业|期|分|历|位|者|问)(?=.{2}))",
                "",
                t,
            )
        if not t.endswith(LEARN_COMPOUNDS):
            t = re.sub(
                r"(?:学习(?:计划|路径|路线|体系|指南|方法|资料)?|练习|课程|笔记|自学|学起|采用)$",
                "",
                t,
            )
        if t not in GENERIC and (len(t) > 1 or len(q) == 1 or t in ("c", "r")):
            chunks.append(t)
    if not chunks:
        # A literal phrase such as "学习计划" is searchable in its own right.
        chunks = [t for t in WORD.findall(REQUEST.sub(" ", q)) if len(t) > 1] or [
            t for t in WORD.findall(q) if len(t) > 1
        ]
    phrases = sorted(set(chunks), key=lambda s: (-len(s), s))[:24]
    extra = {
        t[i : i + n]
        for t in phrases
        if not t[0].isascii() and len(t) > 2
        for n in (2, 3)
        for i in range(len(t) - n + 1)
    }
    return phrases, sorted(extra - set(phrases) - GENERIC)[:80]


def occurrences(s, t):
    if t not in s:
        return 0
    if t[0].isascii():
        return len(re.findall(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", s))
    return s.count(t)


class Catalog:
    def __init__(self, vault):
        self.v = vault
        self.docs = {}

    def refresh(self):
        """Reuse unchanged note entries, dropping missing or newly excluded paths."""
        self.v.skipped = 0
        current = {}
        updates = 0
        for path, st in self.v.walk():
            old = self.docs.get(path)
            if old and old.stamp == st:
                current[path] = old
                continue
            try:
                text, st = self.v.read(path)
                if not text.strip():
                    self.v.skipped += 1
                    continue
                current[path] = Entry.build(path, text, st)
                updates += 1
            except (OSError, ValueError):
                self.v.skipped += 1
        removed = len(self.docs.keys() - current.keys())
        self.docs = current
        return dict(
            count=len(current),
            updated=updates,
            removed=removed,
            skipped=self.v.skipped,
            zones=dict(Counter(p.split("/", 1)[0] if "/" in p else "." for p in current)),
        )

    def search(self, query, limit=12):
        main, other = terms(query)
        if not main or limit <= 0:
            return []
        q = fold(query).strip()[:400]
        literal = bool(literal_terms(q))
        study = not literal and bool(LEARN.search(q))
        groups = {}
        for topic in main:
            aliases = related(topic, study) if not literal else ()
            grams = tuple(t for t in other if t in topic)
            groups[topic] = (aliases, grams)
        # Weights are per topic. Long words must not vote repeatedly via
        # overlapping bi/trigrams when the complete term already matched.
        n = len(self.docs)
        df = {t: sum(t in d.text or t in d.head for d in self.docs.values()) for t in main}
        if any(
            not df[t] and t.isascii() and any(c.isdigit() for c in t) and len(t) >= 7 for t in main
        ):
            return []
        idf = {t: 1 + math.log((n + 1) / (freq + 1)) for t, freq in df.items()}
        out = []
        for path, d in self.docs.items():
            # Frontmatter is a routing hint; it cannot establish a body match.
            body = d.text if not d.start else d.text.split("\n", d.start)[-1]
            title = fold(d.title)

            def match(t):
                a = occurrences(d.head, t)
                b = occurrences(body, t)
                if not a and not b:
                    return 0
                return (
                    0.38
                    + 1.35 * bool(a)
                    + 0.52 * (title == t)
                    + 0.42 * bool(b)
                    + 0.16 * (t in d.meta)
                    + 0.23 * math.log1p(min(b, 12))
                )

            total = 0
            matches = {}
            covered = 0
            for topic, (aliases, grams) in groups.items():
                direct = match(topic)
                if direct:
                    strong = [(topic, direct, 1.0)]
                else:
                    strong = [(t, m, 0.72) for t in aliases if (m := match(t))]
                if strong:
                    covered += 1
                    value = max(m * scale for t, m, scale in strong)
                    for t, m, scale in strong:
                        matches[t] = max(matches.get(t, 0), idf[topic] * scale)
                else:
                    # Fragment matches are recovery only. Reject an isolated
                    # shared bigram, which is especially noisy in long notes.
                    weak = [(t, m) for t in grams if (m := match(t))]
                    if not weak or (len(weak) == 1 and len(weak[0][0]) == 2):
                        continue
                    value = max(m for t, m in weak) * (0.38 if len(weak) == 1 else 0.53)
                    for t, m in weak:
                        matches[t] = max(matches.get(t, 0), idf[topic] * len(t) / 8.0)
                total += value * idf[topic]
            if not matches or (literal and covered != len(main)):
                continue
            score = total * d.weight * (1 + 0.85 * covered / len(main))
            if study:
                if GUIDE.search(d.head):
                    score *= 1.54
                if any(
                    word in d.head
                    for word in ("总入口", "全景地图", "知识地图", "先修", "入门指南")
                ):
                    score *= 1.35
                if GUIDE.search(body):
                    score *= 1.10
            hits = sorted(matches.items(), key=lambda item: (-item[1], -len(item[0]), item[0]))
            out.append((score, path, hits))
        out.sort(key=lambda row: (-row[0], row[1]))
        return out[:limit]
