# -*- coding: utf-8 -*-
"""MIDAS 桌面当前模型探测与打开/前置辅助测试。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.midas_opt import midas_desktop  # noqa: E402


def _title(path: Path) -> str:
    return (
        f"MIDAS CIVIL NX 2026 - [{path.with_suffix('')}] "
        "- [MIDAS CIVIL NX]"
    )


def _window(hwnd: int, path: Path | None = None, title: str | None = None):
    return midas_desktop._TopWindow(
        hwnd, 123, title if title is not None else _title(path)
    )


class TestModelWindowDetection(unittest.TestCase):
    def _status(self, windows, *, foreground: int = 0, pids=(123,)):
        with patch.object(
            midas_desktop, "_running_midas_pids", return_value=list(pids)
        ), patch.object(
            midas_desktop, "_top_windows", return_value=windows
        ), patch.object(
            midas_desktop, "_foreground_window", return_value=foreground
        ):
            return midas_desktop.find_current_model()

    def test_no_running_midas(self):
        status = self._status([], pids=())
        self.assertFalse(status.midas_running)
        self.assertIsNone(status.path)
        self.assertIn("未检测到运行中的 MIDAS", status.message)

    def test_running_without_open_model(self):
        status = self._status([
            _window(1, title="MIDAS CIVIL NX"),
            _window(2, title="Default IME"),
        ])
        self.assertTrue(status.midas_running)
        self.assertIsNone(status.path)
        self.assertIn("没有检测到已打开的模型", status.message)

    def test_extensionless_title_resolves_current_mcb(self):
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"model")
            status = self._status([_window(1, model)], foreground=1)

        self.assertEqual(status.path, model.resolve())
        self.assertIn("已识别 MIDAS 当前模型", status.message)

    def test_program_generated_copy_is_not_used_as_user_model(self):
        with tempfile.TemporaryDirectory(prefix="midas_prepare_") as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"model")
            status = self._status([_window(1, model)])

        self.assertTrue(status.midas_running)
        self.assertIsNone(status.path)
        self.assertIn("程序生成的临时模型", status.message)

    def test_generated_copy_does_not_hide_user_model(self):
        with tempfile.TemporaryDirectory() as directory, \
                tempfile.TemporaryDirectory(prefix="midas_prepare_") as prepared:
            user = Path(directory) / "user.mcb"
            generated = Path(prepared) / "user.mcb"
            user.write_bytes(b"user")
            generated.write_bytes(b"generated")
            status = self._status([
                _window(1, generated), _window(2, user)
            ])

        self.assertEqual(status.path, user.resolve())

    def test_foreground_window_wins_when_multiple_models_are_open(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            first = base / "first.mcb"
            second = base / "second.mcb"
            first.write_bytes(b"one")
            second.write_bytes(b"two")
            status = self._status(
                [_window(1, first), _window(2, second)], foreground=2
            )

        self.assertEqual(status.path, second.resolve())

    def test_multiple_models_without_foreground_match_are_ambiguous(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            first = base / "first.mcb"
            second = base / "second.mcb"
            first.write_bytes(b"one")
            second.write_bytes(b"two")
            status = self._status(
                [_window(1, first), _window(2, second)], foreground=0
            )

        self.assertIsNone(status.path)
        self.assertIn("多个 MIDAS 模型", status.message)

    def test_model_path_from_window_title_supports_full_path(self):
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"model")
            self.assertEqual(
                midas_desktop.model_path_from_window_title(_title(model)),
                model.resolve(),
            )


class TestOpenOrFocusMidas(unittest.TestCase):
    def test_launches_midas_when_not_running(self):
        popen = Mock()
        executable = Path("C:/MIDAS/CVLw.exe")
        with patch.object(
            midas_desktop, "_running_midas_pids", return_value=[]
        ), patch.object(
            midas_desktop, "find_midas_exe",
            return_value=executable,
        ), patch.object(midas_desktop.subprocess, "Popen", popen):
            result = midas_desktop.open_or_focus_midas()

        self.assertTrue(result.launched)
        popen.assert_called_once_with([str(executable)])
        self.assertIn("打开 MIDAS", result.message)

    def test_focuses_existing_midas_window(self):
        window = _window(7, title="MIDAS CIVIL NX 2026")
        with patch.object(
            midas_desktop, "_running_midas_pids", return_value=[123]
        ), patch.object(
            midas_desktop, "_top_windows", return_value=[window]
        ), patch.object(
            midas_desktop, "_focus_window", return_value=True
        ) as focus:
            result = midas_desktop.open_or_focus_midas()

        self.assertFalse(result.launched)
        self.assertTrue(result.focused)
        focus.assert_called_once_with(7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
