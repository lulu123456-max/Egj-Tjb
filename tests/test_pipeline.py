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
    COMBINED_STRESS_COMPONENTS,
    SHEAR_STRESS_COMPONENTS,
    aggregate_max_abs,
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
        {"Elem": 10, "Cb(min/max)": 180.0, "Shear-y": 30.0, "Stage": "A"},
        {"Elem": 11, "Cb(min/max)": -220.0, "Shear-z": -45.0, "Stage": "B"},
    ]
    stage_index = {"A": 1, "B": 2}

    def test_combined_max_abs(self):
        value = aggregate_max_abs(self.rows, COMBINED_STRESS_COMPONENTS,
                                  stage_index=self.stage_index)
        self.assertEqual(value.value, 220.0)
        self.assertEqual(value.critical_stage, 2)
        self.assertEqual(value.critical_section, "11")

    def test_shear_picks_max_abs_across_components(self):
        value = aggregate_max_abs(self.rows, SHEAR_STRESS_COMPONENTS,
                                  stage_index=self.stage_index)
        self.assertEqual(value.value, 45.0)
        self.assertEqual(value.critical_section, "11")
        self.assertEqual(value.critical_stage, 2)

    def test_cb1_to_cb4_used_without_cb_minmax(self):
        rows = [{"Elem": 5, "Cb1(-y+z)": 90.0, "Cb3(+y-z)": -120.0, "Stage": "S"}]
        value = aggregate_max_abs(rows, COMBINED_STRESS_COMPONENTS)
        self.assertEqual(value.value, 120.0)
        self.assertIsNone(value.critical_stage)

    def test_missing_component(self):
        self.assertIsNone(aggregate_max_abs([{"Elem": 1}], SHEAR_STRESS_COMPONENTS))

    def test_unknown_stage_name_leaves_stage_empty(self):
        rows = [{"Elem": 1, "Shear-y": 10.0, "Stage": "X"}]
        value = aggregate_max_abs(rows, SHEAR_STRESS_COMPONENTS, stage_index={"A": 1})
        self.assertIsNone(value.critical_stage)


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


if __name__ == "__main__":
    unittest.main()
