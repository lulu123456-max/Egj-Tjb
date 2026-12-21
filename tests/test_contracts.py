# -*- coding: utf-8 -*-
"""契约测试：指标表、内部对象校验、Mock 评价器。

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
    ERROR_CODES,
    METRIC_SPEC,
    REQUIRED_METRICS,
    SCHEMA_VERSION,
    STATUS_ERROR,
    ContractError,
    EvalResult,
    Layout,
    MetricValue,
    Pier,
    StageInfo,
    Status,
    validate_result,
)
from src.midas_opt.mock import MockEvaluator  # noqa: E402


def _layout(*pairs: tuple[float, float]) -> Layout:
    return Layout(piers=tuple(Pier(x=x, y=y) for x, y in pairs))


class TestMetricSpec(unittest.TestCase):
    def test_six_metrics_frozen(self):
        self.assertEqual(len(METRIC_SPEC), 6)
        self.assertEqual(
            set(REQUIRED_METRICS),
            {
                "guide_beam.combined_stress_max_abs_mpa",
                "guide_beam.shear_stress_max_abs_mpa",
                "main_girder.main_arch.combined_stress_max_abs_mpa",
                "main_girder.main_arch.shear_stress_max_abs_mpa",
                "main_girder.tie_beam.combined_stress_max_abs_mpa",
                "main_girder.tie_beam.shear_stress_max_abs_mpa",
            },
        )
        self.assertEqual(SCHEMA_VERSION, "1.1")

    def test_error_codes_cover_spec(self):
        for code in ("INVALID_JSON", "INVALID_SCHEMA_VERSION", "INVALID_TASK_ID",
                     "DUPLICATE_CASE_ID", "INVALID_COORDINATE", "INVALID_PIER_TYPE",
                     "EMPTY_PIERS", "MODEL_REBUILD_FAILED", "LOAD_CASE_MISSING",
                     "SOLVER_FAILED", "RESULT_EXTRACT_FAILED", "UNKNOWN_ERROR"):
            self.assertIn(code, ERROR_CODES)

    def test_internal_status_maps_to_error_code(self):
        self.assertEqual(STATUS_ERROR[Status.UNSUPPORTED_LAYOUT][0], "INVALID_COORDINATE")
        self.assertEqual(STATUS_ERROR[Status.FEA_FAILED][0], "SOLVER_FAILED")
        self.assertEqual(STATUS_ERROR[Status.MODEL_NOT_READY][0], "MODEL_REBUILD_FAILED")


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

    def test_different_section_changes_id(self):
        a = Layout(piers=(Pier(10.0, 0.0, "Q235"),))
        b = Layout(piers=(Pier(10.0, 0.0, "Q345"),))
        self.assertNotEqual(a.layout_id(), b.layout_id())

    def test_different_pier_type_changes_id(self):
        """同坐标的 temporary 与 permanent 必须得到不同的 layout_id（避免缓存撞车）。"""
        a = Layout(piers=(Pier(10.0, 0.0, pier_type="temporary"),))
        b = Layout(piers=(Pier(10.0, 0.0, pier_type="permanent"),))
        self.assertNotEqual(a.layout_id(), b.layout_id())
        # 同类型应一致
        self.assertEqual(a.layout_id(),
                         Layout(piers=(Pier(10.0, 0.0),)).layout_id())

    def test_default_pier_type_is_temporary(self):
        self.assertEqual(Pier(10.0, 0.0).pier_type, "temporary")

    def test_illegal_pier_type_rejected(self):
        with self.assertRaises(ContractError):
            Pier(10.0, 0.0, pier_type="bogus")

    def test_bad_coordinate_rejected(self):
        with self.assertRaises(ContractError):
            Pier(float("nan"), 0.0)
        with self.assertRaises(ContractError):
            Pier(1.0, True)  # type: ignore[arg-type]


class TestValidation(unittest.TestCase):
    def _metrics(self) -> dict[str, MetricValue]:
        return {key: MetricValue(value=1.0, critical_stage=1, critical_section="E1")
                for key in REQUIRED_METRICS}

    def test_ok_requires_all_metrics(self):
        with self.assertRaises(ContractError):
            EvalResult(layout_id="x", status=Status.OK, metrics={})

    def test_failed_allows_empty_metrics(self):
        result = EvalResult.failed("x", Status.TIMEOUT, reason="慢")
        self.assertFalse(result.ok)
        self.assertEqual(result.metrics, {})

    def test_unknown_metric_rejected(self):
        metrics = self._metrics()
        metrics["bogus"] = MetricValue(value=1.0)
        result = EvalResult(layout_id="x", status=Status.OK, metrics=metrics)
        with self.assertRaises(ContractError):
            validate_result(result)

    def test_non_numeric_metric_rejected(self):
        with self.assertRaises(ContractError):
            MetricValue(value="1.0")  # type: ignore[arg-type]

    def test_result_round_trip(self):
        original = EvalResult(
            layout_id="x", status=Status.OK, metrics=self._metrics(),
            elapsed_s=1.5, stage_count=14, model_rebuild_success=True, solver="MIDAS/Civil",
        )
        restored = EvalResult.from_dict(original.to_dict(), layout_id="x")
        self.assertEqual({k: v.value for k, v in restored.metrics.items()},
                         {k: v.value for k, v in original.metrics.items()})
        self.assertEqual(restored.metrics[REQUIRED_METRICS[0]].critical_stage, 1)
        self.assertEqual(restored.stage_count, 14)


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
        self.assertEqual(set(first.metrics), set(REQUIRED_METRICS))

    def test_different_layout_differs(self):
        evaluator = MockEvaluator()
        a = evaluator.evaluate(_layout((10.0, 0.0)))
        b = evaluator.evaluate(_layout((50.0, 0.0)))
        self.assertNotEqual(a.metrics[REQUIRED_METRICS[0]].value,
                            b.metrics[REQUIRED_METRICS[0]].value)

    def test_zero_piers_invalid(self):
        evaluator = MockEvaluator()
        result = evaluator.evaluate(Layout(piers=()))
        self.assertEqual(result.status, Status.INVALID_GEOMETRY)
        self.assertEqual(result.error_code, "EMPTY_PIERS")

    def test_fixture_override(self):
        layout = _layout((10.0, 0.0))
        fixture = {key: 1.0 for key in REQUIRED_METRICS}
        fixture["guide_beam.combined_stress_max_abs_mpa"] = 12.34
        evaluator = MockEvaluator(fixtures={layout.layout_id(): fixture})
        result = evaluator.evaluate(layout)
        self.assertEqual(result.metrics["guide_beam.combined_stress_max_abs_mpa"].value, 12.34)

    def test_stage_and_section_present(self):
        result = MockEvaluator().evaluate(_layout((1.0, 0.0)))
        metric = result.metrics[REQUIRED_METRICS[0]]
        self.assertIsInstance(metric.critical_stage, int)
        self.assertTrue(metric.critical_section)
        self.assertEqual(result.stage_count, len(MockEvaluator().capabilities().stages))
        self.assertTrue(result.model_rebuild_success)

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
