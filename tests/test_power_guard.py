# -*- coding: utf-8 -*-
"""计算期间防系统空闲睡眠的测试（不调用真实系统设置）。"""
from __future__ import annotations

import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.power_guard import (  # noqa: E402
    ES_CONTINUOUS,
    ES_SYSTEM_REQUIRED,
    IdleSleepGuard,
)


class TestIdleSleepGuard(unittest.TestCase):
    def test_prevents_system_sleep_without_keeping_display_on(self):
        calls: list[int] = []

        def setter(flags: int) -> int:
            calls.append(flags)
            return 1

        guard = IdleSleepGuard(setter)
        self.assertTrue(guard.start())
        self.assertTrue(guard.active)
        self.assertTrue(guard.start())
        guard.close()
        guard.close()

        self.assertEqual(
            calls,
            [ES_CONTINUOUS | ES_SYSTEM_REQUIRED, ES_CONTINUOUS],
        )
        self.assertFalse(guard.active)
        self.assertFalse(
            any(flag & 0x00000002 for flag in calls),
            "不应设置 ES_DISPLAY_REQUIRED，否则会阻止息屏",
        )

    def test_native_failure_does_not_raise_or_mark_active(self):
        calls: list[int] = []

        def setter(flags: int) -> int:
            calls.append(flags)
            return 0

        guard = IdleSleepGuard(setter)
        self.assertFalse(guard.start())
        self.assertFalse(guard.active)
        guard.close()
        self.assertEqual(calls, [ES_CONTINUOUS | ES_SYSTEM_REQUIRED])

    def test_exception_from_native_call_is_ignored(self):
        def setter(_flags: int) -> int:
            raise OSError("not available")

        guard = IdleSleepGuard(setter)
        self.assertFalse(guard.start())
        self.assertFalse(guard.active)
        guard.close()


if __name__ == "__main__":
    unittest.main()
