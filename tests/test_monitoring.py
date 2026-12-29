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
    group_task_batches, list_batch_tasks, list_task_batches, list_tasks,
    task_batch_id, task_generation,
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


def _write_response(directory, task_id, case_ids, value=10.0):
    """在目录里写一个全部成功的 AnalysisResponse。"""
    results = [_success_case(case_id, value) for case_id in case_ids]
    (Path(directory) / response_filename(task_id)).write_text(
        json.dumps(_response(results, task_id=task_id), ensure_ascii=False),
        encoding="utf-8",
    )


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

    def test_group_generation_tasks_into_batches(self):
        tasks = [
            "BATCH-B-G009", "BATCH-B-G008", "SOLO", "BATCH-A-G001",
            "BATCH-B-G000", "BATCH-A-G010",
        ]
        self.assertEqual(task_batch_id("BATCH-B-G009"), "BATCH-B")
        self.assertEqual(task_batch_id("SOLO"), "SOLO")
        self.assertEqual(
            group_task_batches(tasks),
            [("BATCH-B", "BATCH-B-G009"),
             ("SOLO", "SOLO"),
             ("BATCH-A", "BATCH-A-G010")],
        )
        self.assertEqual(group_task_batches([]), [])

    def test_list_task_batches_from_directory(self):
        with tempfile.TemporaryDirectory() as d:
            now = time.time()
            for index, task in enumerate(
                    ("T-G000", "T-G001", "T-G002", "U")):
                request_path = Path(d) / request_filename(task)
                request_path.write_text(
                    json.dumps(_request(task)), encoding="utf-8")
                stamp = now - 10 + index
                os.utime(request_path, (stamp, stamp))
            self.assertEqual(
                list_task_batches(d),
                [("U", "U"), ("T", "T-G002")],
            )

    def test_list_batch_tasks_orders_by_generation(self):
        """批次内逐代任务按代号升序，无代号（初始代）排最前，不含其它批次。"""
        self.assertEqual(task_generation("B-G010"), 10)
        self.assertEqual(task_generation("B-INIT"), -1)
        with tempfile.TemporaryDirectory() as d:
            # 批次号为 B 时，无代号初始任务的任务号即为 B 本身
            for task in ("B-G003", "B", "B-G001", "OTHER-G002", "B-G010"):
                _write_request(d, task, ["C1"])
            self.assertEqual(
                list_batch_tasks("B", d),
                ["B", "B-G001", "B-G003", "B-G010"],
            )
            self.assertEqual(list_batch_tasks("NONE", d), [])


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
            CaseSnapshot("C1", status=SUCCESS, pier_count=8, score=0.8,
                         feasible=True, metrics={"guide_combined": 10.0}),
            CaseSnapshot("C2", status=FAILED, error_code="X", error_message="fail"),
        ]
        tab.on_snapshot(snap)
        self.assertEqual(tab.table.rowCount(), 2)
        self.assertEqual(tab.table.columnCount(), 14)
        self.assertEqual(tab.lbl_counts.text().count("失败"), 1)
        self.assertIn("等待自动优化汇总推荐", tab.lbl_reco_state.text())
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

    def test_freeze_stops_timer_and_resume_restarts(self):
        from src.CoordinateGeneration.monitoring.poller import ProgressPoller

        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "T-POLL-F", ["C1"])
            poller = ProgressPoller(interval_ms=60000)
            self.addCleanup(poller.shutdown)
            poller.watch("T-POLL-F", d)
            self.assertTrue(poller._timer.isActive())
            poller.freeze()
            self.assertFalse(poller._timer.isActive())
            self.assertEqual(poller._task_id, "T-POLL-F")  # 目标保留，可恢复
            poller.resume()
            self.assertTrue(poller._timer.isActive())
            poller.shutdown()


class TestMonitorPollingFreeze(unittest.TestCase):
    """优化结束后不再反复扫描：更新时间停在最后一次快照，不随轮询跳动。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from src.CoordinateGeneration.qt_runtime import configure_qt_environment
        configure_qt_environment()
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_terminal_snapshot_freezes_polling_and_keeps_update_time(self):
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        from src.CoordinateGeneration.monitoring.progress_model import (
            CaseSnapshot, TaskSnapshot, QUEUED, SUCCESS,
        )
        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "T-DONE", ["C1", "C2"])
            tab = MonitorTab(output_dir=d)
            self.addCleanup(tab._poller.shutdown)
            tab.watch("T-DONE", d)
            self.assertTrue(tab._poller._timer.isActive())

            # 未完成：继续轮询，更新时间随扫描刷新
            running = TaskSnapshot(
                task_id="T-DONE", found_request=True, found_response=False,
                scanned_at="2026-12-29T09:00:00",
                cases=[CaseSnapshot("C1", status=SUCCESS),
                       CaseSnapshot("C2", status=QUEUED)])
            tab.on_snapshot(running)
            self.assertTrue(tab._poller._timer.isActive())
            self.assertEqual(tab.lbl_update.text(), "更新：2026-12-29T09:00:00")

            # 全部 case 出终态：自动冻结轮询，更新时间停在最后一份快照
            done = TaskSnapshot(
                task_id="T-DONE", found_request=True, found_response=True,
                scanned_at="2026-12-29T09:02:30",
                cases=[CaseSnapshot("C1", status=SUCCESS),
                       CaseSnapshot("C2", status=SUCCESS)])
            tab.on_snapshot(done)
            self.assertFalse(tab._poller._timer.isActive())
            self.assertEqual(tab._poller._task_id, "T-DONE")
            self.assertEqual(tab.lbl_update.text(), "更新：2026-12-29T09:02:30")

            # 手动暂停/恢复与重新监视新任务均可再启动轮询
            tab.resume_polling()
            self.assertTrue(tab._poller._timer.isActive())
            tab.freeze_polling()
            self.assertFalse(tab._poller._timer.isActive())
            _write_request(d, "T-DONE2", ["C1"])
            tab.watch("T-DONE2", d)
            self.assertTrue(tab._poller._timer.isActive())
            tab._poller.shutdown()


class TestMonitorCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from src.CoordinateGeneration.qt_runtime import configure_qt_environment
        configure_qt_environment()
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_reco_placeholder_shows_progress_before_finish(self):
        from PyQt5.QtWidgets import QGroupBox
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        from src.CoordinateGeneration.monitoring.progress_model import (
            CaseSnapshot, TaskSnapshot, QUEUED,
        )
        tab = MonitorTab()
        self.addCleanup(tab._poller.shutdown)
        self.assertFalse(tab.reco_group.isHidden())
        self.assertEqual(tab.lbl_reco_state.text(), "尚未开始自动优化")
        self.assertEqual(tab.reco_progress.value(), 0)
        self.assertTrue(tab.reco_compare.isHidden())
        self.assertFalse(tab.lbl_reco_placeholder.isHidden())
        for card in tab.reco_cards:
            self.assertEqual(card["frame"].objectName(), "reco_card_placeholder")
            self.assertEqual(card["reason"].text(), "")
            self.assertTrue(card["reason"].isHidden())

        root = tab._content.layout()
        detail = tab.findChild(QGroupBox, "detail_group")
        compare = tab.findChild(QGroupBox, "compare_group")
        self.assertIsNotNone(detail)
        self.assertIsNotNone(compare)
        self.assertEqual(tab.reco_group.title(), "推荐方案")
        self.assertEqual(detail.title(), "方案明细")
        self.assertIsNone(tab.findChild(QGroupBox, "sketch_group"))
        self.assertLess(root.indexOf(tab.reco_group), root.indexOf(tab.tables_row))
        self.assertEqual(tab.tables_row.indexOf(compare) + 1,
                         tab.tables_row.indexOf(detail))
        for card, sketch in zip(tab.reco_cards, tab.scheme_sketches):
            self.assertIs(sketch.parent(), card["frame"])
            self.assertIs(card["sketch"], sketch)
            self.assertIsNone(sketch._scheme)
            self.assertIn("等待计算", sketch._placeholder)

        snap = TaskSnapshot(task_id="T-RECO", found_request=True, cases=[
            CaseSnapshot("C1", status=SUCCESS, pier_count=8, score=0.9, feasible=True),
            CaseSnapshot("C2", status=QUEUED),
        ])
        tab.on_snapshot(snap)
        self.assertIn("当前代计算中", tab.lbl_reco_state.text())
        self.assertIn("1 / 2", tab.lbl_reco_state.text())
        self.assertEqual(tab.reco_progress.value(), 50)

        done = TaskSnapshot(task_id="T-RECO", found_request=True, cases=[
            CaseSnapshot("C1", status=SUCCESS, pier_count=8, score=0.9, feasible=True),
        ])
        tab.on_snapshot(done)
        self.assertIn("等待自动优化汇总推荐", tab.lbl_reco_state.text())
        self.assertEqual(tab.reco_progress.value(), 100)

    def test_recommendation_cards_and_metric_comparison(self):
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        from src.CoordinateGeneration.optimization.config import (
            default_fitness_config,
        )
        tab = MonitorTab()
        self.addCleanup(tab._poller.shutdown)
        cfg = default_fitness_config()
        first = cfg["metrics"][0]
        key, limit = first["key"], first["limit_mpa"]
        def _piers(xs, permanent_xs=()):
            pts = [
                {"x": x, "y": y, "pier_type": "temporary"}
                for x in xs for y in (15.8, -15.8)
            ]
            pts += [
                {"x": x, "y": y, "pier_type": "permanent"}
                for x in permanent_xs for y in (15.8, -15.8)
            ]
            return pts

        payload = {
            "generations": 4,
            "stop_reason": "早停",
            "recommendation_path": "exports/Recommended_X.json",
            "fitness_config": cfg,
            "schemes": [
                {"label": "推荐方案", "reason": "力学好且墩最少",
                 "pier_count": 8, "fitness": 0.85, "spacing_spread": 1.6,
                 "indicators": {key: 200.0},
                 "piers": _piers([20, 50, 80, 110], (70,))},
                {"label": "力学最优", "reason": "六项应力综合适应度最低",
                 "pier_count": 10, "fitness": 0.80, "spacing_spread": 1.2,
                 "indicators": {key: limit + 25.0},
                 "piers": _piers([15, 35, 55, 75, 95], (70,))},
                {"label": "支墩最少", "reason": "临时支墩数量最少",
                 "pier_count": 6, "fitness": 0.90, "spacing_spread": 2.0,
                 "indicators": {key: limit * 0.98},
                 "piers": _piers([25, 65, 105], (70,))},
            ],
        }
        tab.set_recommendation(payload)
        self.assertFalse(tab.reco_group.isHidden())
        self.assertEqual(tab.reco_cards[0]["frame"].objectName(),
                         "reco_card_primary")
        self.assertIn("8 个", tab.reco_cards[0]["kpi"].text())
        for card in tab.reco_cards:
            self.assertFalse(card["reason"].isHidden())
            self.assertTrue(card["reason"].text())
            self.assertNotIn("自动优化完成后显示", card["reason"].text())
        self.assertNotIn(".json", tab.lbl_reco_reason.text())
        self.assertEqual(tab.reco_compare.rowCount(), 6)
        self.assertIn("余量 +75.0", tab.reco_compare.item(0, 2).text())
        self.assertIn("余量 -25.0", tab.reco_compare.item(0, 3).text())
        self.assertNotEqual(
            tab.reco_compare.item(0, 2).foreground().color(),
            tab.reco_compare.item(0, 3).foreground().color())
        self.assertIn("占位", tab.lbl_reco_limit_note.text())
        self.assertTrue(tab.reco_status_widget.isHidden())
        self.assertTrue(tab.lbl_reco_placeholder.isHidden())
        self.assertFalse(tab.reco_compare.isHidden())

        # 三张布置简图分别对应三方案，且共用同一 X 坐标域
        self.assertEqual(len(tab.scheme_sketches), 3)
        for index, sketch in enumerate(tab.scheme_sketches):
            self.assertEqual(sketch._scheme, payload["schemes"][index])
            self.assertEqual(sketch._domain, (15.0, 110.0))
        tab.repaint()

        from src.CoordinateGeneration.monitoring.progress_model import (
            CaseSnapshot, TaskSnapshot, QUEUED,
        )
        tab.on_snapshot(TaskSnapshot(
            task_id="T-AFTER", found_request=True,
            cases=[CaseSnapshot("C1", status=QUEUED)]))
        self.assertIn("8 个", tab.reco_cards[0]["kpi"].text())

    def test_sketch_paint_event_has_no_undefined_or_unbound_names(self):
        """静态检查 paintEvent 无漏导入全局量、无先引用后赋值，防止运行期报错。"""
        import ast
        import builtins
        import inspect
        import symtable
        import textwrap
        from src.CoordinateGeneration.monitoring import monitor_tab

        source = textwrap.dedent(
            inspect.getsource(monitor_tab.SchemeSketchWidget.paintEvent))
        table = symtable.symtable(source, "<sketch>", "exec")
        func_sym = next(child for child in table.get_children()
                        if child.get_name() == "paintEvent")
        used_globals = {
            sym.get_name() for sym in func_sym.get_symbols()
            if sym.is_referenced() and sym.is_global()
        }
        global_names = set(vars(monitor_tab)) | set(dir(builtins))
        self.assertEqual(sorted(used_globals - global_names), [])

        local_names = {
            sym.get_name() for sym in func_sym.get_symbols()
            if sym.is_local() and not sym.is_parameter()
        }
        fn = ast.parse(source).body[0]
        assigned: set[str] = set()
        unbound: list[str] = []

        def add_targets(target):
            if isinstance(target, ast.Name):
                assigned.add(target.id)
            elif isinstance(target, (ast.Tuple, ast.List)):
                for elt in target.elts:
                    add_targets(elt)

        def check_expr(expr):
            if expr is None:
                return
            # 推导式内部变量属于独立作用域，不应视为外层未绑定名
            comp_bound = set()
            for node in ast.walk(expr):
                if isinstance(node, (ast.ListComp, ast.SetComp,
                                     ast.DictComp, ast.GeneratorExp)):
                    for gen in node.generators:
                        add_comp_target(gen.target, comp_bound)
            for node in ast.walk(expr):
                if (isinstance(node, ast.Name)
                        and isinstance(node.ctx, ast.Load)
                        and node.id in local_names
                        and node.id not in assigned
                        and node.id not in comp_bound):
                    unbound.append(node.id)

        def add_comp_target(target, bucket):
            if isinstance(target, ast.Name):
                bucket.add(target.id)
            elif isinstance(target, (ast.Tuple, ast.List)):
                for elt in target.elts:
                    add_comp_target(elt, bucket)

        def walk_stmts(stmts):
            nonlocal assigned
            for stmt in stmts:
                if isinstance(stmt, ast.Assign):
                    check_expr(stmt.value)
                    for target in stmt.targets:
                        add_targets(target)
                elif isinstance(stmt, ast.For):
                    check_expr(stmt.iter)
                    add_targets(stmt.target)
                    walk_stmts(stmt.body)
                elif isinstance(stmt, ast.If):
                    check_expr(stmt.test)
                    before = set(assigned)
                    walk_stmts(stmt.body)
                    after_body = set(assigned)
                    assigned = set(before)
                    walk_stmts(stmt.orelse)
                    assigned = after_body | set(assigned)
                else:
                    for child in ast.iter_child_nodes(stmt):
                        if isinstance(child, ast.expr):
                            check_expr(child)

        walk_stmts(fn.body)
        self.assertEqual(unbound, [])

    def test_startup_keeps_detail_table_empty_and_export_in_header(self):
        """启动时不得自动监视旧任务；导出按钮位于顶部一行，无需滚动。"""
        from unittest import mock
        from src.CoordinateGeneration.monitoring import monitor_tab as mm
        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "OLD-TASK", ["C1"])
            with mock.patch.object(mm, "list_tasks", return_value=["OLD-TASK"]), \
                    mock.patch.object(mm, "default_exchange_dir", return_value=Path(d)):
                tab = mm.MonitorTab()
            self.addCleanup(tab._poller.shutdown)
            self.assertEqual(tab.cb_task.count(), 1)
            self.assertEqual(tab.table.rowCount(), 0)
            self.assertEqual(tab.lbl_status.text(), "未选择任务")
            self.assertIsNone(tab._poller._task_id)
            self.assertTrue(tab.lbl_warn.isHidden())

            root = tab._content.layout()
            header_layout = next(
                root.itemAt(i).layout()
                for i in range(root.count())
                if root.itemAt(i).layout() is not None
                and root.itemAt(i).layout().indexOf(tab.b_refresh) >= 0
            )
            self.assertGreaterEqual(header_layout.indexOf(tab.b_export), 0)

            tab._on_task_activated()
            self.assertEqual(tab._poller._task_id, "OLD-TASK")

    def test_combo_groups_generation_tasks_and_watches_latest(self):
        """下拉框按批次归并逐代任务，选择批次时监视该批次最新一代。"""
        from unittest import mock
        from src.CoordinateGeneration.monitoring import monitor_tab as mm
        tasks = [
            "BATCH-A-G002", "BATCH-A-G001", "BATCH-A-G000", "BATCH-B-G001",
        ]
        with tempfile.TemporaryDirectory() as d:
            _write_request(d, "BATCH-A-G002", ["C1"])
            _write_request(d, "BATCH-B-G001", ["C1"])
            with mock.patch.object(mm, "list_tasks", return_value=tasks), \
                    mock.patch.object(mm, "default_exchange_dir", return_value=Path(d)):
                tab = mm.MonitorTab()
            self.addCleanup(tab._poller.shutdown)
            self.assertEqual(tab.cb_task.count(), 2)
            self.assertEqual(
                [tab.cb_task.itemText(i) for i in range(2)],
                ["BATCH-A", "BATCH-B"],
            )
            self.assertIsNone(tab._poller._task_id)

            tab._on_task_activated()
            self.assertEqual(tab._poller._task_id, "BATCH-A-G002")

            tab.watch("BATCH-B-G001")
            self.assertEqual(tab.cb_task.currentText(), "BATCH-B")
            self.assertEqual(tab._poller._task_id, "BATCH-B-G001")

    def test_page_min_height_fits_without_outer_scroll(self):
        """压缩卡片与两表高度，使首屏最小高度不超过常见窗口可视高度。"""
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        tab = MonitorTab()
        self.addCleanup(tab._poller.shutdown)
        self.assertLessEqual(tab._content.minimumSizeHint().height(), 540)

    def test_detail_table_columns_fill_width(self):
        """宽度足够时铺满；宽度不足时列宽不得小于表头文字所需宽度。"""
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        tab = MonitorTab()
        self.addCleanup(tab._poller.shutdown)
        header = tab.table.horizontalHeader()
        # 六项指标表头必须使用正式名称，避免「导梁组合 / 主梁剪切」之类简称
        for column in range(5, 11):
            self.assertTrue(
                tab.table.horizontalHeaderItem(column).text().endswith("应力"))
        header.resize(1400, 30)
        header._fill_width()
        self.assertEqual(
            sum(header.sectionSize(i) for i in range(header.count())), 1400)
        self.assertGreater(header.sectionSize(header.count() - 1), 32)
        header.resize(700, 30)
        header._fill_width()
        for column in range(header.count()):
            self.assertGreaterEqual(
                header.sectionSize(column),
                max(header.sectionSizeHint(column),
                    header.minimumSectionSize()))

    def test_selection_shows_specific_failure(self):
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        from src.CoordinateGeneration.monitoring.progress_model import (
            CaseSnapshot, TaskSnapshot,
        )
        tab = MonitorTab()
        self.addCleanup(tab._poller.shutdown)
        snap = TaskSnapshot(task_id="T-FAIL", found_request=True, cases=[
            CaseSnapshot("C1", status=FAILED, error_code="E1",
                         error_message="第一项失败"),
            CaseSnapshot("C2", status=FAILED, error_code="E2",
                         error_message="第二项失败"),
        ])
        tab.on_snapshot(snap)
        self.assertIn("C1", tab.lbl_error.text())
        tab.table.selectRow(1)
        self.assertIn("C2", tab.lbl_error.text())
        self.assertIn("第二项失败", tab.lbl_error.text())

    def test_recommendation_shows_relaxation_warning(self):
        """推荐结果带降级警示时必须显式展示，正常结果不显示。"""
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        tab = MonitorTab()
        self.addCleanup(tab._poller.shutdown)
        self.assertTrue(tab.lbl_reco_warning.isHidden())
        payload = {
            "generations": 2,
            "stop_reason": "早停",
            "pool_warnings": [
                "第 2 段受禁区限制无法布设临时墩，已放宽为该段不布墩",
                "间距极差容许值 10.00 m 无可行解，已自动放宽",
            ],
            "schemes": [{"label": "推荐方案", "reason": "力学好且墩最少",
                         "pier_count": 8, "fitness": 0.85,
                         "spacing_spread": 141.94, "indicators": {},
                         "piers": []}],
        }
        tab.set_recommendation(payload)
        self.assertFalse(tab.lbl_reco_warning.isHidden())
        self.assertIn("自动放宽", tab.lbl_reco_warning.text())
        self.assertIn("第 2 段", tab.lbl_reco_warning.text())
        self.assertIn("10.00 m", tab.lbl_reco_warning.text())

        payload["pool_warnings"] = []
        tab.set_recommendation(payload)
        self.assertTrue(tab.lbl_reco_warning.isHidden())

        payload["pool_warnings"] = ["已放宽"]
        tab.set_recommendation(payload)
        tab._show_reco_placeholder("尚未开始自动优化", 0)
        self.assertTrue(tab.lbl_reco_warning.isHidden())

    def test_view_generation_combo_switches_detail_table(self):
        """方案明细可按代查看：默认最新实时刷新，历史代冻结，选回恢复。"""
        from unittest import mock
        from src.CoordinateGeneration.monitoring import monitor_tab as mm
        from src.CoordinateGeneration.monitoring.progress_model import build_snapshot
        tasks = ["BATCH-X-G003", "BATCH-X-G002", "BATCH-X-G001", "SOLO"]
        with tempfile.TemporaryDirectory() as d:
            for task, cases in (
                ("BATCH-X-G001", ["C1-A"]),
                ("BATCH-X-G002", ["C2-A", "C2-B"]),  # 缺响应文件（模拟未完成）
                ("BATCH-X-G003", ["C3-A", "C3-B", "C3-C"]),
            ):
                _write_request(d, task, cases)
                if task != "BATCH-X-G002":
                    _write_response(d, task, cases)
            _write_request(d, "SOLO", ["CS-A"])
            _write_response(d, "SOLO", ["CS-A"])
            with mock.patch.object(mm, "list_tasks", return_value=tasks):
                tab = mm.MonitorTab()
            self.addCleanup(tab._poller.shutdown)
            self.assertTrue(tab.gen_row.isHidden())

            tab.watch("BATCH-X-G003", d)
            self.assertFalse(tab.gen_row.isHidden())
            items = [tab.cb_generation.itemText(i)
                     for i in range(tab.cb_generation.count())]
            self.assertEqual(items, ["第 3 代（最新）", "第 2 代", "第 1 代"])
            self.assertEqual(tab.cb_generation.currentIndex(), 0)
            self.assertLessEqual(tab._content.minimumSizeHint().height(), 540)

            tab.on_snapshot(build_snapshot("BATCH-X-G003", d))
            self.assertEqual(tab.table.rowCount(), 3)
            self.assertIn("实时刷新", tab.lbl_gen_view.text())

            # 切到历史代：表格换成该代，标签标注历史
            tab.cb_generation.setCurrentIndex(2)
            tab._on_generation_activated()
            self.assertEqual(tab.table.rowCount(), 1)
            self.assertEqual(tab.table.item(0, 0).text(), "C1-A")
            self.assertIn("历史视图", tab.lbl_gen_view.text())
            self.assertIn("共 3 代", tab.lbl_gen_view.text())

            # 轮询继续推送最新代快照时不得覆盖历史代视图，状态行照常更新
            newer = build_snapshot("BATCH-X-G003", d)
            newer.cases = newer.cases[:1]
            tab.on_snapshot(newer)
            self.assertEqual(tab.table.rowCount(), 1)
            self.assertEqual(tab.table.item(0, 0).text(), "C1-A")
            self.assertIn("BATCH-X-G003", tab.lbl_status.text())

            # 缺响应文件的历史代：提示缺失，仍显示排队中的 case
            tab.show_generation("BATCH-X-G002")
            self.assertEqual(tab.table.rowCount(), 2)
            self.assertIn("响应文件缺失", tab.lbl_gen_view.text())

            # 选回最新代：立即恢复实时数据
            tab.cb_generation.setCurrentIndex(0)
            tab._on_generation_activated()
            self.assertFalse(tab._viewing_history)
            self.assertEqual(tab.table.rowCount(), 1)  # 最近一次快照 newer
            tab.on_snapshot(build_snapshot("BATCH-X-G003", d))
            self.assertEqual(tab.table.rowCount(), 3)
            self.assertIn("实时刷新", tab.lbl_gen_view.text())

            # 单任务批次：查看代整行隐藏
            tab.watch("SOLO", d)
            self.assertTrue(tab.gen_row.isHidden())
            self.assertEqual(tab.cb_generation.count(), 0)
            # 先在临时目录生命周期结束前停掉轮询，避免 Windows 上文件句柄占用导致清理报错
            tab._poller.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
