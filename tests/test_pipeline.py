# -*- coding: utf-8 -*-
"""A 侧管线测试：聚合、阶段筛选、墩位映射、简化计划、HTTP 错误翻译。

全部离线，不需要 MIDAS 在线。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.config import MapiConfig  # noqa: E402
from src.midas_opt.contracts import Layout, Pier, StageInfo  # noqa: E402
from src.midas_opt.fea import (  # noqa: E402
    aggregate_extreme,
    aggregate_reaction,
    aggregate_stress,
    build_stress_detail,
)
from src.midas_opt.mapi_client import ClientAbsent, MapiClient, MapiError  # noqa: E402
from src.midas_opt.model_intake import GroupInfo, Inventory, derive_candidates  # noqa: E402
from src.midas_opt.simplify import plan_simplification  # noqa: E402
from src.midas_opt.stage_plan import select_stages  # noqa: E402
from src.midas_opt.support_mapper import map_layout  # noqa: E402


class FakeTransport:
    """按序回放响应；元素为 (status, payload) 或 Exception。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def request(self, method, url, headers, body, timeout):
        self.calls.append((method, url, body))
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _client(script, retries: int = 0) -> MapiClient:
    config = MapiConfig(key="k" * 40, retries=retries)
    return MapiClient(config, transport=FakeTransport(script))


class TestMapiClient(unittest.TestCase):
    def test_ok_returns_payload(self):
        client = _client([(200, {"GRUP": {}})])
        self.assertEqual(client.get_db("GRUP"), {"GRUP": {}})

    def test_client_absent(self):
        client = _client([(404, {"message": "client does not exist"})])
        with self.assertRaises(ClientAbsent):
            client.open_model("x.mcb")

    def test_other_404_is_plain_error(self):
        client = _client([(404, {"message": "not found"})])
        with self.assertRaises(MapiError) as ctx:
            client.get_db("NOPE")
        self.assertNotIsInstance(ctx.exception, ClientAbsent)
        self.assertFalse(ctx.exception.retryable)

    def test_retry_then_success(self):
        client = _client([(503, {}), (200, {"ok": 1})], retries=2)
        self.assertEqual(client.get_db("STAG"), {"ok": 1})


class TestAggregate(unittest.TestCase):
    rows = [
        {"Node": 1, "DZ": -12.0, "Stage": "CS1"},
        {"Node": 2, "DZ": 8.0, "Stage": "CS2"},
        {"Node": 3, "DZ": 15.0, "Stage": "CS3"},
    ]

    def test_absolute_extreme(self):
        value = aggregate_extreme(self.rows, "DZ", absolute=True, unit="mm")
        self.assertEqual(value.value, 15.0)
        self.assertEqual(value.stage, "CS3")
        self.assertEqual(value.unit, "mm")

    def test_signed_extremes(self):
        high = aggregate_extreme(self.rows, "DZ", want_max=True, unit="mm")
        low = aggregate_extreme(self.rows, "DZ", want_max=False, unit="mm")
        self.assertEqual(high.value, 15.0)
        self.assertEqual(low.value, -12.0)

    def test_missing_component(self):
        self.assertIsNone(aggregate_extreme([{"Node": 1}], "DZ"))

    def test_stress_picks_combined(self):
        rows = [
            {"Elem": 10, "Cb(max)": 180.0, "Stage": "A"},
            {"Elem": 11, "Cb(max)": -220.0, "Stage": "B"},
        ]
        pos, neg = aggregate_stress(rows)
        self.assertEqual(pos.value, 180.0)
        self.assertEqual(neg.value, -220.0)
        self.assertEqual(neg.unit, "MPa")

    def test_reaction(self):
        rows = [{"Node": 5, "FZ": -1200.0, "Stage": "S"}, {"Node": 6, "FZ": 900.0, "Stage": "S"}]
        value = aggregate_reaction(rows)
        self.assertEqual(value.value, -1200.0)
        self.assertEqual(value.unit, "kN")


class TestStagePlan(unittest.TestCase):
    stages = (
        [StageInfo(f"拼装{i}", i, "advance") for i in range(5)]
        + [StageInfo("换支", 5, "support_switch")]
        + [StageInfo(f"顶推{i}", i, "advance") for i in range(6, 60)]
        + [StageInfo("落梁", 60, "other")]
    )

    def test_all_mode(self):
        selection = select_stages(self.stages, mode="all")
        self.assertEqual(len(selection.names), 61)

    def test_key_mode_keeps_events(self):
        selection = select_stages(self.stages, mode="key", max_stages=10)
        self.assertIn("换支", selection.names)
        self.assertIn("落梁", selection.names)
        self.assertLessEqual(len(selection.names), 10)

    def test_sampled_mode(self):
        selection = select_stages(self.stages, mode="sampled", max_stages=8)
        self.assertEqual(len(selection.names), 8)

    def test_bad_mode(self):
        with self.assertRaises(ValueError):
            select_stages(self.stages, mode="nope")


class TestSupportMapper(unittest.TestCase):
    def test_continuous_snap(self):
        layout = Layout(piers=(Pier(10.0, 0.0),))
        result = map_layout(layout, coordinates="continuous",
                            node_xy={1: (10.2, 0.0), 2: (50.0, 0.0)})
        self.assertTrue(result.ok)
        self.assertEqual(result.targets[0].node_id, 1)

    def test_too_far_unsupported(self):
        layout = Layout(piers=(Pier(10.0, 0.0),))
        result = map_layout(layout, coordinates="continuous",
                            node_xy={2: (50.0, 0.0)}, tolerance_m=1.0)
        self.assertFalse(result.ok)
        self.assertEqual(result.unsupported, (0,))

    def test_discrete_uses_candidates(self):
        layout = Layout(piers=(Pier(75.0, 0.0),))
        result = map_layout(layout, coordinates="discrete", node_xy={},
                            candidates=[(75.0, 0.0), (70.0, 0.0)])
        self.assertTrue(result.ok)
        self.assertEqual(result.targets[0].node_id, 0)

    def test_duplicate_snap_warned(self):
        layout = Layout(piers=(Pier(10.0, 0.0), Pier(10.1, 0.0)))
        result = map_layout(layout, coordinates="continuous",
                            node_xy={1: (10.0, 0.0)})
        self.assertFalse(result.ok)
        self.assertTrue(result.warnings)


class TestIntake(unittest.TestCase):
    def test_derive_candidates_from_group_names(self):
        inventory = Inventory(
            model_path="x", fingerprint="fp",
            groups=(GroupInfo("1", "支架75m"), GroupInfo("2", "主梁"), GroupInfo("3", "支架70m")),
        )
        self.assertEqual(derive_candidates(inventory), ((70.0, 0.0), (75.0, 0.0)))

    def test_derive_candidates_from_centroid(self):
        inventory = Inventory(
            model_path="x", fingerprint="fp",
            groups=(GroupInfo("1", "临时支撑", nodes=(1, 2)),),
            node_xy={1: (10.0, 2.0), 2: (14.0, 4.0)},
        )
        self.assertEqual(derive_candidates(inventory), ((12.0, 3.0),))


class TestSimplify(unittest.TestCase):
    def _inventory(self, n_groups: int, n_stages: int) -> Inventory:
        groups = tuple(GroupInfo(str(i), "主梁" if i % 2 == 0 else f"附属{i}") for i in range(n_groups))
        stages = tuple((f"顶推{i}", i) for i in range(n_stages))
        return Inventory(model_path="x", fingerprint="fp", groups=groups, stages=stages)

    def test_simple_model_no_trim(self):
        plan = plan_simplification(self._inventory(10, 20))
        self.assertEqual([a.rule_id for a in plan.actions], ["S5"])
        self.assertFalse(plan.needed)

    def test_complex_model_trims(self):
        plan = plan_simplification(self._inventory(60, 73))
        ids = [a.rule_id for a in plan.actions]
        self.assertIn("S1", ids)
        self.assertIn("S4", ids)
        self.assertTrue(plan.needed)
        self.assertEqual(len(plan.keep_groups), 30)


class TestStressDetail(unittest.TestCase):
    rows = [
        {"Elem": 10, "Part": "I", "Cb(max)": 180.0, "Stage": "顶推45m"},
        {"Elem": 11, "Part": "J", "Cb(max)": -220.0, "Stage": "顶推45m"},
        {"Elem": 12, "Part": "I", "Cb(max)": 90.0, "Stage": "顶推52m"},
    ]

    def test_series_is_per_stage(self):
        detail = build_stress_detail(self.rows)
        self.assertEqual([item["stage"] for item in detail["series"]], ["顶推45m", "顶推52m"])
        self.assertEqual(detail["series"][0]["max"], 180.0)
        self.assertEqual(detail["series"][0]["min"], -220.0)

    def test_top_sorted_by_absolute(self):
        detail = build_stress_detail(self.rows, top_n=2)
        self.assertEqual(detail["top"][0]["element"], "11")
        self.assertEqual(detail["top"][0]["sign"], "compression")
        self.assertEqual(detail["top"][1]["element"], "10")

    def test_empty_rows(self):
        detail = build_stress_detail([])
        self.assertIsNone(detail["component"])
        self.assertEqual(detail["series"], [])

    def test_component_detected(self):
        detail = build_stress_detail([{"Elem": 1, "Bend(+z)": 12.0, "Stage": "S"}])
        self.assertEqual(detail["component"], "Bend(+z)")


if __name__ == "__main__":
    unittest.main()
