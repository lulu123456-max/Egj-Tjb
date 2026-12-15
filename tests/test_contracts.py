# -*- coding: utf-8 -*-
"""契约测试：两侧都必须通过。任何一条红了，说明对接已经坏了。

运行：
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import (  # noqa: E402
    CONTRACT_VERSION,
    METRIC_SPEC,
    REQUIRED_METRICS,
    ContractError,
    EvalResult,
    Layout,
    MetricValue,
    Pier,
    Status,
    validate_result,
)
from src.midas_opt.mock import MockEvaluator  # noqa: E402


def _layout(*pairs: tuple[float, float]) -> Layout:
    return Layout(piers=tuple(Pier(x=x, y=y) for x, y in pairs))


class TestLayoutId(unittest.TestCase):
    def test_deterministic(self):
        a = _layout((10.0, 0.0), (20.0, 0.0))
        b = _layout((10.0, 0.0), (20.0, 0.0))
        self.assertEqual(a.layout_id(), b.layout_id())

    def test_order_insensitive(self):
        a = _layout((10.0, 0.0), (20.0, 0.0))
        b = _layout((20.0, 0.0), (10.0, 0.0))
        self.assertEqual(a.layout_id(), b.layout_id())

    def test_mm_rounding(self):
        a = _layout((10.0, 0.0))
        b = _layout((10.0004, 0.0))
        self.assertEqual(a.layout_id(), b.layout_id())
        c = _layout((10.002, 0.0))
        self.assertNotEqual(a.layout_id(), c.layout_id())

    def test_different_spec_changes_id(self):
        a = Layout(piers=(Pier(10.0, 0.0, "Q235"),))
        b = Layout(piers=(Pier(10.0, 0.0, "Q345"),))
        self.assertNotEqual(a.layout_id(), b.layout_id())

    def test_serialisation_round_trip(self):
        original = _layout((1.5, 2.5), (3.5, 4.5))
        restored = Layout.from_dict(original.to_dict())
        self.assertEqual(original.layout_id(), restored.layout_id())


class TestValidation(unittest.TestCase):
    def test_unknown_spec_rejected(self):
        with self.assertRaises(ContractError):
            Pier(1.0, 2.0, "Q999")

    def test_ok_requires_all_metrics(self):
        with self.assertRaises(ContractError):
            EvalResult(layout_id="x", status=Status.OK, metrics={})

    def test_failed_allows_empty_metrics(self):
        result = EvalResult.failed("x", Status.TIMEOUT, reason="慢")
        self.assertFalse(result.ok)
        self.assertEqual(result.metrics, {})

    def test_unit_mismatch_caught(self):
        metrics = {
            key: MetricValue(value=1.0, unit=METRIC_SPEC[key]["unit"])
            for key in REQUIRED_METRICS
        }
        metrics["defl_z"] = MetricValue(value=1.0, unit="m")  # 故意写错
        result = EvalResult(layout_id="x", status=Status.OK, metrics=metrics)
        with self.assertRaises(ContractError):
            validate_result(result)

    def test_version_checked(self):
        metrics = {
            key: MetricValue(value=1.0, unit=METRIC_SPEC[key]["unit"])
            for key in REQUIRED_METRICS
        }
        result = EvalResult(layout_id="x", status=Status.OK, metrics=metrics,
                            contract_version="0.9.0")
        with self.assertRaises(ContractError):
            validate_result(result)

    def test_status_values_frozen(self):
        self.assertEqual(
            {s.value for s in Status},
            {"ok", "invalid_geometry", "unsupported_layout", "model_not_ready",
             "fea_failed", "timeout", "cancelled"},
        )
        self.assertEqual(CONTRACT_VERSION, "1.1.0")


class TestMockEvaluator(unittest.TestCase):
    def test_deterministic(self):
        evaluator = MockEvaluator()
        layout = _layout((10.0, 0.0), (30.0, 0.0))
        first = evaluator.evaluate(layout)
        second = evaluator.evaluate(layout)
        self.assertEqual(first.status, Status.OK)
        self.assertEqual(
            {k: v.value for k, v in first.metrics.items()},
            {k: v.value for k, v in second.metrics.items()},
        )

    def test_different_layout_differs(self):
        evaluator = MockEvaluator()
        a = evaluator.evaluate(_layout((10.0, 0.0)))
        b = evaluator.evaluate(_layout((50.0, 0.0)))
        self.assertNotEqual(a.metrics["defl_z"].value, b.metrics["defl_z"].value)

    def test_zero_piers_invalid(self):
        evaluator = MockEvaluator()
        result = evaluator.evaluate(Layout(piers=()))
        self.assertEqual(result.status, Status.INVALID_GEOMETRY)

    def test_cost_uses_registry(self):
        evaluator = MockEvaluator()
        result = evaluator.evaluate(Layout(piers=(Pier(1.0, 0.0, "Q345"),
                                                 Pier(2.0, 0.0, "Q235"))))
        self.assertEqual(result.cost, 7000.0 + 5000.0)

    def test_fixture_override(self):
        layout = _layout((10.0, 0.0))
        fixture = {key: 1.0 for key in REQUIRED_METRICS}
        fixture["defl_z"] = 12.34
        evaluator = MockEvaluator(fixtures={layout.layout_id(): fixture})
        result = evaluator.evaluate(layout)
        self.assertEqual(result.metrics["defl_z"].value, 12.34)

    def test_batch_progress(self):
        evaluator = MockEvaluator()
        layouts = [_layout((float(i), 0.0)) for i in range(1, 6)]
        seen: list[tuple[int, int]] = []
        results = evaluator.evaluate_many(
            layouts, on_progress=lambda done, total, _r: seen.append((done, total))
        )
        self.assertEqual(len(results), 5)
        self.assertEqual(seen[-1], (5, 5))

    def test_close_returns_cancelled(self):
        evaluator = MockEvaluator()
        evaluator.close()
        self.assertEqual(evaluator.evaluate(_layout((1.0, 0.0))).status, Status.CANCELLED)


if __name__ == "__main__":
    unittest.main()
