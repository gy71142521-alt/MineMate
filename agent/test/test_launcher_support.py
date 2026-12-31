"""临时配置、回环 HTTP 和隐藏 Tk 测试；不启动 Bot、不消耗模型费用。"""
import gc
import importlib
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[2]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from launcher_support import (AdminClient, ApiError, EnvFile, Redactor, StreamRedactor,
                              api_addresses, configuration_warnings, validate_url, prepare_tk)


class ConfigurationTests(unittest.TestCase):
    def test_quotes_comments_unknowns_and_concurrent_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env.example").write_text("# API用途\nLLM_API_KEY=\nPORT=8000\n", encoding="utf-8")
            path = root / ".env"
            path.write_text("# keep\nPORT=9000\nCUSTOM='保留 # 内容'\n", encoding="utf-8")
            env = EnvFile(root)
            value = "fake'\\key#美元${UNCHANGED}"
            env.save({**env.values, "LLM_API_KEY": value})
            self.assertEqual(env.values["LLM_API_KEY"], value)
            self.assertEqual(env.values["CUSTOM"], "保留 # 内容")
            self.assertIn("# keep", path.read_text(encoding="utf-8"))
            self.assertEqual(env.hints["LLM_API_KEY"], "API用途")
            path.write_text("PORT=9001\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "其它程序"):
                env.save({"PORT": "8001"})
            self.assertEqual(path.read_text(encoding="utf-8"), "PORT=9001\n")

    def test_missing_env_templates_and_single_line_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env.example").write_text("# comment\nPORT=8000\n", encoding="utf-8")
            with patch.dict(os.environ, {"PORT": "8123"}):
                env = EnvFile(root)
            self.assertFalse(env.path.exists())
            self.assertEqual(env.values["PORT"], "8123")
            for values in ({"PORT": "a\nb"}, {"NO=KEY": "value"}):
                with self.assertRaises(ValueError):
                    env.save(values)
            env.save(env.values)
            self.assertTrue(env.path.exists())
            self.assertEqual(env.values["PORT"], "8123")

    def test_urls_alignment_and_timeout_warnings(self):
        node = {"HTTP_HOST": "0.0.0.0", "HTTP_PORT": "3001", "AGENT_API_URL": "http://127.0.0.1:8001", "AGENT_TIMEOUT_MS": "1000"}
        agent = {"AGENT_HOST": "::", "AGENT_PORT": "8001", "NODE_API_URL": "http://127.0.0.1:3001", "TASK_TIMEOUT": "120"}
        self.assertEqual(api_addresses(node, agent), {"Node": "http://127.0.0.1:3001", "Python": "http://127.0.0.1:8001"})
        self.assertEqual(len(configuration_warnings(node, agent)), 1)
        for url in ("file:///a", "http://user:pass@localhost:8000", "http://localhost:0", "http://host:99999", "http://host/?key=x", "http://host/\n"):
            with self.assertRaises(ValueError):
                validate_url(url)

    def test_secrets_are_redacted_in_nested_results_and_split_streams(self):
        redactor = Redactor({"LLM_API_KEY": "secret-test-value", "TOOL_LLM_MAX_TOKENS": "2048"})
        self.assertEqual(redactor.text("2048"), "2048")
        result = redactor.data({"api_key": "anything", "list": ["secret-test-value"], "count": 2})
        self.assertEqual(result, {"api_key": "[已隐藏]", "list": ["[已隐藏]"], "count": 2})
        for split in range(1, len("secret-test-value")):
            stream = StreamRedactor(redactor)
            secret = "secret-test-value"
            output = stream.feed("日志 " + secret[:split]) + stream.feed(secret[split:] + " ok") + stream.feed("", final=True)
            self.assertEqual(output, "日志 [已隐藏] ok")


class AdminHttpTests(unittest.TestCase):
    def setUp(self):
        self.received = []
        self.started = threading.Event()
        self.release = threading.Event()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.respond()

            def do_POST(self):
                self.respond()

            def respond(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length)) if length else None
                owner.received.append((self.command, self.path, payload))
                if self.path == "/slow" or self.path == "/api/agent/message":
                    owner.started.set()
                    owner.release.wait(3)
                if self.path == "/invalid":
                    data = b"<html>error</html>"
                elif self.path == "/wrong":
                    data = b'{"success":true}'
                else:
                    data = json.dumps({"success": self.path != "/error", "data": payload or {"service": "ok"},
                                       "error": {"code": "BOT_NOT_READY", "message": "尚未出生"} if self.path == "/error" else None}).encode()
                self.send_response(503 if self.path == "/error" else 200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        address = f"http://127.0.0.1:{self.server.server_port}"
        self.client = AdminClient({"Node": address, "Python": address})

    def tearDown(self):
        self.release.set()
        self.client.cancel_message()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def test_health_world_memory_stop_and_steering_routes(self):
        self.client.request("Node", "GET", "/health")
        self.client.request("Node", "GET", "/api/world")
        self.client.memory("Steve")
        self.client.memory("Steve", reset=True)
        self.client.command("Steve", "结束", steer=True)
        self.client.stop("Steve")
        self.assertEqual([path for _, path, _ in self.received], ["/health", "/api/world", "/api/agent/memory/Steve", "/api/agent/memory/Steve/reset", "/api/agent/steer", "/api/movement/stop"])
        self.assertEqual(self.received[-2][2], {"player": "Steve", "message": "结束"})
        self.assertEqual(self.received[-1][2], {"username": "Steve"})

    def test_long_command_cancel_does_not_block_stop_and_rejects_duplicate(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            pending = executor.submit(self.client.command, "Steve", "采集木头", timeout=4)
            self.assertTrue(self.started.wait(2))
            with self.assertRaisesRegex(ApiError, "上一条任务"):
                self.client.command("Steve", "重复")
            self.assertTrue(self.client.stop("Steve")["success"])
            with self.assertRaises(ApiError):
                pending.result(timeout=2)
        self.assertEqual(len([path for _, path, _ in self.received if path == "/api/agent/message"]), 1)

    def test_errors_timeouts_and_invalid_response_are_bounded(self):
        error = self.client.request("Node", "GET", "/error")
        self.assertFalse(error["success"])
        self.assertEqual(error["http_status"], 503)
        for path in ("/invalid", "/wrong"):
            with self.assertRaises(ApiError):
                self.client.request("Node", "GET", path)
        with self.assertRaisesRegex(ApiError, "超时"):
            self.client.request("Node", "GET", "/slow", timeout=.05)
        with socket.socket() as closed:
            closed.bind(("127.0.0.1", 0))
            port = closed.getsockname()[1]
        offline = AdminClient({"Node": f"http://127.0.0.1:{port}"})
        import httpx
        with patch("launcher_support.httpx.AsyncClient.stream", side_effect=httpx.ConnectError("offline")):
            with self.assertRaisesRegex(ApiError, "服务连接失败"):
                offline.request("Node", "GET", "/health", timeout=.1)

    def test_invalid_commands_never_reach_http(self):
        for player, text in (("../bad", "hi"), ("Steve", "x" * 501), ("Steve", "\n"), ("Steve", "a\nb")):
            with self.assertRaises(ValueError):
                self.client.command(player, text)
        self.assertEqual(self.received, [])

    def test_cancel_before_worker_starts_does_not_send_late_command(self):
        ticket = self.client.message_ticket()
        self.client.cancel_message()
        with self.assertRaisesRegex(ApiError, "开始前取消"):
            self.client.command("Steve", "采集木头", ticket=ticket)
        self.assertEqual(self.received, [])


class PersonaFileTests(unittest.TestCase):
    def test_default_custom_override_and_invalid_fallback(self):
        from app.persona import DEFAULT_PERSONA_PROMPT, load_persona_prompt
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"PERSONA_PROMPT_FILE": ""}):
            root = Path(directory)
            self.assertEqual(load_persona_prompt(root), DEFAULT_PERSONA_PROMPT)
            (root / "style.txt").write_text("你是说话简洁的伙伴。", encoding="utf-8")
            (root / ".env").write_text("PERSONA_PROMPT_FILE=style.txt\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                self.assertEqual(load_persona_prompt(root), "你是说话简洁的伙伴。")
            with patch.dict(os.environ, {"PERSONA_PROMPT_FILE": str(root / "style.txt")}):
                self.assertEqual(load_persona_prompt(root), "你是说话简洁的伙伴。")
                for text in ("", "x" * 12001, "bad\x00style"):
                    (root / "style.txt").write_text(text, encoding="utf-8")
                    with self.assertLogs("minemate.persona", level="WARNING") as logs:
                        self.assertEqual(load_persona_prompt(root), DEFAULT_PERSONA_PROMPT)
                    self.assertNotIn(str(root), str(logs.output))


class LauncherUiTests(unittest.TestCase):
    def test_hidden_window_configuration_persona_and_controls(self):
        import tkinter as tk
        from launcher_ui import Launcher
        prepare_tk(PROJECT)
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk不可用：{type(error).__name__}")
        # 等测试函数释放 app 等局部引用后，在创建 Tk 的线程回收循环引用。
        # 否则后续 HTTP 工作线程可能恰好触发 Tk 变量的析构。
        self.addCleanup(gc.collect)
        root.withdraw()
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            for name in ("agent", "minecraft-bot"):
                (project / name).mkdir()
                (project / name / ".env.example").write_text((PROJECT / name / ".env.example").read_text(encoding="utf-8"), encoding="utf-8")
            (project / "agent/app").mkdir()
            (project / "agent/app/persona.py").write_text((PROJECT / "agent/app/persona.py").read_text(encoding="utf-8"), encoding="utf-8")
            app = Launcher(root=root, project=project)
            try:
                root.update()
                self.assertEqual(app.tabs.index("end"), 3)
                self.assertIn("PERSONA_PROMPT_FILE", app.fields["Python"])
                app.fields["Node"]["MC_PORT"].set("25565")
                self.assertTrue(app.save_configuration(notify=False))
                self.assertFalse(app.dirty())
                app.persona.delete("1.0", "end")
                app.persona.insert("1.0", "安静可靠的伙伴。")
                with patch("launcher_ui.messagebox.showinfo"):
                    app.save_persona()
                self.assertEqual((project / "data/launcher-persona.txt").read_text(encoding="utf-8"), "安静可靠的伙伴。")
                self.assertEqual(app.envs["Python"].values["PERSONA_PROMPT_FILE"], "../data/launcher-persona.txt")
                app.player.set("Steve")
                app.command.set("查询背包")
                with patch.object(app, "request", return_value=True) as request:
                    app.send_command()
                    self.assertTrue(app.command_pending)
                    self.assertTrue(request.call_args.kwargs["command"])
                app.clear_logs()
                self.assertEqual(set(app.views), {"Node", "Python", "Console"})
            finally:
                root.after_cancel(app.timer)
                root.destroy()
                app.lifecycle.shutdown(wait=True)
                app.network.shutdown(wait=True)
