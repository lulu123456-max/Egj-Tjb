# -*- coding: utf-8 -*-
"""Offline check for MIDAS current-model detection and model-source rules."""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt import midas_desktop  # noqa: E402


def _window(hwnd: int, path: Path):
    return midas_desktop._TopWindow(
        hwnd,
        123,
        "MIDAS CIVIL NX 2026 - [{}] - [MIDAS CIVIL NX]".format(
            path.with_suffix("")
        ),
    )


def _status(windows, foreground=0, pids=(123,)):
    with patch.object(
        midas_desktop, "_running_midas_pids", return_value=list(pids)
    ), patch.object(
        midas_desktop, "_top_windows", return_value=windows
    ), patch.object(
        midas_desktop, "_foreground_window", return_value=foreground
    ):
        return midas_desktop.find_current_model()


def main():
    with tempfile.TemporaryDirectory() as directory:
        model = Path(directory) / "bridge.mcb"
        model.write_bytes(b"model")
        status = _status([_window(1, model)])
        assert status.path == model.resolve(), status
        assert "已识别 MIDAS 当前模型" in status.message

        status = _status([], pids=())
        assert status.path is None and not status.midas_running
        assert "未检测到运行中的 MIDAS" in status.message

        status = _status([_window(2, model)], foreground=99)
        assert status.path == model.resolve(), status

    with tempfile.TemporaryDirectory(prefix="midas_prepare_") as directory:
        generated = Path(directory) / "bridge.mcb"
        generated.write_bytes(b"model")
        status = _status([_window(3, generated)])
        assert status.path is None, status
        assert "程序生成的临时模型" in status.message

    print("[check_auto_open_model] current-model detection rules OK")


if __name__ == "__main__":
    main()
