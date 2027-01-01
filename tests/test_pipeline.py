# -*- coding: utf-8 -*-
"""A 侧管线测试：聚合、阶段筛选、墩位映射、简化计划、HTTP 错误翻译。

全部离线，不需要 MIDAS 在线。
"""
from __future__ import annotations

import math
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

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
from src.midas_opt.mapi_client import (  # noqa: E402
    ClientAbsent,
    MapiClient,
    MapiError,
    MapiProgressTimeout,
)
from src.midas_opt.model_intake import GroupInfo, Inventory, derive_candidates  # noqa: E402
from src.midas_opt.simplify import plan_simplification  # noqa: E402
from src.midas_opt.stage_plan import select_stages  # noqa: E402
from src.midas_opt.support_mapper import map_layout  # noqa: E402
from src.CoordinateGeneration.optimization.fitness import (  # noqa: E402
    calculate_fitness,
    count_temporary_piers,
)
from src.CoordinateGeneration.optimization.ga import Individual  # noqa: E402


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

    def test_long_request_emits_wait_heartbeat(self):
        entered = threading.Event()
        release = threading.Event()
        logs: list[str] = []

        class BlockingTransport:
            def request(self, method, url, headers, body, timeout):
                entered.set()
                release.wait(2.0)
                return 200, {"ok": 1}

        client = MapiClient(
            MapiConfig(key="k" * 40, retries=0),
            transport=BlockingTransport(),
            heartbeat_interval_s=0.02,
            event_log=logs.append,
        )
        result: dict[str, object] = {}
        worker = threading.Thread(
            target=lambda: result.setdefault("payload", client.get_db("STAG"))
        )
        worker.start()
        try:
            self.assertTrue(entered.wait(1.0))
            deadline = time.monotonic() + 1.0
            while not logs and time.monotonic() < deadline:
                time.sleep(0.005)
        finally:
            release.set()
            worker.join(2.0)

        self.assertFalse(worker.is_alive())
        self.assertEqual(result["payload"], {"ok": 1})
        self.assertTrue(
            any(
                "MAPI 等待中" in message
                and "/db/STAG" in message
                and "第 1/1 次请求" in message
                for message in logs
            ),
            logs,
        )

    def test_network_retry_and_recovery_are_visible(self):
        logs: list[str] = []
        transport = FakeTransport([
            TimeoutError("Read timed out"), (200, {"ok": 1}),
        ])
        client = MapiClient(
            MapiConfig(key="k" * 40, retries=2),
            transport=transport,
            event_log=logs.append,
        )
        with patch("src.midas_opt.mapi_client.time.sleep") as sleep:
            payload = client.analyse(timeout=600)

        self.assertEqual(payload, {"ok": 1})
        self.assertEqual(len(transport.calls), 2)
        sleep.assert_called_once_with(1)
        retry_log = next(
            message for message in logs if message.startswith("MAPI 重试：")
        )
        self.assertIn("MIDAS 分析求解（/doc/Anal）", retry_log)
        self.assertIn("第 1/3 次失败", retry_log)
        self.assertIn("Read timed out", retry_log)
        self.assertIn("1 秒后重试", retry_log)
        self.assertTrue(
            any(
                message.startswith("MAPI 重试成功：")
                and "第 2/3 次请求成功" in message
                for message in logs
            ),
            logs,
        )

    def test_output_progress_keeps_analysis_waiting_beyond_stall_window(self):
        entered = threading.Event()
        release = threading.Event()
        logs: list[str] = []
        counter = {"value": 0}

        class BlockingTransport:
            def request(self, method, url, headers, body, timeout):
                entered.set()
                release.wait(3.0)
                return 200, {"message": "complete"}

        def probe():
            counter["value"] += 1
            return (("model.OUT", counter["value"], counter["value"]),)

        client = MapiClient(
            MapiConfig(key="k" * 40),
            transport=BlockingTransport(),
            heartbeat_interval_s=0.02,
            event_log=logs.append,
        )
        result: dict[str, object] = {}

        def run():
            try:
                result["payload"] = client.analyse(
                    timeout=5.0, progress_probe=probe, stall_timeout_s=0.08,
                )
            except BaseException as exc:  # noqa: BLE001 - 保留给断言
                result["error"] = exc

        worker = threading.Thread(target=run)
        worker.start()
        try:
            self.assertTrue(entered.wait(1.0))
            time.sleep(0.25)  # 超过 3 倍无进展阈值，但输出文件一直在变化
        finally:
            release.set()
            worker.join(2.0)

        self.assertNotIn("error", result, result.get("error"))
        self.assertEqual(result["payload"], {"message": "complete"})
        self.assertTrue(
            any("检测到 MIDAS 输出更新，仍在推进" in message for message in logs),
            logs,
        )

    def test_missing_output_progress_aborts_request_without_http_retry(self):
        entered = threading.Event()
        release = threading.Event()
        logs: list[str] = []

        class BlockingTransport:
            def __init__(self):
                self.calls = 0

            def request(self, method, url, headers, body, timeout):
                self.calls += 1
                entered.set()
                release.wait(3.0)
                return 200, {"message": "late response"}

        transport = BlockingTransport()
        client = MapiClient(
            MapiConfig(key="k" * 40, retries=2),
            transport=transport,
            heartbeat_interval_s=0.02,
            event_log=logs.append,
        )
        started = time.monotonic()
        try:
            with self.assertRaises(MapiProgressTimeout) as ctx:
                client.analyse(
                    timeout=5.0,
                    progress_probe=lambda: (("model.OUT", 10, 1),),
                    stall_timeout_s=0.08,
                )
        finally:
            release.set()
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 1.0)
        self.assertEqual(transport.calls, 1)
        self.assertFalse(ctx.exception.retryable)
        self.assertIn("判定无进展", str(ctx.exception))
        self.assertTrue(
            any("MAPI 等待中止" in message for message in logs), logs
        )

    def test_completed_output_abandons_silent_analysis_request(self):
        release = threading.Event()
        logs: list[str] = []
        calls = {"count": 0}

        class BlockingTransport:
            def request(self, method, url, headers, body, timeout):
                calls["count"] += 1
                release.wait(3.0)
                return 200, {"message": "late response"}

        client = MapiClient(
            MapiConfig(key="k" * 40, retries=2),
            transport=BlockingTransport(),
            heartbeat_interval_s=0.02,
            event_log=logs.append,
        )
        started = time.monotonic()
        try:
            payload = client.analyse(
                timeout=5.0,
                progress_probe=lambda: (("model.OUT", 10, 1),),
                stall_timeout_s=5.0,
                completion_probe=lambda: True,
                completion_settle_s=0.03,
            )
        finally:
            release.set()
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 1.0)
        self.assertEqual(calls["count"], 1)
        self.assertEqual(payload["message"], "MIDAS CIVIL NX command complete")
        self.assertTrue(payload["completion_inferred_from_output"])
        self.assertTrue(
            any(
                "MAPI 完成判定" in message
                and "/doc/Anal" in message
                and "仍没有响应" in message
                for message in logs
            ),
            logs,
        )

    def test_maximum_wait_aborts_even_while_output_keeps_changing(self):
        release = threading.Event()
        logs: list[str] = []
        counter = {"value": 0}

        class BlockingTransport:
            def __init__(self):
                self.calls = 0

            def request(self, method, url, headers, body, timeout):
                self.calls += 1
                release.wait(3.0)
                return 200, {}

        def probe():
            counter["value"] += 1
            return (("model.OUT", counter["value"], counter["value"]),)

        transport = BlockingTransport()
        client = MapiClient(
            MapiConfig(key="k" * 40, retries=2),
            transport=transport,
            heartbeat_interval_s=0.02,
            event_log=logs.append,
        )
        started = time.monotonic()
        try:
            with self.assertRaises(MapiProgressTimeout) as ctx:
                client.analyse(
                    timeout=0.12, progress_probe=probe, stall_timeout_s=1.0,
                )
        finally:
            release.set()
        elapsed = time.monotonic() - started

        self.assertLess(elapsed, 1.0)
        self.assertEqual(transport.calls, 1)
        self.assertIn("最长等待上限", str(ctx.exception))
        self.assertTrue(
            any("达到最长等待上限" in message for message in logs), logs
        )

    def test_final_network_failure_is_visible_after_all_retries(self):
        logs: list[str] = []
        transport = FakeTransport([
            TimeoutError("Read timed out"),
            TimeoutError("Read timed out"),
            TimeoutError("Read timed out"),
        ])
        client = MapiClient(
            MapiConfig(key="k" * 40, retries=2),
            transport=transport,
            event_log=logs.append,
        )
        with patch("src.midas_opt.mapi_client.time.sleep") as sleep:
            with self.assertRaises(MapiError) as ctx:
                client.analyse(timeout=600)

        self.assertTrue(ctx.exception.retryable)
        self.assertEqual(len(transport.calls), 3)
        self.assertEqual(sleep.call_count, 2)
        final_log = logs[-1]
        self.assertIn("MAPI 最终失败", final_log)
        self.assertIn("共尝试 3/3 次", final_log)
        self.assertIn("Read timed out", final_log)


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


def _mechanics(value=10.0):
    """六项指标的合法 mechanics 嵌套对象。"""
    metric = {"value": value, "critical_stage": 1, "critical_section": "E1"}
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


class TestDualObjectiveFitness(unittest.TestCase):
    """FP-B-03-02：力学得分 + 临时支墩数目双目标适应度。"""

    def _item(self, value=10.0, status="success"):
        return {
            "case_id": "C1",
            "status": status,
            "mechanics": _mechanics(value),
            "error": None,
        }

    def test_two_objectives_returned(self):
        res = calculate_fitness(self._item(10.0), pier_count=6)
        self.assertIsNone(res["error"])
        self.assertTrue(math.isfinite(res["score"]))
        self.assertEqual(res["pier_count"], 6)

    def test_pier_count_follows_actual_count(self):
        item = self._item(10.0)
        r4 = calculate_fitness(item, pier_count=4)
        r8 = calculate_fitness(item, pier_count=8)
        self.assertEqual(r4["score"], r8["score"])  # 力学得分与墩数无关
        self.assertEqual((r4["pier_count"], r8["pier_count"]), (4, 8))
        self.assertLess(r4["pier_count"], r8["pier_count"])  # 越小越优

    def test_pier_count_omitted_backward_compatible(self):
        res = calculate_fitness(self._item(10.0))
        self.assertIsNone(res["error"])
        self.assertTrue(math.isfinite(res["score"]))
        self.assertIsNone(res["pier_count"])

    def test_zero_pier_count_boundary(self):
        res = calculate_fitness(self._item(10.0), pier_count=0)
        self.assertIsNone(res["error"])
        self.assertEqual(res["pier_count"], 0)

    def test_failed_result_keeps_pier_count(self):
        res = calculate_fitness(self._item(status="failed"), pier_count=5)
        self.assertEqual(res["pier_count"], 5)
        self.assertEqual(res["score"], math.inf)
        self.assertFalse(res["feasible"])

    def test_invalid_pier_count_rejected(self):
        for bad in (-1, 2.5, "6", True):
            res = calculate_fitness(self._item(10.0), pier_count=bad)
            self.assertEqual(res["score"], math.inf, bad)
            self.assertFalse(res["feasible"], bad)
            self.assertIsNotNone(res["error"], bad)

    def test_count_temporary_piers_excludes_permanent(self):
        piers = [
            {"pier_id": "T01", "x": 1.0, "y": 15.8, "pier_type": "temporary"},
            {"pier_id": "F01", "x": 2.0, "y": 15.8, "pier_type": "permanent"},
            {"pier_id": "P03", "x": 3.0, "y": 15.8},  # 缺省 temporary
            Pier(4.0, 15.8, pier_type="temporary"),
            Pier(5.0, 15.8, pier_type="permanent"),
        ]
        self.assertEqual(count_temporary_piers(piers), 3)
        self.assertEqual(count_temporary_piers([]), 0)
        self.assertEqual(count_temporary_piers(None), 0)

    def test_individual_pier_count_temporary_only(self):
        ind = Individual([0.0, 10.0, 20.0], 15.8)
        self.assertEqual(ind.pier_count, 6)
        self.assertEqual(ind.pier_count, len(ind.genes))


if __name__ == "__main__":
    unittest.main()
