"""本机测试启动器：保留可独立测试的子进程管理入口。"""
from __future__ import annotations

import codecs
import os
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


ROOT = Path(__file__).resolve().parent
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


@dataclass(frozen=True)
class Service:
    name: str
    command: tuple[str, ...]
    directory: Path
    environment: dict[str, str] | None = None


def service_commands(root: Path = ROOT) -> list[Service]:
    """固定启动入口，避免经过 npm/cmd 产生难以管理的中间服务进程。"""
    relative = Path(".venv") / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    python = root / "agent" / relative
    if not python.is_file():
        python = root / relative
    node = shutil.which("node")
    if not python.is_file():
        raise RuntimeError("缺少 agent/.venv 或根目录 .venv，请先按 README 创建 Python 环境并安装依赖。")
    if not node:
        raise RuntimeError("未找到 Node.js，请确认已安装并加入 PATH。")
    if not (root / "minecraft-bot/node_modules/mineflayer").is_dir():
        raise RuntimeError("缺少 Node 依赖，请先在 minecraft-bot 目录执行 npm.cmd install。")
    return [
        Service("Python", (str(python), "-u", "-m", "app.main"), root / "agent"),
        Service("Node", (node, "src/index.js"), root / "minecraft-bot"),
    ]


def node24() -> str:
    """在生命周期线程中检查 PATH，避免阻塞 Tk。"""
    seen = set()
    failure = "版本不匹配"
    for directory in os.get_exec_path():
        if not os.path.isabs(directory):
            continue
        binary = shutil.which("node", path=directory)
        if not binary or os.path.realpath(binary) in seen:
            continue
        seen.add(os.path.realpath(binary))
        try:
            version = subprocess.run([binary, "--version"], capture_output=True, timeout=2,
                                     creationflags=NO_WINDOW, check=True).stdout.strip()
            if version.startswith(b"v24."):
                return binary
        except (OSError, subprocess.SubprocessError) as error:
            failure = type(error).__name__
        if len(seen) >= 8:
            break
    raise RuntimeError(f"PATH 中未找到可运行的 Node.js 24（{failure}），请检查安装路径。")


class Processes:
    def __init__(self, log: Callable[[str, str], None]):
        self.log = log
        self._lock = threading.RLock()
        self._operations = threading.RLock()
        self._children: dict[str, subprocess.Popen] = {}

    def snapshot(self) -> dict[str, int | None]:
        with self._lock:
            return {name: process.poll() for name, process in self._children.items()}

    def start(self, services: list[Service]) -> None:
        with self._operations:
            if any(code is None for code in self.snapshot().values()):
                raise RuntimeError("已有服务运行，请先停止全部再重新启动。")
            with self._lock:
                self._children.clear()
            if len({service.name for service in services}) != len(services):
                raise RuntimeError("启动配置存在重复服务名称。")
            env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
                   "PYTHONUTF8": "1", "NO_COLOR": "1", "FORCE_COLOR": "0"}
            try:
                node = node24() if any(s.command[1:] == ("src/index.js",) for s in services) else None
                for service in services:
                    command = (node, "src/index.js") if node and service.command[1:] == ("src/index.js",) else service.command
                    if command != service.command:
                        self.log(service.name, f"[启动器] 使用 Node.js 24：{node}\n")
                    process = subprocess.Popen(
                        command, cwd=service.directory, env={**env, **(service.environment or {})},
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        creationflags=NO_WINDOW,
                    )
                    with self._lock:
                        process._minemate_environment = {**env, **(service.environment or {})}
                        self._children[service.name] = process
                    self.log(service.name, f"[启动器] 已启动进程 PID={process.pid}，请查看下方服务日志。\n")
                    threading.Thread(target=self._read, args=(service.name, process), daemon=True).start()
            except OSError:
                self.stop()
                raise RuntimeError("无法启动服务，已停止本次创建的其它进程。请检查解释器、目录和权限。") from None

    def _read(self, name: str, process: subprocess.Popen) -> None:
        # 按字节增量读取：未换行的输出也实时展示，跨读取的中文不会被拆坏。
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        from launcher_support import Redactor, StreamRedactor
        # 环境里的真实密钥即使被子进程分段打印，也不应进入显示队列。
        service_env = getattr(process, "_minemate_environment", {})
        redactor = StreamRedactor(Redactor(service_env))
        try:
            assert process.stdout is not None
            with process.stdout:
                while chunk := os.read(process.stdout.fileno(), 4096):
                    self.log(name, redactor.feed(decoder.decode(chunk)))
                remaining = redactor.feed(decoder.decode(b"", final=True), final=True)
                if remaining:
                    self.log(name, remaining)
        except OSError:
            self.log(name, "\n[启动器] 日志读取中断。\n")
        finally:
            code = process.wait()
            self.log(name, f"\n[启动器] PID={process.pid} 已退出，退出码={code}。\n")

    def stop(self) -> None:
        with self._operations:
            # 只终止本实例持有的 Popen，不按端口或进程名杀其它终端的服务。
            with self._lock:
                children = list(reversed(self._children.items()))
            for name, process in children:
                if process.poll() is None:
                    self.log(name, "[启动器] 正在停止服务进程…\n")
                    try:
                        process.terminate()
                    except OSError:
                        if process.poll() is None:
                            self.log(name, "[启动器] 请求停止失败，正在检查退出状态。\n")
            for name, process in children:
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                        process.wait(timeout=3)
                    except (OSError, subprocess.TimeoutExpired):
                        self.log(name, "[启动器] 进程未能停止，请再次点击停止。\n")
            if any(process.poll() is None for _, process in children):
                raise RuntimeError("部分进程未能停止，请再次点击停止；窗口将保持打开。")


def main() -> None:
    from launcher_ui import Launcher
    Launcher().run()


if __name__ == "__main__":
    main()
