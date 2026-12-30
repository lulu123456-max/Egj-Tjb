# -*- coding: utf-8 -*-
"""本机 MIDAS 桌面窗口辅助：识别当前模型、打开或前置 MIDAS。

MAPI 没有返回当前打开文件路径的接口。MIDAS Civil NX 的模型窗口标题会
包含当前模型的完整路径，本模块只从运行中的 CVLw 主窗口标题读取该路径，
不使用最近文件列表或历史路径，避免在 MIDAS 未运行时猜模型。
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import psutil

from ._runtime import runtime_paths
from .midas_session import (
    MIDAS_PROCESS_NAMES,
    find_midas_exe,
)

RUN_ROOT = runtime_paths.launch_eval_dir()

_TITLE_PATH_RE = re.compile(
    r"\[((?:[A-Za-z]:[\\/]|\\\\|/)[^\[\]]+)\]"
)


@dataclass(frozen=True)
class MidasModelStatus:
    """一次 MIDAS 当前模型探测的结果。"""

    path: Path | None
    midas_running: bool
    message: str


@dataclass(frozen=True)
class MidasOpenResult:
    """打开或前置 MIDAS 的结果。"""

    launched: bool
    focused: bool
    message: str


@dataclass(frozen=True)
class _TopWindow:
    hwnd: int
    pid: int
    title: str


def _is_generated_model(path: Path) -> bool:
    """判断路径是否为本程序准备模型或 M4 工作实例使用的临时副本。"""
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    if resolved.parent.name.startswith("midas_prepare_"):
        return True
    try:
        resolved.relative_to(RUN_ROOT.resolve())
    except (OSError, ValueError):
        pass
    else:
        return True
    return False


def _existing_model_path(raw: str) -> Path | None:
    """把窗口标题中的路径转为现有 .mcb 文件；MIDAS 标题可能省略扩展名。"""
    raw = (raw or "").strip().rstrip("*").strip()
    if not raw:
        return None
    candidate = Path(raw)
    candidates = []
    if candidate.suffix.lower() == ".mcb":
        candidates.append(candidate)
    else:
        candidates.append(Path(str(candidate) + ".mcb"))
    for item in candidates:
        try:
            if item.is_file():
                return item.resolve()
        except OSError:
            continue
    return None


def model_path_from_window_title(title: str) -> Path | None:
    """从 MIDAS 主窗口标题中提取当前打开的 .mcb 路径。"""
    for match in _TITLE_PATH_RE.finditer(title or ""):
        path = _existing_model_path(match.group(1))
        if path is not None:
            return path
    return None


def _running_midas_pids() -> list[int]:
    pids: list[int] = []
    for process in psutil.process_iter(["name"]):
        try:
            name = (process.info.get("name") or "").lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if name in MIDAS_PROCESS_NAMES:
            pids.append(process.pid)
    return pids


def _top_windows() -> list[_TopWindow]:
    """按 Z 序返回所有可见顶层窗口（包含标题）。"""
    if os.name != "nt":
        return []

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    windows: list[_TopWindow] = []
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_bool, wintypes.HWND, wintypes.LPARAM
    )

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        windows.append(_TopWindow(int(hwnd), int(pid.value), buffer.value))
        return True

    user32.EnumWindows(callback_type(callback), 0)
    return windows


def _foreground_window() -> int:
    if os.name != "nt":
        return 0

    import ctypes

    return int(ctypes.windll.user32.GetForegroundWindow())


def find_current_model() -> MidasModelStatus:
    """读取 MIDAS 当前活动窗口里的模型路径。

    只有当前 MIDAS 已打开 .mcb 时才返回路径。多个 MIDAS 窗口无法通过
    前台窗口或唯一模型区分时返回空路径，交给界面提示用户处理。
    """
    pids = _running_midas_pids()
    if not pids:
        return MidasModelStatus(
            None, False,
            "未检测到运行中的 MIDAS。请先打开 MIDAS 并打开模型。",
        )

    pid_set = set(pids)
    windows = [
        window for window in _top_windows() if window.pid in pid_set
    ]
    if not windows:
        return MidasModelStatus(
            None, True, "MIDAS 正在启动，尚未显示主窗口；请稍候再检测。",
        )

    candidates: list[tuple[_TopWindow, Path]] = []
    generated: list[Path] = []
    for window in windows:
        path = model_path_from_window_title(window.title)
        if path is None:
            continue
        if _is_generated_model(path):
            generated.append(path)
            continue
        candidates.append((window, path))

    if not candidates:
        if generated:
            return MidasModelStatus(
                None, True,
                "MIDAS 当前打开的是程序生成的临时模型；"
                "请在 MIDAS 中打开要使用的基础 .mcb 模型。",
            )
        return MidasModelStatus(
            None, True,
            "MIDAS 正在运行，但没有检测到已打开的模型；"
            "请在 MIDAS 中打开模型。",
        )

    foreground = _foreground_window()
    for window, path in candidates:
        if window.hwnd == foreground:
            return MidasModelStatus(path, True, f"已识别 MIDAS 当前模型：{path}")

    unique: dict[Path, Path] = {}
    for _window, path in candidates:
        unique[path] = path
    if len(unique) == 1:
        path = next(iter(unique.values()))
        return MidasModelStatus(path, True, f"已识别 MIDAS 当前模型：{path}")
    return MidasModelStatus(
        None, True,
        "检测到多个 MIDAS 模型，无法确定当前活动模型；"
        "请只保留要使用的 MIDAS 窗口后重新检测。",
    )


def _focus_window(hwnd: int) -> bool:
    if os.name != "nt" or not hwnd:
        return False

    import ctypes

    user32 = ctypes.windll.user32
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    user32.BringWindowToTop(hwnd)
    return int(user32.GetForegroundWindow()) == hwnd


def open_or_focus_midas() -> MidasOpenResult:
    """打开 MIDAS；已运行时切到前台，不打开任何模型。"""
    pids = _running_midas_pids()
    if pids:
        pid_set = set(pids)
        windows = [
            window for window in _top_windows() if window.pid in pid_set
        ]
        main_windows = [
            window for window in windows if "MIDAS" in window.title.upper()
        ]
        target = (main_windows or windows or [None])[0]
        if target is None:
            return MidasOpenResult(
                False, False,
                "MIDAS 正在启动；请稍候，在 MIDAS 中打开模型后重新检测。",
            )
        focused = _focus_window(target.hwnd)
        return MidasOpenResult(
            False, focused,
            "MIDAS 已在运行；请在 MIDAS 中打开模型。",
        )

    executable = find_midas_exe()
    try:
        subprocess.Popen([str(executable)])
    except OSError as exc:
        raise RuntimeError(f"启动 MIDAS 失败：{exc}") from exc
    return MidasOpenResult(
        True, False,
        "已打开 MIDAS；请在 MIDAS 中打开模型，然后等待自动检测。",
    )


__all__ = [
    "MidasModelStatus",
    "MidasOpenResult",
    "find_current_model",
    "model_path_from_window_title",
    "open_or_focus_midas",
]
