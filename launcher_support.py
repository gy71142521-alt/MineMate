"""启动器的配置和受限 HTTP 控制；不导入游戏服务，不执行 Shell 指令。"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import tempfile
import threading
import sys
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from dotenv import dotenv_values, set_key


SECRET_NAME = re.compile(r"(?:^|_)(?:key|secret|password|token|authorization)(?:$|_)", re.I)
PLAYER = re.compile(r"[A-Za-z0-9_]{3,16}\Z")
MAX_PERSONA_CHARS = 12000


def prepare_tk(project: Path) -> None:
    """部分 Windows Python 将 Tcl/Tk 资源打包为 zip；仅在缺少目录时展开自带资源。"""
    if os.name != "nt":
        return
    bundled = Path(sys.base_prefix) / "tcl"
    for prefix, variable, library in (("libtcl", "TCL_LIBRARY", "tcl_library"),
                                      ("libtk", "TK_LIBRARY", "tk_library")):
        if os.environ.get(variable) or any(bundled.glob("tcl*/init.tcl" if prefix == "libtcl" else "tk*/tk.tcl")):
            continue
        archives = sorted(bundled.glob(prefix + "*.zip"))
        if not archives:
            continue
        archive = archives[-1]
        target = project / "data/launcher-tk" / archive.stem
        marker = target / library / ("init.tcl" if prefix == "libtcl" else "tk.tcl")
        if not marker.exists():
            with zipfile.ZipFile(archive) as resources:
                # 只解压本地 Python 安装自带资源，拒绝越界路径。
                for member in resources.infolist():
                    resolved = (target / member.filename).resolve()
                    if not resolved.is_relative_to(target.resolve()):
                        raise ValueError("Python 自带 Tk 资源路径无效。")
                resources.extractall(target)
        if marker.exists():
            os.environ[variable] = str(target / library)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".minemate-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class EnvFile:
    """保留注释和未知配置；保存前检查是否被编辑器改动。"""
    def __init__(self, directory: Path):
        self.path = directory / ".env"
        self.template = directory / ".env.example"
        self.reload()

    def reload(self) -> None:
        template = self.template.read_text(encoding="utf-8-sig")
        self.original = self.path.read_text(encoding="utf-8-sig") if self.path.exists() else None
        defaults = dotenv_values(stream=io.StringIO(template), interpolate=False)
        actual = dotenv_values(stream=io.StringIO(self.original or ""), interpolate=False)
        # 从启动器启动时，文件显式值优先于继承环境；其余保持环境/模板回退。
        self.values = {key: str(actual.get(key, os.environ.get(key, value)) or "")
                       for key, value in {**defaults, **actual}.items()}
        self.hints: dict[str, str] = {}
        comments: list[str] = []
        for line in template.splitlines():
            if line.startswith("#"):
                comments.append(line.lstrip("# "))
            elif match := re.match(r"([A-Za-z_][A-Za-z0-9_]*)=", line):
                self.hints[match[1]] = "\n".join(comments) or "修改后保存，并重启服务生效。"
                comments.clear()
            elif not line.strip():
                comments.clear()

    def save(self, values: dict[str, str]) -> None:
        current = self.path.read_text(encoding="utf-8-sig") if self.path.exists() else None
        if current != self.original:
            raise ValueError("配置文件已被其它程序修改，请重新加载后再编辑。")
        for key, value in values.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or any(c in value for c in "\x00\r\n"):
                raise ValueError("环境变量必须使用合法名称和单行值。")
        # 使用现有 dotenv 的转义规则处理引号、反斜线和 #，不手写不完整解析器。
        fd, temporary = tempfile.mkstemp(prefix=".env.launcher-", dir=self.path.parent)
        os.close(fd)
        try:
            Path(temporary).write_text(current if current is not None else self.template.read_text(encoding="utf-8-sig"), encoding="utf-8")
            for key, value in values.items():
                set_key(temporary, key, value, quote_mode="always")
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        self.reload()


def validate_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError("API 地址或端口无效。") from None
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or any(ord(c) <= 32 for c in value)):
        raise ValueError("API 地址应为 http(s)://主机:端口，不能包含凭据、查询或片段。")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("API 端口须在 1～65535 之间。")
    return value.rstrip("/")


def listening_url(host: str, port: str) -> str:
    if host in ("0.0.0.0", "::", "[::]"):
        host = "127.0.0.1"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return validate_url(f"http://{host}:{port}")


def api_addresses(node: dict[str, str], agent: dict[str, str]) -> dict[str, str]:
    return {"Node": listening_url(node.get("HTTP_HOST", "127.0.0.1"), node.get("HTTP_PORT", "3000")),
            "Python": listening_url(agent.get("AGENT_HOST", "127.0.0.1"), agent.get("AGENT_PORT", "8000"))}


def configuration_warnings(node: dict[str, str], agent: dict[str, str]) -> list[str]:
    addresses = api_addresses(node, agent)
    warnings = []
    if node.get("AGENT_API_URL", "").rstrip("/") != addresses["Python"]:
        warnings.append("Node 的 AGENT_API_URL 与 Python 本机访问地址不同，请核对。")
    if agent.get("NODE_API_URL", "").rstrip("/") != addresses["Node"]:
        warnings.append("Python 的 NODE_API_URL 与 Node 本机访问地址不同，请核对。")
    try:
        if float(node.get("AGENT_TIMEOUT_MS", "150000")) < float(agent.get("TASK_TIMEOUT", "120")) * 1000:
            warnings.append("AGENT_TIMEOUT_MS 小于 TASK_TIMEOUT，长任务可能被提前取消。")
    except ValueError:
        warnings.append("请检查任务超时配置是否为数字。")
    return warnings


class Redactor:
    def __init__(self, *values: dict[str, str]):
        self.secrets = sorted({value for mapping in values for key, value in mapping.items()
                               if SECRET_NAME.search(key) and value}, key=len, reverse=True)

    def text(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "[已隐藏]")
        text = re.sub(r"(?i)(Bearer\s+)\S+", r"\1[已隐藏]", text)
        text = re.sub(r"(?i)([\w]*(?:api_key|password|access_token|refresh_token|secret)[\w]*[\"']?\s*[:=]\s*)[^\s,}]+", r"\1[已隐藏]", text)
        return text

    def data(self, value):
        if isinstance(value, dict):
            return {key: "[已隐藏]" if SECRET_NAME.search(key) else self.data(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.data(item) for item in value]
        return self.text(value) if isinstance(value, str) else value


class StreamRedactor:
    """保留可能被跨读取拆开的密钥前缀，其余输出立即流动。"""
    def __init__(self, redactor: Redactor):
        self.redactor, self.pending = redactor, ""

    def feed(self, text: str, *, final: bool = False) -> str:
        value = self.pending + text
        # 先替换完整密钥，再保留尚未完整到达的前缀。
        for secret in self.redactor.secrets:
            value = value.replace(secret, "[已隐藏]")
        keep = 0
        if not final:
            for secret in self.redactor.secrets:
                for length in range(1, min(len(secret), len(value) + 1)):
                    if value.endswith(secret[:length]):
                        keep = max(keep, length)
        self.pending = value[-keep:] if keep else ""
        return self.redactor.text(value[:-keep] if keep else value)


class ApiError(RuntimeError):
    pass


class AdminClient:
    """只调用列出的 API，不跟随重定向、不读取系统 HTTP 代理。"""
    def __init__(self, addresses: dict[str, str]):
        self.addresses = {key: validate_url(value) for key, value in addresses.items()}
        self._lock = threading.Lock()
        self._message: tuple[asyncio.AbstractEventLoop, asyncio.Task] | None = None
        self._epoch = 0

    def message_ticket(self) -> int:
        with self._lock:
            return self._epoch

    def request(self, service: str, method: str, path: str, payload: dict | None = None,
                *, timeout: float = 8, message: bool = False, ticket: int | None = None) -> dict:
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("接口路径无效。")
        try:
            return asyncio.run(self._request(service, method, path, payload, timeout, message, ticket))
        except asyncio.CancelledError:
            raise ApiError("已取消本窗口的任务请求，请核对停止结果。") from None
        except httpx.TimeoutException:
            raise ApiError("请求超时；长任务可能已被取消，请核对日志和真实游戏状态。") from None
        except httpx.HTTPError:
            raise ApiError("服务连接失败，请检查服务地址与日志。") from None

    async def _request(self, service, method, path, payload, timeout, message, ticket):
        task = asyncio.current_task()
        if message:
            with self._lock:
                if ticket is not None and ticket != self._epoch:
                    raise ApiError("该指令已在开始前取消。")
                if self._message is not None:
                    raise ApiError("上一条任务仍在处理中，请使用插话或停止动作。")
                self._message = (asyncio.get_running_loop(), task)
        try:
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                         timeout=httpx.Timeout(timeout, connect=min(timeout, 5))) as client:
                async with client.stream(method, self.addresses[service] + path, json=payload) as response:
                    raw = bytearray()
                    async for chunk in response.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 1024 * 1024:
                            raise ApiError("接口返回数据过大，已停止读取。")
                    try:
                        result = json.loads(raw)
                    except (ValueError, UnicodeError):
                        raise ApiError(f"HTTP {response.status_code}：接口未返回有效 JSON。") from None
                    if (not isinstance(result, dict) or type(result.get("success")) is not bool
                            or "data" not in result or "error" not in result):
                        raise ApiError(f"HTTP {response.status_code}：接口响应格式不符合约定。")
                    return {"http_status": response.status_code, **result}
        finally:
            if message:
                with self._lock:
                    if self._message is not None and self._message[1] is task:
                        self._message = None

    def cancel_message(self) -> None:
        with self._lock:
            self._epoch += 1
            if self._message is not None:
                loop, task = self._message
                try:
                    loop.call_soon_threadsafe(task.cancel)
                except RuntimeError:
                    pass

    @staticmethod
    def player(value: str) -> str:
        if not PLAYER.fullmatch(value):
            raise ValueError("玩家名须为 3～16 位英文、数字或下划线。")
        return value

    def command(self, player: str, text: str, *, steer: bool = False, timeout: float = 150, ticket: int | None = None) -> dict:
        self.player(player)
        if not text.strip() or len(text) > 500 or any(ord(c) < 32 for c in text):
            raise ValueError("指令应为 1～500 字的单行文本。")
        return self.request("Python", "POST", "/api/agent/steer" if steer else "/api/agent/message",
                            {"player": player, "message": text.strip()}, timeout=8 if steer else timeout,
                            message=not steer, ticket=ticket)

    def stop(self, player: str) -> dict:
        self.player(player)
        self.cancel_message()
        # 直接调用 Node，Python 不可用时仍能请求停止；沿用原停止与撤销合同。
        return self.request("Node", "POST", "/api/movement/stop", {"username": player})

    def memory(self, player: str, *, reset: bool = False) -> dict:
        self.player(player)
        return self.request("Python", "POST" if reset else "GET",
                            f"/api/agent/memory/{player}" + ("/reset" if reset else ""))
