# -*- coding: utf-8 -*-
"""B 侧 MetricTrace 解析与「查看方案细节」弹窗测试。"""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.monitoring import metric_trace as mt  # noqa: E402

SAMPLE = ROOT / "examples" / "metric_trace_sample_20261229.jsonl"


def make_trace(case_id="G0001_I001", *, distance=41.92, pier_id="P01",
               pier_no=1, event="on", value=100.0):
    metrics = {key: value for key in mt.METRIC_KEYS}
    return {
        "trace_version": "1.0",
        "task_id": "BATCH-G001",
        "case_id": case_id,
        "status": "success",
        "units": {"distance": "m", "stress": "MPa"},
        "launch": {"launch_end": 620.5},
        "events": [{
            "seq": 1, "pier_id": pier_id, "pier_no": pier_no,
            "pier_type": "temporary", "event": event,
            "distance": distance, "stage_name": "顶推41.92-上墩",
            "metrics": metrics,
        }],
        "envelope": dict(metrics),
        "error": None,
        "generation": 1,
        "individual_id": 1,
    }


def write_jsonl(path: Path, *rows):
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8")


class TestMetricTraceParsing(unittest.TestCase):
    def test_real_sample_parses_cleanly(self):
        traces, warnings = mt.parse_trace_file(SAMPLE)
        self.assertEqual(warnings, [])
        self.assertEqual(list(traces), ["G0000_I001"])
        trace = traces["G0000_I001"]
        self.assertEqual(len(trace.events), 18)
        self.assertEqual(trace.launch_end, 222.172)
        self.assertEqual(sum(e.event == "on" for e in trace.events), 8)
        self.assertEqual(sum(e.event == "off" for e in trace.events), 10)
        for key in mt.METRIC_KEYS:
            values = [e.metrics[key] for e in trace.events
                      if e.metrics[key] is not None]
            self.assertAlmostEqual(trace.envelope[key], max(values), places=3)
        # 同距离共享工况：18 个事件去重后仅 9 个距离点
        self.assertEqual(len(trace.curve_points("guide_combined")), 9)

    def test_path_mapping_from_case_id(self):
        self.assertEqual(
            mt.trace_path_for_case("runs/exchange", "BATCH", "G0000_I001"),
            Path("runs/exchange/MetricTrace_BATCH.jsonl"))
        self.assertEqual(
            mt.trace_path_for_case("runs/exchange", "BATCH", "G0012_I003"),
            Path("runs/exchange/MetricTrace_BATCH-G012.jsonl"))
        self.assertIsNone(mt.trace_path_for_case("runs/exchange", "BATCH", "BAD"))
        with tempfile.TemporaryDirectory() as d:
            legacy = Path(d) / "MetricTrace_BATCH-G000.jsonl"
            legacy.write_text("", encoding="utf-8")
            self.assertEqual(
                mt.trace_path_for_case(d, "BATCH", "G0000_I001"), legacy)

    def test_bad_and_duplicate_lines_are_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "MetricTrace_BATCH-G001.jsonl"
            good = make_trace("G0001_I001")
            bad = make_trace("G0001_I002")
            bad["envelope"]["guide_combined"] = 999.0
            path.write_text(
                json.dumps(good, ensure_ascii=False) + "\n"
                + json.dumps(bad, ensure_ascii=False) + "\n"
                + "{半行\n"
                + json.dumps(good, ensure_ascii=False) + "\n",
                encoding="utf-8")
            traces, warnings = mt.parse_trace_file(path)
            self.assertEqual(list(traces), ["G0001_I001"])
            self.assertEqual(len(warnings), 3)

    def test_unsupported_version_ignores_whole_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "trace.jsonl"
            row = make_trace()
            row["trace_version"] = "2.0"
            write_jsonl(path, row)
            traces, warnings = mt.parse_trace_file(path)
            self.assertEqual(traces, {})
            self.assertTrue(any("版本" in w for w in warnings))

    def test_order_and_metrics_validation(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "trace.jsonl"
            row = make_trace()
            row["events"][0]["distance"] = 620.5  # 越界
            write_jsonl(path, row)
            traces, warnings = mt.parse_trace_file(path)
            self.assertEqual(traces, {})
            self.assertEqual(len(warnings), 1)

            row = make_trace()
            del row["events"][0]["metrics"]["tie_shear"]
            write_jsonl(path, row)
            traces, warnings = mt.parse_trace_file(path)
            self.assertEqual(traces, {})
            self.assertTrue(any("tie_shear" in w for w in warnings))

    def test_failed_and_unknown_case_rows_are_ignored(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "trace.jsonl"
            failed = make_trace("G0001_I002")
            failed.update(status="failed", events=[], envelope=None)
            write_jsonl(path, failed, make_trace("G0001_I999"))
            traces, warnings = mt.parse_trace_file(
                path, valid_case_ids={"G0001_I001", "G0001_I002"})
            self.assertEqual(traces, {})
            self.assertEqual(len(warnings), 2)

    def test_metric_names_match_fitness_config(self):
        """界面显示名必须与契约 §4.3 / fitness_config 的正式名称一致。"""
        from src.CoordinateGeneration.optimization.config import (
            default_fitness_config,
        )
        expected = {
            metric["key"]: metric["name"]
            for metric in default_fitness_config()["metrics"]
        }
        self.assertEqual(set(mt.METRIC_NAMES), set(mt.METRIC_KEYS))
        self.assertEqual(mt.METRIC_NAMES, expected)
        for key in mt.METRIC_KEYS:
            name = mt.METRIC_NAMES[key]
            self.assertTrue(name.endswith("应力"),
                            "{} 缺少应力后缀：{}".format(key, name))
            self.assertFalse(name.endswith(("组合", "剪切", "剪")),
                             "{} 使用了简称：{}".format(key, name))
            self.assertNotIn("主梁", name)

    def test_exceeds_main_only_warns_on_greater(self):
        traces, _ = mt.parse_trace_file(SAMPLE)
        trace = traces["G0000_I001"]
        self.assertEqual(mt.trace_exceeds_main(trace, {"guide_combined": 121.0}), [])
        warns = mt.trace_exceeds_main(trace, {"guide_combined": 100.0})
        self.assertEqual(len(warns), 1)
        self.assertIn("导梁组合应力", warns[0])

    def test_export_trace_csv(self):
        traces, _ = mt.parse_trace_file(SAMPLE)
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "out.csv"
            rows = mt.export_trace_csv(
                target, [("推荐方案", traces["G0000_I001"])],
                ["guide_combined", "tie_shear"])
            self.assertEqual(rows, 18)
            text = target.read_text(encoding="utf-8-sig")
            lines = text.splitlines()
            self.assertEqual(len(lines), 19)
            self.assertIn("方案,事件序号,顶推距离(m)", lines[0])
            self.assertIn("导梁组合应力(MPa)", lines[0])
            self.assertNotIn("主拱组合应力(MPa)", lines[0])


class TestSchemeDetailDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        from src.CoordinateGeneration.monitoring.scheme_detail_dialog import (
            SchemeDetailDialog,
        )
        self.MonitorTab = MonitorTab
        self.SchemeDetailDialog = SchemeDetailDialog
        self.tmp = tempfile.TemporaryDirectory()
        self.exchange = Path(self.tmp.name) / "exchange"
        self.exchange.mkdir()
        # 三个方案：前两个有轨迹，第三个无轨迹
        raw = json.loads(SAMPLE.read_text(encoding="utf-8").strip())
        raw.update(task_id="BATCH-G001", case_id="G0001_I001", generation=1)
        write_jsonl(self.exchange / "MetricTrace_BATCH-G001.jsonl", raw)
        second = json.loads(json.dumps(raw))
        second.update(task_id="BATCH-G002", case_id="G0002_I001", generation=2)
        for event in second["events"]:
            event["metrics"]["guide_combined"] += 10.0
        second["envelope"]["guide_combined"] += 10.0
        write_jsonl(self.exchange / "MetricTrace_BATCH-G002.jsonl", second)
        self.payload = {
            "batch_id": "BATCH",
            "schemes": [
                {"label": "推荐方案", "case_id": "G0001_I001",
                 "indicators": {"guide_combined": 121.0}, "piers": []},
                {"label": "力学最优", "case_id": "G0002_I001",
                 "indicators": {"guide_combined": 131.0}, "piers": []},
                {"label": "支墩最少", "case_id": "G0003_I001",
                 "indicators": {"guide_combined": 150.0}, "piers": []},
            ],
            "fitness_config": {"metrics": [
                {"key": key, "name": mt.METRIC_NAMES[key], "limit_mpa": 200.0}
                for key in mt.METRIC_KEYS
            ]},
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_monitor_tab_button_placement_and_state(self):
        tab = self.MonitorTab()
        try:
            self.assertEqual(tab.b_view_detail.text(), "查看方案细节")
            self.assertTrue(tab.detail_btn_row.isHidden())
            tab.set_recommendation(self.payload)
            self.assertFalse(tab.detail_btn_row.isHidden())
            # 按钮位于六项力学指标比选分组内，且在表格下方
            compare_group = tab.reco_compare.parentWidget()
            self.assertEqual(compare_group.objectName(), "compare_group")
            self.assertIs(tab.detail_btn_row.parentWidget(), compare_group)
            layout = compare_group.layout()
            self.assertGreater(
                layout.indexOf(tab.detail_btn_row),
                layout.indexOf(tab.reco_compare))
        finally:
            tab._poller.shutdown()

    def test_dialog_single_plot_with_metric_combo(self):
        dlg = self.SchemeDetailDialog(
            self.payload, self.exchange, self.tmp.name)
        try:
            # 默认：仅推荐方案 + 下拉框首项指标 → 绘图区只有一张图
            self.assertEqual(dlg.selected_schemes(), [0])
            self.assertEqual(dlg.selected_metrics(), ["guide_combined"])
            self.assertEqual(len(dlg._plots), 1)
            self.assertEqual(dlg._plots["guide_combined"].metric_key,
                             "guide_combined")
            self.assertEqual(dlg.table_tabs.count(), 1)
            self.assertEqual(dlg.table.rowCount(), 18)
            # 无轨迹的第三方案置灰
            self.assertFalse(dlg._scheme_checks[2].isEnabled())
            self.assertIn("无轨迹", dlg._scheme_checks[2].text())

            # 下拉框列出六项指标，切换后仍只显示单张图，明细表跟随
            self.assertEqual(
                [dlg._metric_combo.itemData(i)
                 for i in range(dlg._metric_combo.count())],
                list(mt.METRIC_KEYS))
            index = dlg._metric_combo.findData("tie_shear")
            dlg._metric_combo.setCurrentIndex(index)
            self.assertEqual(dlg.selected_metrics(), ["tie_shear"])
            self.assertEqual(len(dlg._plots), 1)
            self.assertEqual(dlg._plots["tie_shear"].metric_key, "tie_shear")
            self.assertEqual(dlg.table_tabs.count(), 1)
            self.assertEqual(dlg.table.rowCount(), 18)
            self.assertEqual(dlg.table.horizontalHeaderItem(6).text(),
                             "当前指标(MPa)")

            # 多方案勾选时叠加到同一张图，明细按方案分页而非混排
            dlg._set_schemes([0, 1])
            self.assertEqual(dlg.selected_schemes(), [0, 1])
            self.assertEqual(len(dlg._plots), 1)
            plot = dlg._plots["tie_shear"]
            self.assertEqual(len(plot._series), 2)
            self.assertTrue(plot._focused)
            self.assertEqual(dlg.table_tabs.count(), 2)
            self.assertIn("推荐方案", dlg.table_tabs.tabText(0))
            self.assertIn("力学最优", dlg.table_tabs.tabText(1))
            self.assertEqual(dlg.table_tabs.widget(0).rowCount(), 18)
            self.assertEqual(dlg.table_tabs.widget(1).rowCount(), 18)
            # 图例为图形化线型样例，而非「实线/虚线」文字描述
            self.assertEqual(len(dlg.legend._items), 2)
            self.assertNotIn("实线", dlg.legend._items[0][0])
        finally:
            dlg.close()

    def test_dialog_export_csv_respects_selection(self):
        dlg = self.SchemeDetailDialog(
            self.payload, self.exchange, self.tmp.name)
        try:
            dlg._set_schemes([1])
            dlg._set_metrics(["tie_shear"])
            target = Path(self.tmp.name) / "导出.csv"
            with mock.patch(
                "src.CoordinateGeneration.monitoring.scheme_detail_dialog."
                "QFileDialog.getSaveFileName",
                return_value=(str(target), "CSV 文件 (*.csv)"),
            ), mock.patch(
                "src.CoordinateGeneration.monitoring.scheme_detail_dialog."
                "QMessageBox.information",
            ) as info:
                dlg.export_csv()
            self.assertEqual(info.call_count, 1)
            self.assertIn("18 行", info.call_args[0][2])
            with target.open(encoding="utf-8-sig") as fp:
                rows = list(csv.reader(fp))
            self.assertEqual(len(rows) - 1, 18)
            self.assertEqual(rows[0][0], "方案")
            self.assertEqual(rows[1][0], "力学最优")
            self.assertIn("系梁剪应力(MPa)", rows[0])
            self.assertNotIn("导梁组合应力(MPa)", rows[0])
        finally:
            dlg.close()


if __name__ == "__main__":
    unittest.main()
