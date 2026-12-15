#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""端到端演示：不连 MIDAS，用 Mock 走一遍 B 侧的评价流程。

用途：证明"B 不依赖 A 的实现"这件事是真的，而不是口头约定。
    python scripts/demo_pipeline.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Layout, Pier, validate_result  # noqa: E402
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

    print(f"\n{'布局':<18}{'状态':<20}{'造价':>10}{'挠度 mm':>10}{'反力 kN':>10}")
    print("-" * 70)
    for index, layout in enumerate(layouts, start=1):
        result = evaluator.evaluate(layout)
        validate_result(result)
        if result.ok:
            print(f"{index:<18}{result.status.value:<20}{result.cost:>10.0f}"
                  f"{result.metrics['defl_z'].value:>10.1f}"
                  f"{result.metrics['pier_reaction'].value:>10.0f}")
        else:
            print(f"{index:<18}{result.status.value:<20}{'-':>10}{'-':>10}{'-':>10}")

    print("\n契约测试通过；B 侧未引用任何 A 侧实现。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
