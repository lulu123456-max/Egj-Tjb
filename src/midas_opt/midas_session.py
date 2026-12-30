# -*- coding: utf-8 -*-
"""确保 A 侧联调有一个可用的 MIDAS MAPI 客户端。

优先复用已经连接 API 的 MIDAS。若当前 MIDAS 没连接，则生成一个临时
MAPI Key，启动一个新的 MIDAS API 实例并把 Key 交给本次会话使用；原来
打开着的 MIDAS 窗口不会被关闭或覆盖。基础 .mcb 由联调界面从 MIDAS
当前活动窗口读取。

由本程序启动的准备实例会记录归属；旧进程异常退出后，下一次准备模型时
只清理已完成归属校验的孤儿实例，不会关闭用户手动打开的 MIDAS。
"""
from __future__ import annotations

import atexit
import json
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

import psutil
import requests

from ._runtime import runtime_paths
from .config import MapiConfig, load_config
from .mapi_client import ClientAbsent, MapiClient, MapiError
from .mapi_model import HttpMapiGateway, read_api_model

try:
    import winreg
except ImportError:  # pragma: no cover - 本界面只在 Windows 运行
    winreg = None  # type: ignore[assignment]

# 可写数据根目录（frozen 下为 exe 同级 data/），日志与实例归属记录都落在这里
PROJECT_ROOT = runtime_paths.data_dir()
LOG_PATH = runtime_paths.logs_dir() / "midas_session.log"
REGISTRY_ROOT = r"Software\MIDAS"
DEFAULT_CONNECTION_PATH = r"Software\MIDAS\CVLwNX_CH\CONNECTION"
AUTH_VERIFY_URL = "https://moa-engineers.midasit.com/mapikey/verify"
AUTH_NEW_KEY_URL = "https://moa-engineers.midasit.com/openws/civil"
CONNECTION_TIMEOUT_S = 90.0
OWNED_INSTANCES_PATH = runtime_paths.logs_dir() / "midas_owned_instances.json"
MIDAS_PROCESS_NAMES = {"cvlw.exe", "cvl.exe", "cvlwnx.exe"}
PROCESS_MATCH_TOLERANCE_S = 2.0

_LOGGER = logging.getLogger("midas_opt.midas_session")
_LOGGER.propagate = False
_LOG_LOCK = threading.Lock()
_LOG_CONFIGURED = False
_INSTANCE_LAUNCH_LOCK = threading.Lock()
_OWNERSHIP_LOCK = threading.Lock()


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


def _load_owned_instances(path: Path) -> list[dict[str, object]]:
    """读取准备实例归属记录；损坏的文件按空记录处理。"""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except OSError as exc:
        log_event(f"读取准备 MIDAS 归属记录失败：{exc}")
        return []
    try:
        raw = json.loads(text)
    except ValueError as exc:
        log_event(f"准备 MIDAS 归属记录损坏，已忽略：{exc}")
        return []
    items = raw.get("instances") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        log_event("准备 MIDAS 归属记录格式异常，已忽略")
        return []
    return [item for item in items if isinstance(item, dict)]


def _save_owned_instances(
    path: Path, instances: list[dict[str, object]],
) -> None:
    """原子替换保存归属记录。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            temporary.write_text(
                json.dumps(
                    {"version": 1, "instances": instances},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink()
            except OSError:
                pass
    except OSError as exc:
        log_event(f"写入准备 MIDAS 归属记录失败：{exc}")


def _process_create_time(pid: int) -> float | None:
    try:
        return float(psutil.Process(pid).create_time())
    except psutil.Error:
        return None


def _owner_process_alive(record: dict[str, object]) -> bool | None:
    """返回归属者是否存活；None 表示无法确认，调用方应保守跳过。"""
    owner_pid = record.get("owner_pid")
    owner_created = record.get("owner_create_time")
    if not isinstance(owner_pid, int) or not isinstance(
        owner_created, (int, float)
    ):
        return None
    try:
        process = psutil.Process(owner_pid)
        if abs(process.create_time() - float(owner_created)) > PROCESS_MATCH_TOLERANCE_S:
            return False
        return True
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return None


def _owned_midas_process(record: dict[str, object]):
    """把归属记录对应到进程；进程身份不完全匹配时返回 None。"""
    midas_pid = record.get("midas_pid")
    midas_created = record.get("midas_create_time")
    if not isinstance(midas_pid, int) or not isinstance(
        midas_created, (int, float)
    ):
        return None
    try:
        process = psutil.Process(midas_pid)
        if process.name().lower() not in MIDAS_PROCESS_NAMES:
            return None
        if abs(process.create_time() - float(midas_created)) > PROCESS_MATCH_TOLERANCE_S:
            return None
        return process
    except psutil.Error:
        return None


def _terminate_owned_process(process, midas_pid: int) -> bool:
    try:
        if not process.is_running():
            return True
        process.terminate()
        try:
            process.wait(timeout=10)
        except psutil.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=10)
            except psutil.TimeoutExpired:
                log_event(
                    f"清理准备 MIDAS 实例超时（PID {midas_pid}），"
                    "保留归属记录待下次重试"
                )
                return False
        return True
    except psutil.NoSuchProcess:
        return True
    except psutil.Error as exc:
        log_event(f"清理准备 MIDAS 实例失败（PID {midas_pid}）：{exc}")
        return False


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


def find_midas_exe() -> Path:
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


# 兼容原有内部调用名。
_find_midas_exe = find_midas_exe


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
        ownership_path: str | Path | None = None,
    ) -> None:
        self._config_loader = config_loader
        self._client_factory = client_factory
        self._lock = threading.Lock()
        self._config: MapiConfig | None = None
        self._process: subprocess.Popen | None = None
        self._ownership_path = (
            Path(ownership_path) if ownership_path is not None else None
        )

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
            self._config = None
            self._shutdown_owned_process_locked()
            self._cleanup_orphaned_owned_instances_locked()

    def close_dedicated_instance(self) -> None:
        """只关闭本会话启动的专用实例，不清理同进程其他 worker 的实例。"""
        with self._lock:
            self._config = None
            self._shutdown_owned_process_locked()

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

    def _wait_for_instance_connection(
        self,
        process: subprocess.Popen,
        config: MapiConfig,
        timeout_s: float,
    ) -> None:
        """等待专用实例连上；云端短暂 5xx/网络错误不立即判为启动失败。"""

        deadline = time.monotonic() + float(timeout_s)
        transient_logged = False
        transient_seen = False
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise MidasStartupError(
                    f"MIDAS 启动后退出（退出码 {process.returncode}），"
                    "未建立 API 连接"
                )
            try:
                if self._is_connected(config):
                    return
            except MidasStartupError as exc:
                cause = exc.__cause__
                if not getattr(cause, "retryable", False):
                    raise
                transient_seen = True
                if not transient_logged:
                    status = getattr(cause, "status", -1)
                    reason = (
                        f"HTTP {status}"
                        if isinstance(status, int) and status > 0
                        else str(cause)[:160]
                    )
                    log_event(
                        f"专用 MIDAS API 暂时不可用（{reason}），"
                        "继续等待连接..."
                    )
                    transient_logged = True
            time.sleep(1.0)
        suffix = "；等待期间 MAPI 服务曾暂时不可用" if transient_seen else ""
        raise MidasStartupError(
            f"等待 MIDAS 建立 API 连接超时（{timeout_s:.0f} 秒）{suffix}；"
            "请确认本机 MIDAS 未弹出版权/登录/保存对话框"
        )

    def _shutdown_owned_process_locked(self) -> None:
        process = self._process
        if process is None:
            return
        pid = getattr(process, "pid", None)
        was_running = process.poll() is None
        closed = True
        if was_running:
            try:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        closed = False
                        log_event(f"关闭专用 MIDAS 实例超时（PID {pid}）")
            except OSError as exc:
                closed = False
                log_event(f"关闭专用 MIDAS 实例失败（PID {pid}）：{exc}")
        self._process = None
        if isinstance(pid, int):
            if closed:
                self._forget_owned_process_locked(pid)
            else:
                log_event("保留准备 MIDAS 归属记录，供下次清理")
        if was_running and closed:
            log_event(f"已关闭专用 MIDAS 实例（PID {pid}）")

    def _record_owned_process_locked(self, process: subprocess.Popen) -> None:
        if self._ownership_path is None:
            return
        midas_pid = getattr(process, "pid", None)
        if not isinstance(midas_pid, int):
            return
        owner_created = _process_create_time(os.getpid())
        midas_created = _process_create_time(midas_pid)
        if owner_created is None or midas_created is None:
            log_event("无法校验准备 MIDAS 进程身份，跳过归属登记")
            return
        with _OWNERSHIP_LOCK:
            records = _load_owned_instances(self._ownership_path)
            records = [
                record for record in records
                if record.get("midas_pid") != midas_pid
            ]
            records.append({
                "owner_pid": os.getpid(),
                "owner_create_time": owner_created,
                "midas_pid": midas_pid,
                "midas_create_time": midas_created,
            })
            _save_owned_instances(self._ownership_path, records)

    def _forget_owned_process_locked(self, midas_pid: int) -> None:
        if self._ownership_path is None:
            return
        with _OWNERSHIP_LOCK:
            records = _load_owned_instances(self._ownership_path)
            kept = [
                record for record in records
                if record.get("midas_pid") != midas_pid
            ]
            if len(kept) != len(records):
                _save_owned_instances(self._ownership_path, kept)

    def _cleanup_orphaned_owned_instances_locked(self) -> None:
        if self._ownership_path is None:
            return
        active_pid: int | None = None
        if self._process is not None and self._process.poll() is None:
            value = getattr(self._process, "pid", None)
            if isinstance(value, int):
                active_pid = value
        with _OWNERSHIP_LOCK:
            records = _load_owned_instances(self._ownership_path)
            kept: list[dict[str, object]] = []
            changed = False
            for record in records:
                owner_pid = record.get("owner_pid")
                midas_pid = record.get("midas_pid")
                if not isinstance(owner_pid, int) or not isinstance(midas_pid, int):
                    changed = True
                    continue
                if owner_pid == os.getpid():
                    if active_pid is not None and midas_pid == active_pid:
                        kept.append(record)
                        continue
                else:
                    owner_alive = _owner_process_alive(record)
                    if owner_alive is not False:
                        kept.append(record)
                        continue
                process = _owned_midas_process(record)
                if process is None:
                    changed = True
                    continue
                if not _terminate_owned_process(process, midas_pid):
                    kept.append(record)
                    continue
                changed = True
                log_event(f"已清理失去所有者的准备 MIDAS 实例（PID {midas_pid}）")
            if changed:
                _save_owned_instances(self._ownership_path, kept)

    def _ensure_connected_locked(self, timeout_s: float) -> MapiConfig:
        self._cleanup_orphaned_owned_instances_locked()
        if self._process is not None and self._config is None:
            self._shutdown_owned_process_locked()
        if self._config is not None:
            if self._is_connected(self._config):
                return self._config
            log_event("当前专用 MIDAS 会话已断开，重新准备连接")
            self._config = None
            self._shutdown_owned_process_locked()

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
        executable = find_midas_exe()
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
            self._wait_for_instance_connection(process, new_config, timeout_s)
            self._process = process
            log_event(
                f"专用 MIDAS 已连接（PID {process.pid}）"
            )
            self._record_owned_process_locked(process)
            return new_config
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


def _shutdown_shared_session() -> None:
    session = _SESSION
    if session is None:
        return
    try:
        session.shutdown()
    except Exception as exc:  # noqa: BLE001 - 进程退出钩子不能再次抛错
        try:
            log_event(f"退出时关闭准备 MIDAS 失败：{exc}")
        except Exception:
            pass


def get_midas_session() -> MidasSession:
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            _SESSION = MidasSession(ownership_path=OWNED_INSTANCES_PATH)
            atexit.register(_shutdown_shared_session)
        return _SESSION


__all__ = [
    "CONNECTION_TIMEOUT_S",
    "LOG_PATH",
    "OWNED_INSTANCES_PATH",
    "MidasSession",
    "MidasStartupError",
    "find_midas_exe",
    "get_midas_session",
    "log_event",
]
