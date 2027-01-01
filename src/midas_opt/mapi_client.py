# -*- coding: utf-8 -*-
"""MAPI HTTP 薄封装。

只做四件事：拼 URL、带 Key、重试、把错误翻译成有意义的异常。
不关心模型内容（那是 model_intake 的事），也不做业务判断。

端点白名单来自实测（try_midas_api/API_try.py）与 MAPI 文档；
未知端点一律不猜——批量探测 `/db/*` 全 404 的教训还热乎。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Protocol

from .config import MapiConfig

logger = logging.getLogger(__name__)
DEFAULT_HEARTBEAT_INTERVAL_S = 30.0

# 已验证可用的端点
ENDPOINTS = {
    "open": "/doc/open",
    "analyse": "/doc/Anal",
    "save_as": "/doc/saveas",
    "table": "/POST/TABLE",
    "db": "/db/{code}",
}

# DB 短码（GET /db/<code>）
DB_CODES = {
    "STAG": "施工阶段",
    "GRUP": "结构组",
    "NODE": "节点",
    "ELEM": "单元",
    "CONS": "支承",
    "BNGR": "边界组",
    "MATL": "材料",
    "SECT": "截面",
    "STLD": "静力荷载工况",
}

CLIENT_ABSENT = "client does not exist"

_OPERATION_LABELS = {
    "/doc/Anal": "MIDAS 分析求解",
    "/POST/TABLE": "结果表提取",
    "/doc/open": "打开 MIDAS 模型",
    "/doc/saveas": "保存 MIDAS 模型",
}


def _operation_label(command: str) -> str:
    label = _OPERATION_LABELS.get(command)
    if label:
        return "{}（{}）".format(label, command)
    if command.startswith("/db/"):
        return "MIDAS 模型数据（{}）".format(command)
    return command


class MapiError(RuntimeError):
    """MAPI 调用失败。retryable 表示换一次机会可能成功。"""

    def __init__(self, message: str, *, status: int = -1, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class ClientAbsent(MapiError):
    """云端没有连上的客户端：没开模型、没点 Connect，或 Key 不匹配。"""


class MapiProgressTimeout(MapiError):
    """等待期间长时间没有输出进展，或达到最长等待上限。"""

    def __init__(self, message: str):
        super().__init__(message, status=-1, retryable=False)


class MapiCompletedWithoutResponse(Exception):
    """分析输出已显示完成，但云端没有把 /doc/Anal 的响应送回来。"""


class Transport(Protocol):
    def request(self, method: str, url: str, headers: dict[str, str],
                body: Any | None, timeout: float) -> tuple[int, Any]: ...


class RequestsTransport:
    """真实传输。requests 延迟导入，测试环境不需要装。"""

    def __init__(self, *, keepalive: bool = True) -> None:
        import requests  # noqa: F401  (ImportError 时给出明确提示)
        self._session = requests.Session()
        self._keepalive = bool(keepalive)
        if self._keepalive:
            self._enable_tcp_keepalive()

    def _enable_tcp_keepalive(self) -> None:
        """给 HTTP 连接开 TCP keepalive，避免长时间计算时连接被中间层静默回收。"""
        import socket

        options: list[tuple[int, int, int]] = [
            (socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
        ]
        for name, value in (
            ("TCP_KEEPIDLE", 30), ("TCP_KEEPINTVL", 15), ("TCP_KEEPCNT", 4),
        ):
            option = getattr(socket, name, None)
            if option is not None:
                options.append((socket.IPPROTO_TCP, option, value))
        try:
            for adapter in self._session.adapters.values():
                poolmanager = getattr(adapter, "poolmanager", None)
                pool_kw = getattr(poolmanager, "connection_pool_kw", None)
                if not isinstance(pool_kw, dict):
                    continue
                existing = list(pool_kw.get("socket_options") or [])
                for item in options:
                    if item not in existing:
                        existing.append(item)
                pool_kw["socket_options"] = existing
        except Exception:  # noqa: BLE001 - keepalive 是加固项，不能影响正常请求
            return

    def isolated(self) -> "RequestsTransport":
        """新的独立 Session；用于可能长期挂起、事后会被放弃的请求。"""
        return RequestsTransport(keepalive=self._keepalive)

    def close(self) -> None:
        try:
            self._session.close()
        except Exception:  # noqa: BLE001 - 清理失败不改变业务结果
            pass

    def request(self, method: str, url: str, headers: dict[str, str],
                body: Any | None, timeout: float) -> tuple[int, Any]:
        response = self._session.request(method, url, headers=headers, json=body, timeout=timeout)
        try:
            payload = response.json()
        except ValueError:
            payload = {"raw": response.text[:1000]}
        return response.status_code, payload


class MapiClient:
    def __init__(
        self,
        config: MapiConfig,
        transport: Transport | None = None,
        *,
        heartbeat_interval_s: float = DEFAULT_HEARTBEAT_INTERVAL_S,
        event_log: Callable[[str], None] | None = None,
    ):
        self.config = config
        self._transport = transport or RequestsTransport()
        self.heartbeat_interval_s = max(0.0, float(heartbeat_interval_s))
        self._event_log = event_log

    def _report(self, message: str, *, warning: bool = False) -> None:
        """把等待/重试写进日志，并可选送到界面日志；回调失败不影响请求。"""
        if warning:
            logger.warning(message)
        else:
            logger.info(message)
        sink = self._event_log
        if sink is None:
            return
        try:
            sink(message)
        except Exception:  # noqa: BLE001 - 观测日志不能影响 MAPI 请求
            pass

    def _request_with_heartbeat(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: Any | None,
        timeout: float,
        *,
        command: str,
        attempt: int,
        attempts: int,
        started: float,
        progress_probe: Callable[[], Any] | None = None,
        stall_timeout_s: float | None = None,
        completion_probe: Callable[[], bool] | None = None,
        completion_settle_s: float = 0.0,
    ) -> tuple[int, Any]:
        """请求期间定期上报心跳；有进度探针时按输出是否变化判定停滞。"""
        interval = self.heartbeat_interval_s
        done = threading.Event()
        outcome: dict[str, Any] = {}
        label = _operation_label(command)
        probe = progress_probe if callable(progress_probe) else None
        complete_check = completion_probe if callable(completion_probe) else None
        settle_s = max(0.0, float(completion_settle_s or 0.0))
        stall_s = (
            max(0.0, float(stall_timeout_s or 0.0)) if probe is not None else 0.0
        )
        # 看门狗按 timeout 截止；底层 socket 多留两个心跳周期，避免两者
        # 同时到点时先抛网络超时并触发一次不必要的重发。
        wire_timeout = timeout + max(5.0, 2 * interval) if probe is not None else timeout

        transport = self._transport
        if probe is not None:
            isolated = getattr(self._transport, "isolated", None)
            if callable(isolated):
                transport = isolated()

        def invoke() -> None:
            try:
                outcome["result"] = transport.request(
                    method, url, headers, body, wire_timeout
                )
            except BaseException as exc:  # noqa: BLE001 - 原样送回调用线程
                outcome["error"] = exc
            finally:
                done.set()

        request_thread = threading.Thread(
            target=invoke, name="mapi-http-request", daemon=True
        )
        request_thread.start()

        def snapshot() -> Any | None:
            if probe is None:
                return None
            try:
                return probe()
            except Exception:  # noqa: BLE001 - 进度探测失败不能打断请求
                return None

        last_snapshot = snapshot()
        last_progress_at = started
        completion_snapshot: Any | None = None
        completion_since: float | None = None
        poll_s: float | None = (
            interval if interval > 0 else (1.0 if probe is not None else None)
        )
        while True:
            if poll_s is None:
                done.wait()
                break
            if done.wait(poll_s):
                break
            now = time.perf_counter()
            elapsed = now - started
            current = snapshot()
            progressed = False
            if current:
                if last_snapshot is None or current != last_snapshot:
                    progressed = True
                    last_progress_at = now
                last_snapshot = current

            if complete_check is not None:
                try:
                    complete_now = bool(complete_check())
                except Exception:  # noqa: BLE001 - 完成判定失败按未完成处理
                    complete_now = False
                if complete_now and current:
                    if progressed or completion_snapshot != current:
                        completion_snapshot = current
                        completion_since = now
                    elif (
                        completion_since is not None
                        and now - completion_since >= settle_s
                    ):
                        message = (
                            "MAPI 完成判定：{} 的本地输出已写完并稳定 {:.0f} 秒，"
                            "但第 {}/{} 次 HTTP 请求仍没有响应；按 MIDAS 已完成处理，"
                            "继续导结果表（已等待 {:.0f} 秒）".format(
                                label, now - completion_since, attempt, attempts,
                                elapsed,
                            )
                        )
                        self._report(message, warning=True)
                        close = getattr(transport, "close", None)
                        if callable(close):
                            close()
                        raise MapiCompletedWithoutResponse(message)
                else:
                    completion_snapshot = None
                    completion_since = None

            if probe is not None:
                idle = now - last_progress_at
                if stall_s > 0 and idle >= stall_s:
                    message = (
                        "MAPI 等待中止：{} 第 {}/{} 次请求在开始后 {:.0f} 秒内"
                        "连续 {:.0f} 秒未见 MIDAS 输出变化，判定无进展"
                        "（已等待 {:.0f} 秒）".format(
                            label, attempt, attempts, elapsed, idle, elapsed
                        )
                    )
                    self._report(message, warning=True)
                    raise MapiProgressTimeout(message)

            if elapsed >= timeout:
                message = (
                    "MAPI 等待中止：{} 第 {}/{} 次请求达到最长等待上限"
                    " {:g} 秒；最近一次输出更新距开始 {:.0f} 秒".format(
                        label, attempt, attempts, timeout,
                        last_progress_at - started,
                    )
                )
                self._report(message, warning=True)
                raise MapiProgressTimeout(message)

            if interval > 0:
                progress_text = ""
                if probe is not None:
                    idle = now - last_progress_at
                    if progressed:
                        progress_text = "；检测到 MIDAS 输出更新，仍在推进"
                    elif current:
                        progress_text = (
                            "；输出已连续 {:.0f} 秒无变化"
                            "（无进展上限 {:g} 秒）".format(idle, stall_s)
                        )
                    else:
                        progress_text = "；尚未检测到 MIDAS 输出文件"
                self._report(
                    "MAPI 等待中：{} 第 {}/{} 次请求，已等待 {:.0f} 秒"
                    "（最长 {:g} 秒）{}".format(
                        label, attempt, attempts, elapsed, timeout,
                        progress_text,
                    )
                )
        request_thread.join(timeout=1.0)
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]

    # ---------------- 基础调用 ----------------
    def call(self, method: str, command: str, body: Any | None = None,
             *, timeout: float | None = None,
             progress_probe: Callable[[], Any] | None = None,
             stall_timeout_s: float | None = None,
             completion_probe: Callable[[], bool] | None = None,
             completion_settle_s: float = 0.0) -> Any:
        url = self.config.base_url + command
        headers = {"Content-Type": "application/json", "MAPI-Key": self.config.key}
        timeout = timeout or self.config.timeout_s
        last_error: MapiError | None = None
        attempts = max(1, int(self.config.retries) + 1)
        label = _operation_label(command)
        call_started = time.perf_counter()

        for attempt in range(1, attempts + 1):
            started = time.perf_counter()
            try:
                status, payload = self._request_with_heartbeat(
                    method, url, headers, body, timeout,
                    command=command, attempt=attempt, attempts=attempts,
                    started=started,
                    progress_probe=progress_probe,
                    stall_timeout_s=stall_timeout_s,
                    completion_probe=completion_probe,
                    completion_settle_s=completion_settle_s,
                )
            except MapiCompletedWithoutResponse:
                raise
            except MapiProgressTimeout:
                raise
            except Exception as exc:  # 网络层
                elapsed = time.perf_counter() - started
                last_error = MapiError(f"{type(exc).__name__}: {exc}", retryable=True)
                wait_s = min(2 ** (attempt - 1), 8)
                if attempt < attempts:
                    self._report(
                        "MAPI 重试：{} 第 {}/{} 次失败，用时 {:.1f} 秒："
                        "{}: {}；{} 秒后重试".format(
                            label, attempt, attempts, elapsed,
                            type(exc).__name__, exc, wait_s,
                        ),
                        warning=True,
                    )
                    time.sleep(wait_s)
                else:
                    self._report(
                        "MAPI 最终失败：{} 共尝试 {}/{} 次，累计 {:.1f} 秒："
                        "{}: {}".format(
                            label, attempt, attempts,
                            time.perf_counter() - call_started,
                            type(exc).__name__, exc,
                        ),
                        warning=True,
                    )
                    raise last_error
                continue

            elapsed = time.perf_counter() - started
            logger.debug("MAPI %s %s -> %s (%.2fs)", method, command, status, elapsed)

            if status == 200:
                if attempt > 1:
                    self._report(
                        "MAPI 重试成功：{} 第 {}/{} 次请求成功，用时 {:.1f} 秒，"
                        "累计 {:.1f} 秒".format(
                            label, attempt, attempts, elapsed,
                            time.perf_counter() - call_started,
                        )
                    )
                return payload
            if self._is_client_absent(status, payload):
                raise ClientAbsent(
                    "云端没有连上的 MIDAS 客户端：请先打开一个模型文件（不能停在 MIDAS 开始页），"
                    "再在 Apps > Connect 里连接，并确认 Key 与连接账号一致。",
                    status=status,
                )
            if status >= 500 or status == 429:
                last_error = MapiError(f"HTTP {status}: {payload}", status=status, retryable=True)
                wait_s = min(2 ** (attempt - 1), 8)
                if attempt < attempts:
                    self._report(
                        "MAPI 重试：{} 第 {}/{} 次返回 HTTP {}，用时 {:.1f} 秒；"
                        "{} 秒后重试".format(
                            label, attempt, attempts, status, elapsed, wait_s
                        ),
                        warning=True,
                    )
                    time.sleep(wait_s)
                else:
                    self._report(
                        "MAPI 最终失败：{} 共尝试 {}/{} 次，最后返回 HTTP {}：{}；"
                        "累计 {:.1f} 秒".format(
                            label, attempt, attempts, status, payload,
                            time.perf_counter() - call_started,
                        ),
                        warning=True,
                    )
                continue
            raise MapiError(f"HTTP {status}: {payload}", status=status, retryable=False)

        raise last_error or MapiError("未知失败")

    @staticmethod
    def _is_client_absent(status: int, payload: Any) -> bool:
        if status != 404:
            return False
        text = str(payload).lower()
        return CLIENT_ABSENT in text

    # ---------------- 语义化封装 ----------------
    def open_model(self, path: str) -> Any:
        return self.call("Post", ENDPOINTS["open"], {"Argument": str(path)})

    def analyse(
        self,
        timeout: float | None = None,
        *,
        progress_probe: Callable[[], Any] | None = None,
        stall_timeout_s: float | None = None,
        completion_probe: Callable[[], bool] | None = None,
        completion_settle_s: float = 0.0,
    ) -> Any:
        try:
            return self.call(
                "Post", ENDPOINTS["analyse"], {}, timeout=timeout,
                progress_probe=progress_probe, stall_timeout_s=stall_timeout_s,
                completion_probe=completion_probe,
                completion_settle_s=completion_settle_s,
            )
        except MapiCompletedWithoutResponse:
            # 本地输出已经证明分析完成；把长连接丢掉，后续导表请求照常验证结果。
            return {
                "message": "MIDAS CIVIL NX command complete",
                "completion_inferred_from_output": True,
            }

    def save_as(self, path: str) -> Any:
        return self.call("Post", ENDPOINTS["save_as"], {"Argument": str(path)})

    def get_db(self, code: str) -> dict:
        return self.call("Get", ENDPOINTS["db"].format(code=code), {})

    def post_table(self, argument: dict, *, timeout: float | None = None) -> Any:
        return self.call(
            "Post", ENDPOINTS["table"], {"Argument": argument}, timeout=timeout
        )
