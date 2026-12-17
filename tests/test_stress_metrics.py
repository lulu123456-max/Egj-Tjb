# -*- coding: utf-8 -*-
"""M4 BeamStress 解析与六项应力纯计算测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.stress_metrics import (  # noqa: E402
    COMBINED_STRESS_COMPONENTS,
    SHEAR_STRESS_COMPONENTS,
    STRESS_TO_MPA,
    aggregate_max_abs,
    beam_stress_rows,
)


class TestBeamStressRows(unittest.TestCase):
    def test_head_data_is_converted_to_dict_rows(self) -> None:
        payload = {
            "BeamStress": {
                "HEAD": ["Elem", "Stage", "Cb(min/max)", "Shear-y"],
                "DATA": [
                    ["11", "拼主拱", "1000", "50"],
                    ["12", "拆导梁", "-2000", "-60"],
                ],
            }
        }
        rows = beam_stress_rows(payload)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["Elem"], "12")
        self.assertEqual(rows[1]["Stage"], "拆导梁")

    def test_dict_rows_and_missing_table(self) -> None:
        rows = beam_stress_rows({"BeamStress": [{"Elem": 1, "Stage": "A"}]})
        self.assertEqual(rows, [{"Elem": 1, "Stage": "A"}])
        self.assertEqual(beam_stress_rows({"Other": {}}), [])

    def test_malformed_rows_are_skipped(self) -> None:
        payload = {
            "BeamStress": {
                "HEAD": ["Elem", "Stage"],
                "DATA": [["1"], ["2", "A"]],
            }
        }
        self.assertEqual(beam_stress_rows(payload), [{"Elem": "2", "Stage": "A"}])


class TestAggregate(unittest.TestCase):
    rows = [
        {
            "Elem": 11,
            "Stage": "S2",
            "Cb(min/max)": -2000.0,
            "Cb1(-y+z)": 1000.0,
            "Shear-y": 50.0,
            "Axial": 999999.0,
            "Bend(+z)": 888888.0,
        },
        {
            "Elem": 12,
            "Stage": "S1",
            "Cb(min/max)": 1500.0,
            "Shear-z": -70.0,
        },
    ]

    def test_combined_uses_only_cb_and_converts_to_mpa(self) -> None:
        value = aggregate_max_abs(
            self.rows,
            COMBINED_STRESS_COMPONENTS,
            stage_index={"S1": 18, "S2": 19},
            scale=STRESS_TO_MPA,
        )
        self.assertIsNotNone(value)
        assert value is not None
        self.assertEqual(value.value, 2.0)
        self.assertEqual(value.critical_stage, 19)
        self.assertEqual(value.critical_section, "11")

    def test_shear_uses_shear_components_only(self) -> None:
        value = aggregate_max_abs(
            self.rows,
            SHEAR_STRESS_COMPONENTS,
            stage_index={"S1": 18, "S2": 19},
            scale=STRESS_TO_MPA,
        )
        self.assertIsNotNone(value)
        assert value is not None
        self.assertEqual(value.value, 0.07)
        self.assertEqual(value.critical_stage, 18)
        self.assertEqual(value.critical_section, "12")


if __name__ == "__main__":
    unittest.main()
