# -*- coding: utf-8 -*-
"""MockEvaluator：不连 MIDAS 也能按 Spec v1.0 跑通全流程。

设计要点：
- 完全确定性：同一 layout_id 永远得到同一组六项应力指标（用 sha256 派生，不用 random）。
- 指标形状与真实模型一致：value（MPa）、critical_stage（阶段编号）、critical_section（单元号）。
- 默认不开延迟；需要模拟真实耗时传 delay_s。
- 可注入固定表（fixtures），用于回归测试。
"""
from __future__ import annotations

import hashlib
import time
from typing import Callable, Mapping, Sequence

from .contracts import (
    REQUIRED_METRICS,
    EvalResult,
    Layout,
    MetricValue,
    ModelCapabilities,
    StageInfo,
    Status,
)

# 六项指标的量级区间（下限, 上限），单位 MPa，大致贴着工程量级
_RANGES: dict[str, tuple[float, float]] = {
    "guide_beam.combined_stress_max_abs_mpa": (40.0, 260.0),
    "guide_beam.shear_stress_max_abs_mpa": (10.0, 120.0),
    "main_girder.main_arch.combined_stress_max_abs_mpa": (50.0, 275.0),
    "main_girder.main_arch.shear_stress_max_abs_mpa": (10.0, 160.0),
    "main_girder.tie_beam.combined_stress_max_abs_mpa": (50.0, 275.0),
    "main_girder.tie_beam.shear_stress_max_abs_mpa": (10.0, 160.0),
}

_STAGES: tuple[StageInfo, ...] = tuple(
    StageInfo(name=f"顶推{i * 5}m", index=i) for i in range(1, 15)
)


def _derive(layout_id: str, key: str, low: float, high: float) -> float:
    """由 (layout_id, 指标名) 稳定派生一个区间内的值。"""
    digest = hashlib.sha256(f"{layout_id}|{key}".encode("utf-8")).digest()
    unit = int.from_bytes(digest[:8], "big") / 2**64  # [0,1)
    return low + (high - low) * unit


class MockEvaluator:
    """实现 contracts.Evaluator 协议。"""

    def __init__(
        self,
        fixtures: Mapping[str, Mapping[str, float | MetricValue]] | None = None,
        *,
        delay_s: float = 0.0,
        est_eval_seconds: float = 0.05,
    ) -> None:
        self._fixtures = dict(fixtures or {})
        self._delay_s = delay_s
        self._est = est_eval_seconds
        self._closed = False

    # ---------------- 协议实现 ----------------
    def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            model_fingerprint="mock",
            coordinates="continuous",
            stages=_STAGES,
            support_groups=("临时支撑",),
            simplifications=(),
            fidelity={key: 0.0 for key in REQUIRED_METRICS},
            est_eval_seconds=self._est,
        )

    def evaluate(self, layout: Layout, *, timeout_s: float = 900.0) -> EvalResult:
        if self._closed:
            return EvalResult.failed(layout.layout_id(), Status.CANCELLED,
                                     error_code="UNKNOWN_ERROR", reason="closed", recoverable=True)

        started = time.perf_counter()
        layout_id = layout.layout_id()

        if not layout.piers:
            return EvalResult.failed(layout_id, Status.INVALID_GEOMETRY,
                                     error_code="EMPTY_PIERS", reason="零支墩")

        if self._delay_s:
            time.sleep(self._delay_s)
            if time.perf_counter() - started > timeout_s:
                return EvalResult.failed(layout_id, Status.TIMEOUT,
                                         error_code="SOLVER_FAILED", reason="mock delay")

        metrics: dict[str, MetricValue] = {}
        table = self._fixtures.get(layout_id)
        for key in REQUIRED_METRICS:
            given = table.get(key) if table else None
            if isinstance(given, MetricValue):
                metrics[key] = given
                continue
            if given is not None:
                value = float(given)
            else:
                low, high = _RANGES[key]
                value = _derive(layout_id, key, low, high)
            stage_no = _STAGES[int(_derive(layout_id, key + "|stage", 0, len(_STAGES) - 0.001))]
            section = f"E{1000 + int(_derive(layout_id, key + '|section', 0, 500))}"
            metrics[key] = MetricValue(
                value=round(value, 2),
                critical_stage=stage_no.index,
                critical_section=section,
            )

        return EvalResult(
            layout_id=layout_id,
            status=Status.OK,
            metrics=metrics,
            elapsed_s=round(time.perf_counter() - started, 4),
            cached=False,
            diagnostics={"source": "mock", "n_piers": len(layout.piers)},
            stage_count=len(_STAGES),
            model_rebuild_success=True,
            solver="Mock",
        )

    def evaluate_many(
        self,
        layouts: Sequence[Layout],
        *,
        timeout_s: float = 900.0,
        on_progress: Callable[[int, int, EvalResult], None] | None = None,
    ) -> list[EvalResult]:
        results: list[EvalResult] = []
        total = len(layouts)
        for index, layout in enumerate(layouts, start=1):
            result = self.evaluate(layout, timeout_s=timeout_s)
            results.append(result)
            if on_progress is not None:
                on_progress(index, total, result)
        return results

    def close(self) -> None:
        self._closed = True
