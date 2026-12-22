"""Exercise the public bridge against a temporary copy of the bundled examples."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def require(condition, why):
    if not condition:
        raise SystemExit(why)


def test(model):
    with tempfile.TemporaryDirectory(prefix="notes demo ") as work:
        vault = Path(work) / "摄影练习"
        files = (ROOT / "examples" / "demo-vault").rglob("*.md")
        before = {}
        for f in files:
            rel = f.relative_to(ROOT / "examples" / "demo-vault")
            if f.is_symlink() or f.name.startswith("本地问答-"):
                continue
            dest = vault / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(f.read_bytes())
            before[rel] = hashlib.sha256(dest.read_bytes()).digest()
        require(len(before) == 7, "请使用未修改的 7 篇摄影示例。")
        env = {**os.environ, "NOTES_VAULT": str(vault), "NOTES_EXCLUDE": ""}
        with subprocess.Popen(
            [sys.executable, "-IBu", str(ROOT / "src" / "bridge.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=work,
        ) as proc:

            def send(op, **args):
                proc.stdin.write(json.dumps({"op": op, **args}) + "\n")
                proc.stdin.flush()
                result = json.loads(proc.stdout.readline())
                require(result["ok"], result.get("error", "未知错误"))
                return result

            def verify(result):
                require(result.get("canSave") and result.get("canFollow"), "缺少有依据的回答")
                for ref in result["sources"]:
                    rel = Path(ref["path"])
                    require(rel in before, "来源超出示例")
                    lines = (vault / rel).read_text(encoding="utf-8").split("\n")
                    i = ref["line"] - 1
                    count = ref["snippet"].count("\n") + 1
                    require(
                        i >= 0 and ref["snippet"] in "\n".join(lines[i : i + count]),
                        "引文与行号不符",
                    )
                print(result["answer"], flush=True)

            try:
                require(send("status")["count"] == 6, "主索引数量不符")
                require(len(send("recent")["sources"]) == 1, "收件箱数量不符")
                require(not send("search", q="松果灯塔")["sources"], "收件箱混入主索引")
                require(send("search", q="曝光三角")["sources"], "检索没有命中")
                require(not send("ask", q="nohit85475297")["sources"], "无证据问题不应生成答案")
                print("通过 · 索引、检索、收件箱隔离与无命中处理", flush=True)
                if model:
                    verify(send("ask", q="快门和光圈有什么关系？"))
                    verify(
                        send(
                            "ask",
                            q="如果我只把快门从 1/250 秒改到 1/500 秒，其他参数不动呢？",
                            followup=True,
                        )
                    )
                    saved = send("save")
                    path = vault / saved["path"]
                    require(
                        path.parent == vault / "synthesis"
                        and "status: draft" in path.read_text(encoding="utf-8"),
                        "草稿写入有误",
                    )
                    require(send("status")["count"] == 6, "生成的草稿不应被召回")
                    print("通过 · 本地模型、追问、逐字引用与临时副本草稿。请人工复核答案含义。")
                for name, sha in before.items():
                    require(
                        hashlib.sha256((vault / name).read_bytes()).digest() == sha,
                        "原始示例有变化",
                    )
            finally:
                proc.stdin.close()
                proc.wait(timeout=20)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--with-model", action="store_true", help="调用已下载的本地模型；仅写到临时目录")
    test(p.parse_args().with_model)
