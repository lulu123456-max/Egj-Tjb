# -*- coding: utf-8 -*-
"""进度监控模块测试：数据模型全链路 + 界面刷新，全部离线。"""
from __future__ import annotations

import csv
import json
import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.monitoring.progress_model import (  # noqa: E402
    FAILED, QUEUED, RUNNING, SUCCESS, build_snapshot, export_report,
    list_tasks,
)
from src.midas_opt.exchange import (  # noqa: E402
    request_filename, response_filename,
)

EXAMPLES = ROOT / "examples"


def _write_request(directory, task_id, case_ids):
    """在目录里写一个规范命名的 AnalysisRequest。"""
    (Path(directory) / request_filename(task_id)).write_text(
        json.dumps(_request(task_id, case_ids), ensure_ascii=False),
        encoding="utf-8",
    )


def success_case(case_id, value=10.0):
    return _success_case(case_id, value)


def failed_case(case_id, code, message):
    return {
        "case_id": case_id, "status": "failed",
        "error": {"code": code, "message": message,
                  "detail": None, "recoverable": False},
    }


def _request(task_id="TASK-T1", case_ids=("C1", "C2")):
    data = json.loads((EXAMPLES / "analysis_request_sample.json").read_text(encoding="utf-8"))
    data["task_id"] = task_id
    data["cases"] = [
        {
            "case_id": case_id,
            "piers": [
                {"pier_id": "P01", "x": 125.36, "y": 15.8},
                {"pier_id": "P02", "x": 165.36, "y": 15.8},
            ],
            "generation": 0,
            "individual_id": index,
        }
        for index, case_id in enumerate(case_ids)
    ]
    return data


def _mechanics(value=100.0):
    metric = {"value": value, "critical_stage": 1, "critical_section": "S1"}
    return {
        "guide_beam": {
            "combined_stress_max_abs_mpa": dict(metric),
            "shear_stress_max_abs_mpa": dict(metric),
        },
        "main_girder": {
            "main_arch": {
                "combined_stress_max_abs_mpa": dict(metric),
                "shear_stress_max_abs_mpa": dict(metric),
            },
            "tie_beam": {
                "combined_stress_max_abs_mpa": dict(metric),
                "shear_stress_max_abs_mpa": dict(metric),
            },
        },
    }


def _response(results=None, task_id="TASK-T1", status="completed"):
    data = json.loads((EXAMPLES / "analysis_response_sample.json").read_text(encoding="utf-8"))
    data["task_id"] = task_id
    data["status"] = status
    data["results"] = results or []
    data["failed_case_ids"] = [
        r["case_id"] for r in (results or []) if r.get("status") != "success"
    ]
    return data


def _success_case(case_id, value=10.0):
    return {
        "case_id": case_id, "status": "success",
        "mechanics": _mechanics(value), "error": None,
    }


class TestListTasks(unittest.TestCase):
    def test_empty_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(list_tasks(d), [])

    def test_lists_request_tasks(self):
        with tempfile.TemporaryDirectory() as d:
            now = time.time()
            for task in ("T2", "T1"):
                request_path = Path(d) / request_filename(task)
                request_path.write_text(
                    json.dumps(_request(task)), encoding="utf-8")
            # 某些文件系统时间戳精度不足；显式拉开修改时间，避免测试依赖写入速度。
            os.utime(Path(d) / request_filename("T2"), (now - 2, now - 2))
            os.utime(Path(d) / request_filename("T1"), (now - 1, now - 1))
            tasks = list_tasks(d)
            self.assertEqual(set(tasks), {"T1", "T2"})
            # 按修改时间倒序：后写的在前
            self.assertEqual(tasks[0], "T1")


class TestBuildSnapshot(unittest.TestCase):
    def test_waiting_for_response(self):
        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "TASK-WAIT", ["C1", "C2"])
            snap = build_snapshot("TASK-WATCHING", d)
            self.assertFalse(snap.found_request)
            snap = build_snapshot("TASK-WAIT", d)
            self.assertTrue(snap.found_request)
            self.assertFalse(snap.found_response)
            self.assertEqual(snap.total, 2)
            self.assertEqual(snap.overall_status, "等待回包")

    def test_success_and_failed_merge(self):
        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "T1", ["C1", "C2"])
            resp = _response([
                success_case("C1", 20.0),
                failed_case("C2", "SOLVER_FAILED", "不收敛"),
            ])
            (Path(d) / response_filename("T1")).write_text(
                json.dumps(resp, ensure_ascii=False), encoding="utf-8")

            snap = build_snapshot("T1", d)
            self.assertEqual(snap.total, 2)
            self.assertEqual(snap.succeeded, 1)
            self.assertEqual(snap.failed, 1)
            c1 = next(c for c in snap.cases if c.case_id == "C1")
            c2 = next(c for c in snap.cases if c.case_id == "C2")
            self.assertEqual(c1.status, SUCCESS)
            self.assertTrue(math.isfinite(c1.score))
            self.assertEqual(c2.status, FAILED)
            self.assertEqual(c2.error_code, "SOLVER_FAILED")
            self.assertEqual(c2.error_message, "不收敛")
            self.assertTrue(math.isinf(c2.score))

    def test_sidecar_shows_running(self):
        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "T1", ["C1", "C2"])
            sidecar = {
                "task_id": "T1", "updated_at": "2026-12-17T14:00:00",
                "cases": [
                    {"case_id": "C1", "status": "running", "elapsed_s": 42.0},
                ],
            }
            sidecar_path = Path(d) / (
                response_filename("T1").replace(".json", ".progress.json"))
            sidecar_path.write_text(
                json.dumps(sidecar, ensure_ascii=False), encoding="utf-8")

            snap = build_snapshot("T1", d)
            c1 = next(c for c in snap.cases if c.case_id == "C1")
            self.assertEqual(c1.status, RUNNING)
            self.assertEqual(c1.elapsed_s, 42.0)
            c2 = next(c for c in snap.cases if c.case_id == "C2")
            self.assertEqual(c2.status, QUEUED)

    def test_sidecar_does_not_override_final(self):
        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "T1", ["C1"])
            (Path(d) / response_filename("T1")).write_text(
                json.dumps(_response([success_case("C1", 20.0)], task_id="T1"),
                           ensure_ascii=False), encoding="utf-8")
            sidecar_path = Path(d) / (
                response_filename("T1").replace(".json", ".progress.json"))
            sidecar_path.write_text(
                json.dumps({"cases": [{"case_id": "C1", "status": "running"}]}),
                encoding="utf-8")

            snap = build_snapshot("T1", d)
            c1 = snap.cases[0]
            self.assertEqual(c1.status, SUCCESS)

    def test_missing_and_broken_files_degrade(self):
        with tempfile.TemporaryDirectory() as d:
            snap = build_snapshot("NOFILE", d)
            self.assertFalse(snap.found_request)
            self.assertEqual(snap.total, 0)

            # 损坏的 JSON 不抛异常
            (Path(d) / request_filename("BROKEN")).write_text(
                "{not json", encoding="utf-8")
            snap = build_snapshot("BROKEN", d)
            self.assertTrue(snap.warnings)

    def test_report_export(self):
        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "T1", ["C1", "C2"])
            (Path(d) / response_filename("T1")).write_text(
                json.dumps(_response([
                    success_case("C1", 20.0),
                    failed_case("C2", "SOLVER_FAILED", "不收敛"),
                ], task_id="T1"), ensure_ascii=False), encoding="utf-8")
            snap = build_snapshot("T1", d)

            json_path = Path(d) / "report.json"
            export_report(snap, json_path, "json")
            report = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(report["counts"]["total"], 2)
            self.assertEqual(report["counts"]["failed"], 1)

            csv_path = Path(d) / "report.csv"
            export_report(snap, csv_path, "csv")
            text = csv_path.read_text(encoding="utf-8-sig")
            self.assertIn("case_id", text)
            self.assertIn("C1", text)

    def test_six_metrics_present(self):
        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "T1", ["C1"])
            (Path(d) / response_filename("T1")).write_text(
                json.dumps(_response([success_case("C1", 20.0)], task_id="T1"),
                           ensure_ascii=False), encoding="utf-8")
            snap = build_snapshot("T1", d)
            keys = set(snap.cases[0].metrics)
            self.assertEqual(keys, {
                "guide_combined", "guide_shear", "arch_combined",
                "arch_shear", "tie_combined", "tie_shear",
            })

    def test_pier_count_excludes_permanent(self):
        """支墩数目只计临时墩，永久墩不计入（第二目标口径）。"""
        with tempfile.TemporaryDirectory() as d:
            req = _request("T1", ["C1"])
            req["cases"][0]["piers"] = [
                {"pier_id": "T01", "x": 1.0, "y": 15.8, "pier_type": "temporary"},
                {"pier_id": "T02", "x": 2.0, "y": 15.8, "pier_type": "temporary"},
                {"pier_id": "F01", "x": 3.0, "y": 15.8, "pier_type": "permanent"},
            ]
            (Path(d) / request_filename("T1")).write_text(
                json.dumps(req, ensure_ascii=False), encoding="utf-8")
            snap = build_snapshot("T1", d)
            self.assertEqual(snap.cases[0].pier_count, 2)


class TestMonitorTabUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from src.CoordinateGeneration.qt_runtime import configure_qt_environment
        configure_qt_environment()
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_tab_build_and_refresh(self):
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        from src.CoordinateGeneration.monitoring.progress_model import (
            TaskSnapshot, CaseSnapshot,
        )
        tab = MonitorTab()
        self.addCleanup(tab._poller.shutdown)
        snap = TaskSnapshot(task_id="T1", found_request=True, found_response=True)
        snap.cases = [
            CaseSnapshot("C1", status=SUCCESS, score=0.8, feasible=True,
                         metrics={"guide_combined": 10.0}),
            CaseSnapshot("C2", status=FAILED, error_code="X", error_message="fail"),
        ]
        tab.on_snapshot(snap)
        self.assertEqual(tab.table.rowCount(), 2)
        self.assertEqual(tab.lbl_counts.text().count("失败"), 1)
        tab.chart.set_scores([0.8])
        tab.repaint()

    def test_enter_midas_button_emits_signal(self):
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab

        tab = MonitorTab()
        self.addCleanup(tab._poller.shutdown)
        emitted = []
        tab.enter_midas_requested.connect(lambda: emitted.append(True))
        self.assertEqual(tab.b_enter_midas.text(), "进入Midas")
        tab.b_enter_midas.click()
        self.assertEqual(emitted, [True])


class TestProgressPoller(unittest.TestCase):
    """回归测试：连续多轮扫描不得触碰已释放的 QThread。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from src.CoordinateGeneration.qt_runtime import configure_qt_environment
        configure_qt_environment()
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_repeated_scans(self):
        from src.CoordinateGeneration.monitoring.poller import ProgressPoller

        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "T-POLL", ["C1"])
            poller = ProgressPoller(interval_ms=10)
            self.addCleanup(poller.shutdown)
            seen = []
            poller.snapshot_ready.connect(lambda snap: seen.append(snap.task_id))
            poller.watch("T-POLL", d)

            deadline = time.time() + 3
            while len(seen) < 3 and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            poller.shutdown()

        self.assertGreaterEqual(len(seen), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
