# -*- coding: utf-8 -*-
"""A 侧性能探测窗口的离线界面测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.midas_opt.performance_probe import LATEST_RESULT_NAME  # noqa: E402
from src.midas_opt.probe_gui import PerformanceProbeWindow  # noqa: E402


def _sample_result() -> dict:
    return {
        "schema": "performance_probe_v1",
        "status": "completed",
        "created_at": "2026-12-22T15:00:00+08:00",
        "rounds_requested": 1,
        "max_stable_n": 2,
        "recommended_workers": 2,
        "existing_midas_before": [{"pid": 123, "name": "CVLw.exe"}],
        "levels": [
            {
                "instances": 1, "status": "passed", "rounds_requested": 1,
                "rounds_completed": 1, "success_count": 1, "failure_count": 0,
                "launch_s": 22.5, "solve_wall_s": 40.1,
                "resources": {
                    "cpu_percent_peak": 31.2, "memory_percent_peak": 42.5,
                },
                "errors": [],
            },
            {
                "instances": 2, "status": "failed", "rounds_requested": 1,
                "rounds_completed": 1, "success_count": 1, "failure_count": 1,
                "launch_s": 23.1, "solve_wall_s": 41.5,
                "resources": {
                    "cpu_percent_peak": 55.5, "memory_percent_peak": 48.0,
                },
                "errors": [{"phase": "solve", "kind": "timeout",
                            "message": "timed out"}],
            },
        ],
    }


class TestPerformanceProbeWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.model = Path(self._tmp.name) / "bridge.mcb"
        self.model.write_bytes(b"not a real model")
        self.output_dir = Path(self._tmp.name) / "out"

    def test_window_shows_levels_and_recommendation(self) -> None:
        window = PerformanceProbeWindow(
            model_path=self.model, max_workers=2, output_dir=self.output_dir,
        )
        self.addCleanup(window.close)
        window._show_result(_sample_result())

        self.assertEqual(window.table.columnCount(), 9)
        self.assertEqual(window.table.rowCount(), 2)
        self.assertEqual(window.table.item(0, 0).text(), "1")
        self.assertEqual(window.table.item(1, 1).text(), "失败")
        self.assertEqual(window.table.item(1, 2).text(), "1/2")
        self.assertIn("推荐 worker 2", window.lbl_summary.text())
        self.assertIn("CVLw.exe", window.lbl_existing.text())

    def test_refresh_loads_latest_result_from_disk(self) -> None:
        output_dir = Path(self._tmp.name) / "latest"
        output_dir.mkdir()
        (output_dir / LATEST_RESULT_NAME).write_text(
            json.dumps(_sample_result(), ensure_ascii=False), encoding="utf-8"
        )
        window = PerformanceProbeWindow(
            model_path=self.model, max_workers=2, output_dir=output_dir,
        )
        self.addCleanup(window.close)
        window._refresh()
        self.assertEqual(window.table.rowCount(), 2)
        self.assertIn("2026-12-22T15:00:00+08:00", window.lbl_summary.text())

    def test_quick_result_shows_metrics_and_default_mode(self) -> None:
        window = PerformanceProbeWindow(
            model_path=self.model, max_workers=2, output_dir=self.output_dir,
        )
        self.addCleanup(window.close)
        self.assertEqual(window.cb_mode.currentData(), "quick")
        self.assertFalse(window.sp_rounds.isEnabled())
        window._show_result({
            "mode": "quick",
            "status": "completed",
            "created_at": "2026-12-22T15:55:00+08:00",
            "recommended_workers": 2,
            "metrics": {
                "cpu_physical_cores": 10,
                "cpu_logical_cores": 16,
                "cpu_percent": 12.3,
                "memory_total_gb": 32.0,
                "memory_available_gb": 13.0,
                "memory_percent": 59.4,
                "existing_midas_count": 0,
            },
            "levels": [],
            "existing_midas_before": [],
        })
        self.assertIn("快速估算", window.lbl_summary.text())
        self.assertIn("推荐 worker 2", window.lbl_summary.text())
        self.assertIn("物理 10 核", window.lbl_metrics.text())
        self.assertEqual(window.table.rowCount(), 0)


if __name__ == "__main__":
    unittest.main()
