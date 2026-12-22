"""Command line interface. Use a specific notebook directory, never an implicit cwd."""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).absolute().parent))
from bridge import Assistant
from inference import LocalModel


def parser():
    p = argparse.ArgumentParser(description="从本地 Markdown 笔记检索、提问或整理。")
    p.add_argument(
        "--vault", default=os.environ.get("NOTES_VAULT"), help="笔记目录，或设置 NOTES_VAULT"
    )
    p.add_argument("--json", action="store_true", help="输出 JSON，可能包含笔记原文和路径")
    sub = p.add_subparsers(dest="op", required=True)
    sub.add_parser("status", help="检查可读笔记数量，不启动模型")
    sub.add_parser("recent", help="单列 00_Inbox 中最近 20 篇")
    sub.add_parser("doctor", help="检查 Ollama 和本地模型，不读取笔记")
    sub.add_parser("chat", help="交互问答。/follow 追问，/save 保存草稿，/bye 退出")
    for name, desc in (
        ("search", "按关键词查原文"),
        ("ask", "据笔记回答一个问题"),
        ("summary", "整理指定相对路径的单篇笔记"),
    ):
        sp = sub.add_parser(name, help=desc)
        sp.add_argument("path" if name == "summary" else "q")
    return p


def render(result, as_json=False):
    if as_json:
        print(json.dumps(result, ensure_ascii=False))
    elif not result.get("ok"):
        print(result.get("error", "操作失败"), file=sys.stderr)
    elif "version" in result:
        print(f"Ollama {result['version']} · {result['model']} · 本地模型可用")
    elif "path" in result:
        print(f"已新建 {result['path']}")
    elif "sources" not in result:
        print(
            f"已索引 {result['count']} 篇，更新 {result['updated']} 篇，移除 {result['removed']} 篇，跳过 {result['skipped']} 篇。"
        )
    else:
        print(result["answer"])
        for i, item in enumerate(result.get("sources", []), 1):
            print(f"\n[{i}] {item['path']} · 第 {item['line']} 行 · {item['kind']}")
            print(item["snippet"])


def chat(a):
    print("直接提问 · /follow 追问内容 · /search 关键词 · /save 保存上次回答 · /bye 退出")
    while True:
        try:
            line = input("› ").strip()
        except EOFError:
            return
        if not line:
            continue
        if line in ("/bye", "/quit"):
            return
        if line == "/save":
            if (
                input("确认在 synthesis 下新增草稿？笔记库同步服务也可能同步此文件。输入 y 确认 ")
                .strip()
                .lower()
                != "y"
            ):
                continue
            req = {"op": "save"}
        elif line.startswith("/search "):
            req = {"op": "search", "q": line[8:]}
        elif line.startswith("/follow "):
            req = {"op": "ask", "q": line[8:], "followup": True}
        else:
            req = {"op": "ask", "q": line}
        render(a.handle(req))


def main():
    os.umask(0o077)
    p = parser()
    args = p.parse_args()
    if not args.vault and args.op != "doctor":
        p.error("需要 --vault 路径或 NOTES_VAULT。")
    if args.op == "chat" and args.json:
        p.error("交互模式不支持 --json。")
    local = LocalModel()
    try:
        if args.op == "doctor":
            local.start()
            result = {"ok": True, "version": local.version, "model": local.name}
        else:
            if not args.vault.strip():
                raise ValueError("需要非空笔记库路径。")
            obj = Assistant(Path(args.vault).expanduser(), None, local)
            if args.op == "chat":
                chat(obj)
                return 0
            result = obj.handle({k: v for k, v in vars(args).items() if k in ("op", "q", "path")})
    except (OSError, RuntimeError, ValueError) as err:
        result = {
            "ok": False,
            "error": str(err)
            if isinstance(err, (RuntimeError, ValueError))
            else "无法打开目录或本地服务，请检查路径和权限。",
        }
    except (KeyboardInterrupt, EOFError):
        return 130
    finally:
        local.close()
    render(result, args.json)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
