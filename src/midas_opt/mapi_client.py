# -*- coding: utf-8 -*-
"""MAPI HTTP 薄封装。

只做四件事：拼 URL、带 Key、重试、把错误翻译成有意义的异常。
不关心模型内容（那是 model_intake 的事），也不做业务判断。

端点白名单来自实测（try_midas_api/API_try.py）与 MAPI 文档；
未知端点一律不猜——批量探测 `/db/*` 全 404 的教训还热乎。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Protocol

from .config import MapiConfig

logger = logging.getLogger(__name__)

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


class MapiError(RuntimeError):
    """MAPI 调用失败。retryable 表示换一次机会可能成功。"""

    def __init__(self, message: str, *, status: int = -1, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


class ClientAbsent(MapiError):
    """云端没有连上的客户端：没开模型、没点 Connect，或 Key 不匹配。"""


class Transport(Protocol):
    def request(self, method: str, url: str, headers: dict[str, str],
                body: Any | None, timeout: float) -> tuple[int, Any]: ...


class RequestsTransport:
    """真实传输。requests 延迟导入，测试环境不需要装。"""

    def __init__(self) -> None:
        import requests  # noqa: F401  (ImportError 时给出明确提示)
        self._session = requests.Session()

    def request(self, method: str, url: str, headers: dict[str, str],
                body: Any | None, timeout: float) -> tuple[int, Any]:
        response = self._session.request(method, url, headers=headers, json=body, timeout=timeout)
        try:
            payload = response.json()
        except ValueError:
            payload = {"raw": response.text[:1000]}
        return response.status_code, payload


class MapiClient:
    def __init__(self, config: MapiConfig, transport: Transport | None = None):
        self.config = config
        self._transport = transport or RequestsTransport()

    # ---------------- 基础调用 ----------------
    def call(self, method: str, command: str, body: Any | None = None,
             *, timeout: float | None = None) -> Any:
        url = self.config.base_url + command
        headers = {"Content-Type": "application/json", "MAPI-Key": self.config.key}
        timeout = timeout or self.config.timeout_s
        last_error: MapiError | None = None

        for attempt in range(self.config.retries + 1):
            started = time.perf_counter()
            try:
                status, payload = self._transport.request(method, url, headers, body, timeout)
            except Exception as exc:  # 网络层
                last_error = MapiError(f"{type(exc).__name__}: {exc}", retryable=True)
                logger.warning("MAPI %s %s 网络失败(第%d次): %s", method, command, attempt + 1, exc)
                time.sleep(min(2 ** attempt, 8))
                continue

            elapsed = time.perf_counter() - started
            logger.debug("MAPI %s %s -> %s (%.2fs)", method, command, status, elapsed)

            if status == 200:
                return payload
            if self._is_client_absent(status, payload):
                raise ClientAbsent(
                    "云端没有连上的 MIDAS 客户端：请先打开一个模型文件（不能停在 MIDAS 开始页），"
                    "再在 Apps > Connect 里连接，并确认 Key 与连接账号一致。",
                    status=status,
                )
            if status >= 500 or status == 429:
                last_error = MapiError(f"HTTP {status}: {payload}", status=status, retryable=True)
                time.sleep(min(2 ** attempt, 8))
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

    def analyse(self, timeout: float | None = None) -> Any:
        return self.call("Post", ENDPOINTS["analyse"], {}, timeout=timeout)

    def save_as(self, path: str) -> Any:
        return self.call("Post", ENDPOINTS["save_as"], {"Argument": str(path)})

    def get_db(self, code: str) -> dict:
        return self.call("Get", ENDPOINTS["db"].format(code=code), {})

    def post_table(self, argument: dict, *, timeout: float | None = None) -> Any:
        return self.call(
            "Post", ENDPOINTS["table"], {"Argument": argument}, timeout=timeout
        )
