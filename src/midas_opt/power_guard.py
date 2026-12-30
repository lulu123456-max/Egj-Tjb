# -*- coding: utf-8 -*-
"""长时有限元计算期间的 Windows 空闲睡眠保护。

只声明 ``ES_SYSTEM_REQUIRED``，不声明 ``ES_DISPLAY_REQUIRED``：显示器可以
按原设置熄灭，但系统不会因为用户长时间无操作而进入睡眠/休眠，从而避免
后台 MIDAS 求解线程和网络连接被整体挂起。关闭窗口、取消计算或异常退出
时都会清除该声明；程序异常退出后系统也会自动回收线程执行状态。
"""
from __future__ import annotations

import sys
import threading
from typing import Callable


ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _windows_set_thread_execution_state(flags: int) -> int:
    if sys.platform != "win32":
        return 0
    import ctypes

    function = ctypes.WinDLL("kernel32", use_last_error=True).SetThreadExecutionState
    function.argtypes = [ctypes.c_uint32]
    function.restype = ctypes.c_uint32
    return int(function(flags))


class IdleSleepGuard:
    """阻止系统空闲睡眠，同时允许显示器熄灭。

    ``setter`` 仅为测试注入；默认调用 Win32 ``SetThreadExecutionState``。
    必须在同一线程调用 :meth:`start` 和 :meth:`close`。
    """

    def __init__(
        self,
        setter: Callable[[int], int] | None = None,
    ) -> None:
        self._setter = setter or _windows_set_thread_execution_state
        self._active = False
        self._owner_thread: int | None = None

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> bool:
        if self._active:
            return True
        try:
            result = int(self._setter(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))
        except Exception:  # noqa: BLE001 - 电源保护失败不应中断计算
            result = 0
        if result:
            self._active = True
            self._owner_thread = threading.get_ident()
        return self._active

    def close(self) -> None:
        if not self._active:
            return
        try:
            if self._owner_thread == threading.get_ident():
                self._setter(ES_CONTINUOUS)
        except Exception:  # noqa: BLE001 - 清理失败不覆盖计算结果
            pass
        finally:
            self._active = False
            self._owner_thread = None

    def __enter__(self) -> "IdleSleepGuard":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def prevent_idle_sleep() -> IdleSleepGuard:
    return IdleSleepGuard()


__all__ = [
    "ES_CONTINUOUS",
    "ES_SYSTEM_REQUIRED",
    "IdleSleepGuard",
    "prevent_idle_sleep",
]
