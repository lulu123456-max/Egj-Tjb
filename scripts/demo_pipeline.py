#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端演示：不连 MIDAS，用 Mock 按 Spec v1.0 走一遍六项应力指标评价。

用途：证明"B 不依赖 A 的实现"这件事是真的，而不是口头约定。
    python scripts/demo_pipeline.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import (  # noqa: E402
    METRIC_SPEC,
    REQUIRED_METRICS,
    Layout,
    Pier,
    validate_result,
)
from src.midas_opt.mock import MockEvaluator  # noqa: E402


def main() -> int:
    evaluator = MockEvaluator()
    capabilities = evaluator.capabilities()
    print(f"模型能力：coordinates={capabilities.coordinates}，"
          f"阶段 {len(capabilities.stages)} 个，预估单次 {capabilities.est_eval_seconds}s")

    layouts = [
        Layout(piers=(Pier(6.0, 0.0, "Q235"),)),
        Layout(piers=(Pier(6.0, 0.0, "Q235"), Pier(12.0, 0.0, "Q235"))),
        Layout(piers=(Pier(6.0, 0.0, "Q345"), Pier(12.0, 0.0, "Q345"), Pier(18.0, 0.0, "Q345"))),
        Layout(piers=()),  # 零支墩，应当被拒
    ]

    header = f"{'布局':<8}{'状态':<18}" + "".join(
        f"{METRIC_SPEC[key]['name']:>12}" for key in REQUIRED_METRICS
    )
    print("\n" + header)
    print("-" * (8 + 18 + 12 * len(REQUIRED_METRICS)))
    for index, layout in enumerate(layouts, start=1):
        result = evaluator.evaluate(layout)
        validate_result(result)
        if result.ok:
            values = "".join(f"{result.metrics[key].value:>12.1f}" for key in REQUIRED_METRICS)
            print(f"{index:<8}{result.status.value:<18}{values}")
        else:
            print(f"{index:<8}{result.status.value:<18}"
                  f"{result.error_code or '-':<12}（{result.diagnostics.get('reason', '')}）")

    print("\n六项指标均为 MPa、全过程最大绝对值，含 critical_stage / critical_section。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
