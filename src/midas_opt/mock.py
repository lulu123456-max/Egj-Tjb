# -*- coding: utf-8 -*-
"""MockEvaluator：B 侧在没有 MIDAS 时也能跑通全流程。

设计要点：
- 完全确定性：同一 layout_id 永远得到同一组指标（用 sha256 派生，不用 random）。
- 默认不开延迟；需要模拟真实耗时传 delay_s。
- 可注入固定表（fixtures），用于回归测试。
"""
from __future__ import annotations

import hashlib
import time
from typing import Callable, Mapping, Sequence

from .contracts import (
    METRIC_SPEC,
    REQUIRED_METRICS,
    EvalResult,
    Layout,
    MetricValue,
    ModelCapabilities,
    SPEC_REGISTRY,
    StageInfo,
    Status,
)

# 每个指标的合成区间（下限, 上限），大致贴着工程量级
_RANGES: dict[str, tuple[float, float]] = {
    "max_pos_stress": (60.0, 260.0),
    "max_neg_stress": (-240.0, -50.0),
    "defl_z": (5.0, 180.0),
    "defl_y": (0.5, 40.0),
    "guide_defl": (10.0, 220.0),
    "guide_root_stress": (40.0, 300.0),
    "pier_reaction": (300.0, 6000.0),
    "pier_tilt": (0.5, 45.0),
}


def _derive(layout_id: str, key: str, low: float, high: float) -> float:
    """由 (layout_id, 指标名) 稳定派生一个区间内的值。"""
    digest = hashlib.sha256(f"{layout_id}|{key}".encode("utf-8")).digest()
    unit = int.from_bytes(digest[:8], "big") / 2**64  # [0,1)
    return low + (high - low) * unit


def _mock_stress_detail(layout_id: str, tag: str, unit: str, stages: int) -> dict:
    """造一份形状正确的应力明细：逐阶段极值 + 最不利单元。"""
    series = []
    for index in range(stages):
        stage = f"顶推{(index + 1) * 10}m"
        series.append({
            "stage": stage,
            "max": round(_derive(layout_id, f"{tag}-max-{index}", 40.0, 260.0), 2),
            "min": round(_derive(layout_id, f"{tag}-min-{index}", -240.0, -20.0), 2),
        })
    worst = max(series, key=lambda item: abs(item["max"]))
    top = [{
        "element": f"E{1000 + int(_derive(layout_id, tag + '-e', 0, 500))}",
        "part": "I",
        "value": worst["max"],
        "stage": worst["stage"],
        "sign": "tension" if worst["max"] >= 0 else "compression",
    }]
    return {"component": "Cb(max)", "unit": unit, "series": series, "top": top}


class MockEvaluator:
    """实现 contracts.Evaluator 协议。"""

    def __init__(
        self,
        fixtures: Mapping[str, Mapping[str, float]] | None = None,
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
            stages=tuple(StageInfo(name=f"顶推{i * 5}m", index=i) for i in range(1, 15)),
            support_groups=("临时支撑",),
            simplifications=(),
            fidelity={key: 0.0 for key in REQUIRED_METRICS},
            est_eval_seconds=self._est,
        )

    def evaluate(self, layout: Layout, *, timeout_s: float = 900.0) -> EvalResult:
        if self._closed:
            return EvalResult.failed(layout.layout_id(), Status.CANCELLED, reason="closed")

        started = time.perf_counter()
        layout_id = layout.layout_id()

        if not layout.piers:
            return EvalResult.failed(layout_id, Status.INVALID_GEOMETRY, reason="零支墩")

        if self._delay_s:
            time.sleep(self._delay_s)
            if time.perf_counter() - started > timeout_s:
                return EvalResult.failed(layout_id, Status.TIMEOUT, reason="mock delay")

        metrics: dict[str, MetricValue] = {}
        table = self._fixtures.get(layout_id)
        for key in REQUIRED_METRICS:
            if table and key in table:
                value = float(table[key])
            else:
                low, high = _RANGES[key]
                value = _derive(layout_id, key, low, high)
            metrics[key] = MetricValue(value=value, unit=METRIC_SPEC[key]["unit"])

        cost = sum(SPEC_REGISTRY[p.spec] for p in layout.piers)
        return EvalResult(
            layout_id=layout_id,
            status=Status.OK,
            metrics=metrics,
            details={
                "main_stress": _mock_stress_detail(layout_id, "main", "MPa", 6),
                "guide_stress": _mock_stress_detail(layout_id, "guide", "MPa", 5),
            },
            cost=cost,
            elapsed_s=round(time.perf_counter() - started, 4),
            cached=False,
            diagnostics={"source": "mock", "n_piers": len(layout.piers)},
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
