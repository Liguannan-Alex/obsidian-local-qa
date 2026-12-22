"""Run a short-lived Ollama service on loopback. Never pull as a side effect of Q&A."""

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

from reading import SCHEMA

DEFAULT_MODEL = "muse-glimmer-1.5:latest"
MIN_VERSION = (0, 40, 25)


class ModelError(RuntimeError):
    """Safe to display in the local UI."""


def model_name():
    name = os.environ.get("NOTES_MODEL", DEFAULT_MODEL).strip()
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,160}", name)
        or ".." in name
        or "//" in name
        or name.endswith(("/", ":"))
    ):
        raise ModelError("请检查 NOTES_MODEL，使用 Ollama 本地模型名或标签。")
    if re.search(r"(^|[-:./])cloud($|[-:./])", name, re.I):
        raise ModelError("不支持云端模型，请选择已下载的本地模型。")
    return name


def find_tool():
    configured = os.environ.get("NOTES_OLLAMA")
    if configured and not Path(configured).is_absolute():
        raise ModelError("NOTES_OLLAMA 应指向本机 Ollama 可执行文件的绝对路径。")
    candidates = (
        [configured]
        if configured
        else [
            shutil.which("ollama"),
            "/Applications/Ollama.app/Contents/Resources/ollama",
            "/opt/homebrew/bin/ollama",
            "/usr/local/bin/ollama",
        ]
    )
    for item in candidates:
        if item and Path(item).is_file() and os.access(item, os.X_OK):
            return Path(item).resolve()
    raise ModelError("未找到 Ollama。请先安装 Ollama，或设置 NOTES_OLLAMA。搜原文无需模型。")


def version_tuple(value):
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)", value)
    if not match:
        raise ModelError("无法识别 Ollama 版本，请安装稳定版。")
    return tuple(map(int, match.groups()))


def validate_info(info):
    if not isinstance(info, dict) or not info.get("details"):
        raise ModelError("无法确认模型在本机，请用 ollama list 核对。")
    if info.get("remote_host") or info.get("remote_model") or info["details"].get("remote_host"):
        raise ModelError("此模型依赖远程推理，未发送笔记。")
    caps = info.get("capabilities", [])
    if caps and "completion" not in caps:
        raise ModelError("该模型不能生成文字，请选择支持对话的本地模型。")


class LocalModel:
    def __init__(self):
        self.proc = None
        self.port = None
        self.name = None
        self.info = {}
        self.version = None

    def close(self):
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=4)

    def api(self, endpoint, data=None, timeout=3):
        if self.proc is None or self.proc.poll() is not None:
            raise ModelError("本机模型服务已结束。请检查 Ollama 版本和可用内存。")
        h = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            h.connect()
            if self.proc.poll() is not None:
                raise ModelError("本机模型服务已关闭。")
            h.request(
                "GET" if data is None else "POST",
                "/api/" + endpoint,
                None if data is None else json.dumps(data, ensure_ascii=False).encode(),
                {"Content-Type": "application/json"},
            )
            response = h.getresponse()
            if endpoint == "show" and response.status == 404:
                raise ModelError(
                    f"未找到本地模型 {self.name}。请先在终端执行 ollama pull {self.name}"
                )
            if response.status != 200:
                raise ModelError(
                    f"本地 Ollama 返回 {response.status}。请检查模型、内存和结构化输出支持。"
                )
            return json.loads(response.read(8 * 1024 * 1024))
        except (http.client.HTTPException, json.JSONDecodeError) as err:
            raise ModelError("本地模型返回不完整，请重新启动后再试。") from err
        finally:
            h.close()

    def start(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.name = model_name()
        tool = find_tool()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        env = {
            k: os.environ[k]
            for k in ("HOME", "TMPDIR", "LANG", "USER", "LOGNAME", "PATH")
            if k in os.environ
        }
        env.update(
            OLLAMA_HOST=f"127.0.0.1:{self.port}",
            OLLAMA_NO_CLOUD="1",
            OLLAMA_NOPRUNE="1",
            OLLAMA_KEEP_ALIVE="5m",
            OLLAMA_NOHISTORY="1",
            OLLAMA_CONTEXT_LENGTH="16384",
            OLLAMA_NUM_PARALLEL="1",
            NO_PROXY="127.0.0.1,localhost",
        )
        if os.environ.get("OLLAMA_MODELS"):
            model_dir = Path(os.environ["OLLAMA_MODELS"]).expanduser()
            if not model_dir.is_absolute():
                raise ModelError("自定义模型目录 OLLAMA_MODELS 需要绝对路径。")
            env["OLLAMA_MODELS"] = str(model_dir)
        self.proc = subprocess.Popen(
            [str(tool), "serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=tool.parent,
        )
        try:
            for _ in range(150):
                time.sleep(0.10)
                try:
                    self.version = self.api("version").get("version", "")
                    break
                except OSError:
                    continue
            else:
                raise ModelError("本地 Ollama 启动超时。")
            if version_tuple(self.version) < MIN_VERSION:
                raise ModelError("请将 Ollama 更新到 0.40.25 或更高版本。")
            self.info = self.api("show", {"model": self.name}, timeout=20)
            validate_info(self.info)
        except BaseException:
            self.close()
            raise

    def __call__(self, system, payload):
        self.start()
        req = {
            "model": self.name,
            "stream": False,
            "keep_alive": "5m",
            "format": SCHEMA,
            "options": {"temperature": 0.1, "num_ctx": 16384, "num_predict": 5500, "seed": 49},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": payload},
            ],
        }
        if self.info["details"].get("family") == "muse_glimmer":
            req["think"] = "low"
        data = self.api("chat", req, timeout=240)
        if data.get("done_reason") == "length":
            raise ModelError("本次生成达到上限，请缩小到一个具体问题再试。")
        result = data.get("message", {}).get("content", "")
        if not result:
            raise ModelError("没有收到文字回答，请检查本机模型。")
        return result
