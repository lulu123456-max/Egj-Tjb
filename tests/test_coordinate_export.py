# -*- coding: utf-8 -*-
"""导出方案坐标测试：坐标编号 / CSV / JSON / 对话框 / 监控页按钮与历史结果载入。"""
from __future__ import annotations

import csv
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.monitoring import coordinate_export as ce  # noqa: E402


def make_payload(batch_id="BATCH-A"):
    """三个方案：推荐（含重复标注）/ 力学最优 / 支墩最少；永久墩 F01、F02。"""
    permanent = [
        {"x": 385.118, "y": 15.8, "pier_type": "permanent"},
        {"x": 385.118, "y": -15.8, "pier_type": "permanent"},
    ]

    def piers(temp_xs, include_perm=True):
        pts = [
            {"x": x, "y": y, "pier_type": "temporary"}
            for x in temp_xs for y in (-15.8, 15.8)
        ]
        if include_perm:
            pts += [
                dict(item, pier_id="F{:02d}".format(i))
                for i, item in enumerate(permanent, start=1)
            ]
        return pts

    return {
        "batch_id": batch_id,
        "generations": 3,
        "stop_reason": "早停",
        "permanent_piers": permanent,
        "schemes": [
            {
                "label": "推荐方案", "reason": "力学好且墩数最少",
                "pier_count": 4, "fitness": 0.85, "spacing_spread": 1.6,
                "a": 15.8, "xs": [50.0, 20.0], "indicators": {},
                "piers": piers([50.0, 20.0]),
            },
            {
                "label": "力学最优", "reason": "六项综合适应度最低",
                "pier_count": 6, "fitness": 0.80, "spacing_spread": 1.2,
                "a": 15.8, "xs": [15.0, 35.0, 75.0], "indicators": {},
                "piers": piers([15.0, 35.0, 75.0]),
            },
            {
                "label": "支墩最少",
                "reason": "临时支墩数量最少；与「推荐方案」相同",
                "pier_count": 4, "fitness": 0.90, "spacing_spread": 1.6,
                "a": 15.8, "xs": [50.0, 20.0], "indicators": {},
                "piers": piers([50.0, 20.0]),
            },
        ],
    }


class TestCoordinateExportModel(unittest.TestCase):
    def test_build_coordinates_ids_columns_and_rounding(self):
        payload = make_payload()
        built = ce.build_coordinates(payload, [0])
        self.assertEqual(len(built), 1)
        scheme = built[0]
        self.assertEqual(scheme["label"], "推荐方案")
        self.assertEqual(scheme["xs"], [20.0, 50.0])
        self.assertEqual(scheme["a"], 15.8)
        self.assertEqual(scheme["fitness"], 0.85)
        temp = scheme["temporary_piers"]
        self.assertEqual([p["id"] for p in temp], ["T01", "T02", "T03", "T04"])
        self.assertEqual([p["column"] for p in temp], [1, 1, 2, 2])
        self.assertEqual([(p["x"], p["y"]) for p in temp], [
            (20.0, -15.8), (20.0, 15.8), (50.0, -15.8), (50.0, 15.8),
        ])
        perm = scheme["permanent_piers"]
        self.assertEqual([p["id"] for p in perm], ["F01", "F02"])
        self.assertEqual(perm[0], {"id": "F01", "x": 385.118, "y": 15.8})

        no_perm = ce.build_coordinates(payload, [0], include_permanent=False)[0]
        self.assertEqual(no_perm["permanent_piers"], [])
        self.assertEqual(len(no_perm["temporary_piers"]), 4)

    def test_fallback_from_xs_and_payload_permanent(self):
        """方案内只有临时墩/缺坐标时，可从 xs±a 与 payload.permanent_piers 兜底。"""
        payload = make_payload()
        scheme = {
            "label": "兜底", "a": 12.5, "xs": [10.0, 30.0], "piers": [],
        }
        built = ce.build_scheme_coordinates(scheme, 0, True, payload)
        self.assertEqual(
            [(p["x"], p["y"]) for p in built["temporary_piers"]],
            [(10.0, -12.5), (10.0, 12.5), (30.0, -12.5), (30.0, 12.5)])
        self.assertEqual(len(built["permanent_piers"]), 2)
        self.assertEqual(built["permanent_piers"][0]["id"], "F01")

        # 方案 piers 只有临时墩时也回退到 payload 永久墩
        only_temp = {"label": "仅临时", "a": 12.5,
                     "piers": [{"x": 10.0, "y": -12.5, "pier_type": "temporary"}]}
        built = ce.build_scheme_coordinates(only_temp, 0, True, payload)
        self.assertEqual(len(built["permanent_piers"]), 2)
        self.assertEqual(len(built["temporary_piers"]), 1)

    def test_summary_and_duplicate_note(self):
        payload = make_payload()
        first = ce.scheme_summary(payload["schemes"][0], payload)
        self.assertEqual(first["column_count"], 2)
        self.assertEqual(first["temporary_count"], 4)
        self.assertEqual(first["permanent_count"], 2)
        self.assertIsNone(first["duplicate_of"])
        third = ce.scheme_summary(payload["schemes"][2], payload)
        self.assertEqual(third["duplicate_of"], "推荐方案")

    def test_csv_export_and_read_back(self):
        payload = make_payload()
        with tempfile.TemporaryDirectory() as d:
            path = ce.export_coordinates(
                payload, [0, 2], Path(d) / "coords.csv", "csv", True)
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            with path.open(encoding="utf-8-sig", newline="") as fp:
                rows = list(csv.reader(fp))
            self.assertEqual(rows[0], ce.CSV_HEADER)
            self.assertEqual(len(rows) - 1, (4 + 2) * 2)
            self.assertEqual(rows[1], [
                "推荐方案", "临时墩", "T01", "1", "20.000", "-15.800"])
            self.assertEqual(rows[5], [
                "推荐方案", "永久墩", "F01", "—", "385.118", "15.800"])
            self.assertEqual(rows[7][0], "支墩最少")
            self.assertEqual(rows[7][2], "T01")

    def test_json_export_structure(self):
        payload = make_payload()
        with tempfile.TemporaryDirectory() as d:
            path = ce.export_coordinates(
                payload, [1], Path(d) / "coords.json", "json", False)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["batch_id"], "BATCH-A")
            self.assertEqual(data["unit"], "m")
            self.assertIn("exported_at", data)
            self.assertEqual(len(data["schemes"]), 1)
            scheme = data["schemes"][0]
            self.assertEqual(scheme["label"], "力学最优")
            self.assertEqual(scheme["permanent_piers"], [])
            self.assertEqual(len(scheme["temporary_piers"]), 6)
            self.assertEqual(scheme["temporary_piers"][0]["column"], 1)

    def test_export_requires_valid_selection(self):
        payload = make_payload()
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):
                ce.export_coordinates(payload, [], Path(d) / "x.csv")
            with self.assertRaises(ValueError):
                ce.export_coordinates(payload, [9], Path(d) / "x.csv")
            self.assertFalse((Path(d) / "x.csv").exists())

    def test_default_filename(self):
        payload = make_payload("BATCH-X")
        name = ce.default_filename(payload, "csv")
        self.assertTrue(name.startswith("方案坐标_BATCH-X_"))
        self.assertTrue(name.endswith(".csv"))
        self.assertTrue(ce.default_filename(payload, "json").endswith(".json"))


class _QtCase(unittest.TestCase):
    def setUp(self):
        from PyQt5.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])


class TestExportDialog(_QtCase):
    def test_dialog_defaults_and_selection_state(self):
        from src.CoordinateGeneration.monitoring.monitor_tab import (
            ExportCoordinatesDialog,
        )
        payload = make_payload()
        dialog = ExportCoordinatesDialog(payload)
        self.assertEqual(dialog.selected_indices(), [0])
        self.assertTrue(dialog.b_ok.isEnabled())
        self.assertTrue(dialog.include_permanent())
        self.assertEqual(dialog.fmt(), "csv")
        self.assertIn("2 列", dialog._checks[0].text())
        self.assertIn("布局相同", dialog._checks[2].text())
        self.assertNotIn("布局相同", dialog._checks[1].text())

        dialog._checks[0].setChecked(False)
        self.assertFalse(dialog.b_ok.isEnabled())
        dialog._checks[1].setChecked(True)
        dialog._checks[2].setChecked(True)
        self.assertTrue(dialog.b_ok.isEnabled())
        self.assertEqual(dialog.selected_indices(), [1, 2])

        dialog.cb_format.setCurrentIndex(1)
        self.assertEqual(dialog.fmt(), "json")
        dialog.cb_permanent.setChecked(False)
        self.assertFalse(dialog.include_permanent())

    def test_dialog_without_permanent_piers_disables_checkbox(self):
        from src.CoordinateGeneration.monitoring.monitor_tab import (
            ExportCoordinatesDialog,
        )
        payload = make_payload()
        payload["permanent_piers"] = []
        for scheme in payload["schemes"]:
            scheme["piers"] = [p for p in scheme["piers"]
                               if p.get("pier_type") != "permanent"]
        dialog = ExportCoordinatesDialog(payload)
        self.assertFalse(dialog.cb_permanent.isEnabled())
        self.assertFalse(dialog.include_permanent())


class TestMonitorTabExport(_QtCase):
    def _make_tab(self, output_dir):
        from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab
        tab = MonitorTab(output_dir=output_dir)
        self.addCleanup(tab._poller.shutdown)
        return tab

    def test_button_state_and_csv_export(self):
        from PyQt5.QtWidgets import QDialog
        from src.CoordinateGeneration.monitoring import monitor_tab as mm
        with tempfile.TemporaryDirectory() as d:
            tab = self._make_tab(d)
            self.assertFalse(tab.b_export_coords.isEnabled())
            payload = make_payload()
            tab.set_recommendation(payload)
            self.assertTrue(tab.b_export_coords.isEnabled())

            target = Path(d) / "out" / "coords.csv"
            fake_dialog = mock.Mock()
            fake_dialog.exec_.return_value = QDialog.Accepted
            fake_dialog.selected_indices.return_value = [0, 1]
            fake_dialog.fmt.return_value = "csv"
            fake_dialog.include_permanent.return_value = True
            with mock.patch.object(mm, "ExportCoordinatesDialog",
                                   return_value=fake_dialog), \
                    mock.patch.object(mm.QFileDialog, "getSaveFileName",
                                      return_value=(str(target), "")) as save_dlg, \
                    mock.patch.object(mm.QMessageBox, "information") as info, \
                    mock.patch.object(mm.QMessageBox, "warning") as warn:
                tab.export_coordinates()
            self.assertFalse(warn.called)
            self.assertTrue(info.called)
            self.assertTrue(target.is_file())
            self.assertIn("已导出 14 行坐标", info.call_args[0][2])
            self.assertIn("推荐方案、力学最优", info.call_args[0][2])
            # 默认文件名以 exports 输出目录 + 方案坐标_批次 开头
            default_path = save_dlg.call_args[0][2]
            self.assertIn("方案坐标_BATCH-A_", default_path)
            self.assertTrue(default_path.endswith(".csv"))
            with target.open(encoding="utf-8-sig", newline="") as fp:
                rows = list(csv.reader(fp))
            self.assertEqual(len(rows) - 1, 14)
            self.assertEqual(rows[1][0], "推荐方案")
            self.assertEqual(rows[7][0], "力学最优")

            # 取消保存对话框不写文件、不弹完成提示
            info.reset_mock()
            with mock.patch.object(mm, "ExportCoordinatesDialog",
                                   return_value=fake_dialog), \
                    mock.patch.object(mm.QFileDialog, "getSaveFileName",
                                      return_value=("", "")), \
                    mock.patch.object(mm.QMessageBox, "information") as info:
                tab.export_coordinates()
            self.assertFalse(info.called)

    def test_json_export_appends_missing_suffix(self):
        from PyQt5.QtWidgets import QDialog
        from src.CoordinateGeneration.monitoring import monitor_tab as mm
        with tempfile.TemporaryDirectory() as d:
            tab = self._make_tab(d)
            payload = make_payload()
            tab.set_recommendation(payload)
            fake_dialog = mock.Mock()
            fake_dialog.exec_.return_value = QDialog.Accepted
            fake_dialog.selected_indices.return_value = [1]
            fake_dialog.fmt.return_value = "json"
            fake_dialog.include_permanent.return_value = False
            target = Path(d) / "coords"  # 用户未写后缀
            with mock.patch.object(mm, "ExportCoordinatesDialog",
                                   return_value=fake_dialog), \
                    mock.patch.object(mm.QFileDialog, "getSaveFileName",
                                      return_value=(str(target), "")) as save_dlg, \
                    mock.patch.object(mm.QMessageBox, "information"):
                tab.export_coordinates()
            written = Path(str(target) + ".json")
            self.assertTrue(written.is_file())
            data = json.loads(written.read_text(encoding="utf-8"))
            self.assertEqual(data["schemes"][0]["label"], "力学最优")
            self.assertEqual(data["schemes"][0]["permanent_piers"], [])
            self.assertTrue(save_dlg.call_args[0][3].startswith("JSON"))

    def test_export_without_recommendation_prompts(self):
        from src.CoordinateGeneration.monitoring import monitor_tab as mm
        with tempfile.TemporaryDirectory() as d:
            tab = self._make_tab(d)
            with mock.patch.object(mm.QMessageBox, "information") as info:
                tab.export_coordinates()
            self.assertTrue(info.called)
            self.assertIn("尚无推荐方案", info.call_args[0][2])

    def test_load_latest_recommendation_picks_newest_file(self):
        with tempfile.TemporaryDirectory() as d:
            older = Path(d) / "Recommended_BATCH-OLD.json"
            newer = Path(d) / "Recommended_BATCH-NEW.json"
            older.write_text(json.dumps(
                {**make_payload("BATCH-OLD"), "batch_id": "BATCH-OLD"},
                ensure_ascii=False), encoding="utf-8")
            newer.write_text(json.dumps(
                {**make_payload("BATCH-NEW"), "batch_id": "BATCH-NEW"},
                ensure_ascii=False), encoding="utf-8")
            os.utime(older, (1000, 1000))
            os.utime(newer, (2000, 2000))
            tab = self._make_tab(d)
            self.assertFalse(tab.b_export_coords.isEnabled())
            self.assertTrue(tab.load_latest_recommendation())
            self.assertTrue(tab.b_export_coords.isEnabled())
            self.assertEqual(tab._reco_batch, "BATCH-NEW")
            self.assertEqual(tab._reco_payload["batch_id"], "BATCH-NEW")
            self.assertIn("已载入历史推荐结果", tab.lbl_reco_reason.text())
            self.assertIn("Recommended_BATCH-NEW.json",
                          tab.lbl_reco_reason.text())

    def test_load_latest_ignores_broken_files(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "Recommended_BAD.json").write_text(
                "{broken", encoding="utf-8")
            tab = self._make_tab(d)
            self.assertFalse(tab.load_latest_recommendation())
            self.assertFalse(tab.b_export_coords.isEnabled())

    def test_watch_switches_or_clears_loaded_recommendation(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "Recommended_BATCH-A.json").write_text(
                json.dumps(make_payload("BATCH-A"), ensure_ascii=False),
                encoding="utf-8")
            tab = self._make_tab(d)
            self.assertTrue(tab.load_latest_recommendation())
            self.assertEqual(tab._reco_batch, "BATCH-A")

            # 监视同批次任务：保留已载入结果
            with mock.patch.object(tab._poller, "watch"):
                tab.watch("BATCH-A-G002")
            self.assertEqual(tab._reco_batch, "BATCH-A")
            self.assertTrue(tab.b_export_coords.isEnabled())

            # 切到无推荐结果的其它批次：回到占位并禁用导出
            with mock.patch.object(tab._poller, "watch"):
                tab.watch("BATCH-B-G001")
            self.assertIsNone(tab._reco_batch)
            self.assertFalse(tab.b_export_coords.isEnabled())
            self.assertFalse(tab._has_recommendation)

            # 目标批次已有保存结果时，watch 自动载入该批次结果
            (Path(d) / "Recommended_BATCH-C.json").write_text(
                json.dumps(make_payload("BATCH-C"), ensure_ascii=False),
                encoding="utf-8")
            with mock.patch.object(tab._poller, "watch"):
                tab.watch("BATCH-C-G001")
            self.assertEqual(tab._reco_batch, "BATCH-C")
            self.assertTrue(tab.b_export_coords.isEnabled())

    def test_load_recommendation_for_missing_or_corrupt_batch(self):
        with tempfile.TemporaryDirectory() as d:
            tab = self._make_tab(d)
            self.assertFalse(tab.load_recommendation_for_batch("NOPE"))
            (Path(d) / "Recommended_BROKEN.json").write_text(
                json.dumps({"batch_id": "BROKEN", "schemes": []}),
                encoding="utf-8")
            self.assertFalse(tab.load_recommendation_for_batch("BROKEN"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
