"""Configuration and transport tests; no model, network or user notes required."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from inference import (
    LocalModel,
    ModelError,
    find_tool,
    model_name,
    validate_info,
    version_tuple,
)


class RuntimeTests(unittest.TestCase):
    def test_models(self):
        for name in ("a:cloud", "chat-cloud:large", "https://host/tag", "../tag", "--extra", "a b"):
            with self.subTest(name=name), patch.dict(os.environ, NOTES_MODEL=name):
                with self.assertRaises(ModelError):
                    model_name()
        with patch.dict(os.environ, NOTES_MODEL="sample:4b"):
            self.assertEqual(model_name(), "sample:4b")

    def test_local_only(self):
        details = {"family": "mock"}
        for bad in (
            {"remote_host": "example.org"},
            {"remote_model": "remote"},
            {"capabilities": ["embedding"]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ModelError):
                validate_info(dict(details=details, **bad))
        validate_info({"details": details, "capabilities": ["completion"]})

    def test_ollama_path(self):
        with patch.dict(os.environ, NOTES_OLLAMA="./ollama"):
            with self.assertRaises(ModelError):
                find_tool()

    def test_versions(self):
        self.assertLess(version_tuple("0.40.24"), version_tuple("v0.40.25"))
        self.assertGreater(version_tuple("0.41.0"), version_tuple("0.40.25"))
        with self.assertRaises(ModelError):
            version_tuple("unknown")

    def test_service_env(self):
        stub = LocalModel()
        with (
            patch.dict(
                os.environ,
                {
                    "OLLAMA_HOST": "0.0.0.0:9090",
                    "HTTPS_PROXY": "example",
                    "OLLAMA_ORIGINS": "*",
                    "NOTES_MODEL": "local:test",
                },
                clear=True,
            ),
            patch("inference.find_tool", return_value=Path("/usr/bin/ollama")),
            patch("inference.subprocess.Popen") as spawn,
            patch("inference.socket.socket") as sock,
            patch.object(
                stub, "api", side_effect=[{"version": "0.40.27"}, {"details": {"family": "test"}}]
            ),
        ):
            sock.return_value.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 19876)
            stub.start()
            env = spawn.call_args.kwargs["env"]
            self.assertEqual(env["OLLAMA_HOST"], "127.0.0.1:19876")
            self.assertEqual(env["OLLAMA_NO_CLOUD"], "1")
            self.assertNotIn("HTTPS_PROXY", env)
            self.assertNotIn("OLLAMA_ORIGINS", env)
            stub.close()

    def test_bridge_requires_explicit_vault(self):
        for v in ("", "relative", "."):
            with self.subTest(v=v):
                reply = subprocess.run(
                    [sys.executable, "-IB", str(ROOT / "src/bridge.py")],
                    input='{"op":"status"}\n',
                    text=True,
                    capture_output=True,
                    check=True,
                    env={**os.environ, "NOTES_VAULT": v},
                )
                self.assertFalse(json.loads(reply.stdout)["ok"])

    def test_unconfigured_search(self):
        r = subprocess.run(
            [
                sys.executable,
                "-IB",
                str(ROOT / "src/cli.py"),
                "--json",
                "--vault",
                str(ROOT / "examples/demo-vault"),
                "search",
                "曝光三角",
            ],
            env={**os.environ, "NOTES_OLLAMA": "/missing", "NOTES_EXCLUDE": ""},
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(r.stdout)["sources"][0]["path"], "基础/曝光三角.md")


if __name__ == "__main__":
    unittest.main()
