# -*- coding: utf-8 -*-
"""确保 A 侧联调有一个可用的 MIDAS MAPI 客户端。

优先复用已经连接 API 的 MIDAS。若当前 MIDAS 没连接，则生成一个临时
MAPI Key，启动一个新的 MIDAS API 实例并把 Key 交给本次会话使用；原来
打开着的 MIDAS 窗口不会被关闭或覆盖。这样用户只需要上传基础 .mcb。
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

import requests

from .config import MapiConfig, load_config
from .mapi_client import ClientAbsent, MapiClient, MapiError
from .mapi_model import HttpMapiGateway, read_api_model

try:
    import winreg
except ImportError:  # pragma: no cover - 本界面只在 Windows 运行
    winreg = None  # type: ignore[assignment]

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOG_PATH = PROJECT_ROOT / "runs" / "logs" / "midas_session.log"
REGISTRY_ROOT = r"Software\MIDAS"
DEFAULT_CONNECTION_PATH = r"Software\MIDAS\CVLwNX_CH\CONNECTION"
AUTH_VERIFY_URL = "https://moa-engineers.midasit.com/mapikey/verify"
AUTH_NEW_KEY_URL = "https://moa-engineers.midasit.com/openws/civil"
CONNECTION_TIMEOUT_S = 90.0

_LOGGER = logging.getLogger("midas_opt.midas_session")
_LOGGER.propagate = False
_LOG_LOCK = threading.Lock()
_LOG_CONFIGURED = False
_INSTANCE_LAUNCH_LOCK = threading.Lock()


class MidasStartupError(RuntimeError):
    """自动启动或连接 MIDAS 失败。"""


def log_event(message: str) -> None:
    """把联调启动/连接信息追加到 runs/logs/midas_session.log。"""
    global _LOG_CONFIGURED
    with _LOG_LOCK:
        if not _LOG_CONFIGURED:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
            handler.setFormatter(logging.Formatter(
                "%(asctime)s | %(levelname)s | %(message)s"
            ))
            _LOGGER.addHandler(handler)
            _LOGGER.setLevel(logging.INFO)
            _LOG_CONFIGURED = True
        _LOGGER.info(message)


def _connection_paths() -> list[tuple[str, str, int, int]]:
    """返回 HKCU 下所有 CVLwNX 连接配置：(路径, Key, STARTUP, TYPE)。"""
    if winreg is None:
        return []
    found: list[tuple[str, str, int, int]] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_ROOT) as root:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                if not name.upper().startswith("CVLW"):
                    continue
                path = rf"{REGISTRY_ROOT}\{name}\CONNECTION"
                try:
                    with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ
                    ) as connection:
                        key = str(winreg.QueryValueEx(connection, "Key")[0])
                        try:
                            startup = int(winreg.QueryValueEx(connection, "STARTUP")[0])
                        except OSError:
                            startup = 0
                        try:
                            connection_type = int(
                                winreg.QueryValueEx(connection, "TYPE")[0]
                            )
                        except OSError:
                            connection_type = 0
                        found.append((path, key, startup, connection_type))
                except OSError:
                    continue
    except OSError:
        pass
    return found


def _find_connection_path(current_key: str) -> tuple[str, int, int]:
    """找到当前 Key 对应的注册表路径，或可用的 CVLwNX 路径。"""
    paths = _connection_paths()
    for path, key, startup, connection_type in paths:
        if key == current_key:
            return path, startup, connection_type
    for path, _key, startup, connection_type in paths:
        if path == DEFAULT_CONNECTION_PATH:
            return path, startup, connection_type
    if winreg is not None:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, DEFAULT_CONNECTION_PATH, 0, winreg.KEY_READ
            ):
                return DEFAULT_CONNECTION_PATH, 0, 0
        except OSError:
            pass
    raise MidasStartupError("找不到 MIDAS 的 MAPI 连接注册表配置")


def _write_connection(
    path: str,
    *,
    key: str | None = None,
    startup: int | None = None,
    connection_type: int | None = None,
) -> None:
    if winreg is None:
        raise MidasStartupError("当前不是 Windows，无法启动 MIDAS")
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE
        ) as connection:
            if key is not None:
                winreg.SetValueEx(connection, "Key", 0, winreg.REG_SZ, key)
            if startup is not None:
                winreg.SetValueEx(connection, "STARTUP", 0, winreg.REG_DWORD, startup)
            if connection_type is not None:
                winreg.SetValueEx(connection, "TYPE", 0, winreg.REG_DWORD, connection_type)
    except PermissionError as exc:
        raise MidasStartupError(
            "没有权限修改 MIDAS 的 MAPI 连接注册表，无法自动启动专用 MIDAS 实例。"
            "请在当前 Windows 用户会话中直接运行联调界面后重试。"
        ) from exc
    except OSError as exc:
        raise MidasStartupError(f"修改 MIDAS MAPI 注册表失败：{exc}") from exc


def _find_midas_exe() -> Path:
    configured = os.environ.get("MIDAS_EXE", "").strip()
    if configured:
        path = Path(configured)
        if path.is_file():
            return path
        raise MidasStartupError(f"MIDAS_EXE 指向的文件不存在：{path}")

    if winreg is not None:
        for command_path in (
            r"MIDAS/CivilNX.Document\shell\open\command",
            r"MIDAS\CivilNX.Document\shell\open\command",
        ):
            try:
                command = str(
                    winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, command_path)
                ).strip()
            except OSError:
                continue
            match = re.match(r'^\s*"([^"]+?\.exe)"', command, re.IGNORECASE)
            if not match:
                match = re.match(r"^\s*(.+?\.exe)(?:\s|$)", command, re.IGNORECASE)
            if match:
                path = Path(match.group(1))
                if path.is_file():
                    return path

    raise MidasStartupError(
        "找不到 MIDAS Civil NX 可执行文件；请确认已安装，或设置 MIDAS_EXE。"
    )


def _create_new_key(current_key: str, *, timeout_s: float = 30.0) -> str:
    """用当前 MAPI Key 的用户身份申请一个供新实例使用的临时 Key。"""
    session = requests.Session()
    try:
        response = session.get(
            AUTH_VERIFY_URL,
            headers={"MAPI-Key": current_key},
            timeout=timeout_s,
        )
        response.raise_for_status()
        payload = response.json()
        if not payload.get("keyVerified", True) or not payload.get("user"):
            raise MidasStartupError("当前 MAPI Key 校验失败，无法申请新的实例 Key")
        user = str(payload["user"])

        response = session.post(
            AUTH_NEW_KEY_URL,
            json={"user": user},
            timeout=timeout_s,
        )
        response.raise_for_status()
        new_key = str(response.json().get("key") or "")
        if not new_key:
            raise MidasStartupError("MAPI 没有返回新的实例 Key")
        return new_key
    except requests.RequestException as exc:
        raise MidasStartupError(f"申请 MIDAS 实例 Key 失败：{exc}") from exc


class MidasSession:
    """维护当前 GUI 使用的 MAPI 连接，必要时自行启动专用 MIDAS 实例。"""

    def __init__(
        self,
        *,
        config_loader: Callable[[], MapiConfig] = load_config,
        client_factory: Callable[[MapiConfig], MapiClient] = MapiClient,
    ) -> None:
        self._config_loader = config_loader
        self._client_factory = client_factory
        self._lock = threading.Lock()
        self._config: MapiConfig | None = None
        self._process: subprocess.Popen | None = None

    # -- public API ---------------------------------------------------------
    def ensure_connected(self, timeout_s: float = CONNECTION_TIMEOUT_S) -> MapiConfig:
        with self._lock:
            return self._ensure_connected_locked(timeout_s)

    def launch_dedicated(self, timeout_s: float = CONNECTION_TIMEOUT_S) -> MapiConfig:
        """无论当前已有连接，都启动一个使用独立 MAPI Key 的专用实例。"""
        with self._lock:
            current = self._config_loader()
            config = self._launch_new_instance(current, timeout_s)
            self._config = config
            log_event("已启动独立的 MIDAS 会话实例")
            return config

    def prepare_model(
        self,
        model_path: str | Path,
        timeout_s: float = CONNECTION_TIMEOUT_S,
    ) -> MapiConfig:
        """确保有 API 实例，并打开模型、验证节点/单元可完整读回。"""
        path = Path(model_path).expanduser().resolve()
        with self._lock:
            config = self._ensure_connected_locked(timeout_s)
            client = self._client_factory(config)
            clean_dir = Path(tempfile.mkdtemp(prefix="midas_prepare_"))
            clean_path = clean_dir / path.name
            shutil.copy2(path, clean_path)
            log_event(f"打开基础模型干净副本：{clean_path}")
            read_api_model(HttpMapiGateway(client), str(clean_path))
            log_event(f"基础模型干净副本已打开：{clean_path.name}")
            return config

    def shutdown(self) -> None:
        """关闭由本会话启动的专用 MIDAS 实例；不会动外部已有实例。"""
        with self._lock:
            process = self._process
            self._process = None
            self._config = None
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                log_event(f"已关闭专用 MIDAS 实例（PID {process.pid}）")

    # -- internal -----------------------------------------------------------
    @property
    def pid(self) -> int | None:
        """本会话启动的专用实例 PID；未启动或使用外部实例时为 None。"""
        process = self._process
        if process is None:
            return None
        value = getattr(process, "pid", None)
        return int(value) if value is not None else None

    def _is_connected(self, config: MapiConfig) -> bool:
        try:
            self._client_factory(config).call("Get", "/config/ver", {})
            return True
        except ClientAbsent:
            return False
        except MapiError as exc:
            raise MidasStartupError(f"查询 MIDAS API 连接失败：{exc}") from exc

    def _ensure_connected_locked(self, timeout_s: float) -> MapiConfig:
        if self._config is not None:
            if self._is_connected(self._config):
                return self._config
            log_event("当前专用 MIDAS 会话已断开，重新准备连接")
            self._config = None

        current = self._config_loader()
        if self._is_connected(current):
            self._config = current
            log_event("复用已连接的 MIDAS 实例")
            return current

        log_event("未发现已连接的 MIDAS 客户端，启动专用 API 实例")
        config = self._launch_new_instance(current, timeout_s)
        self._config = config
        log_event("专用 MIDAS 实例已连接，后续使用新的会话 Key")
        return config

    def _launch_new_instance(
        self, current: MapiConfig, timeout_s: float,
    ) -> MapiConfig:
        with _INSTANCE_LAUNCH_LOCK:
            return self._launch_new_instance_locked(current, timeout_s)

    def _launch_new_instance_locked(
        self, current: MapiConfig, timeout_s: float,
    ) -> MapiConfig:
        new_key = _create_new_key(current.key)
        connection_path, old_startup, old_type = _find_connection_path(current.key)
        old_key = current.key
        for path, key, startup, connection_type in _connection_paths():
            if path == connection_path:
                old_key = key
                break
        executable = _find_midas_exe()
        process: subprocess.Popen | None = None
        attempted_write = False
        try:
            attempted_write = True
            _write_connection(
                connection_path, key=new_key, startup=1, connection_type=1,
            )
            log_event(f"启动专用 MIDAS：{executable}")
            process = subprocess.Popen([str(executable)])
            new_config = replace(current, key=new_key)
            deadline = time.monotonic() + float(timeout_s)
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise MidasStartupError(
                        f"MIDAS 启动后退出（退出码 {process.returncode}），"
                        "未建立 API 连接"
                    )
                if self._is_connected(new_config):
                    self._process = process
                    log_event(
                        f"专用 MIDAS 已连接（PID {process.pid}）"
                    )
                    return new_config
                time.sleep(1.0)
            raise MidasStartupError(
                f"等待 MIDAS 建立 API 连接超时（{timeout_s:.0f} 秒）；"
                "请确认本机 MIDAS 未弹出版权/登录/保存对话框"
            )
        except MidasStartupError:
            if process is not None and process.poll() is None:
                process.terminate()
            raise
        finally:
            if attempted_write:
                try:
                    _write_connection(
                        connection_path,
                        key=old_key,
                        startup=old_startup,
                        connection_type=old_type,
                    )
                except MidasStartupError as exc:
                    log_event(f"恢复 MIDAS 注册表失败：{exc}")


_SESSION: MidasSession | None = None
_SESSION_LOCK = threading.Lock()


def get_midas_session() -> MidasSession:
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            _SESSION = MidasSession()
        return _SESSION


__all__ = [
    "CONNECTION_TIMEOUT_S",
    "LOG_PATH",
    "MidasSession",
    "MidasStartupError",
    "get_midas_session",
    "log_event",
]
