#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M2 自检：演示布局的阶段生成和固定支墩选择。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.launch_stage_plan import (  # noqa: E402
    permanent_pier_warning,
    plan_launch_stages,
)
from src.midas_opt.mct_doc import MctDocument  # noqa: E402


MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


def demo_piers() -> tuple[Pier, ...]:
    piers: list[Pier] = []
    for x in (20, 60, 100, 140, 190, 250, 300, 350):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    for x in (200, 240):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    return tuple(piers)


def demo_piers_with_permanent(x_left: float, x_right: float) -> tuple[Pier, ...]:
    piers = list(demo_piers())
    for x in (x_left, x_right):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y, pier_type="permanent"))
    return tuple(piers)


def main() -> int:
    model = MctDocument.read(MODEL)
    plan = plan_launch_stages(
        model, demo_piers(), launch_direction=(1.0, 0.0)
    )
    assert plan.model_stage_count == 35
    assert abs(plan.station_shift - 0.0) < 1e-6
    assert abs(plan.bridge.head - 157.85) < 1e-6
    assert abs(plan.bridge.tail - 0.0) < 1e-6
    assert abs(plan.launch_end - 192.15) < 1e-6
    assert abs(plan.support_front - 188.05) < 1e-6
    assert abs(plan.support_rear + 0.15) < 1e-6
    assert plan.event_count == 11
    assert len(plan.stages) == 23
    assert plan.stages[0].name == "顶推1.95"
    assert plan.stages[-1].name == "最终状态"
    assert all(stage.kind != "initial" for stage in plan.stages)
    assert plan.stages[0].fixed_support == 4
    assert plan.frame.u == (-1.0, 0.0)
    guide_support = plan.supports[16]
    assert abs(guide_support.guide_t + 14.764) < 1e-6
    assert abs(guide_support.tie_t + 15.8) < 1e-6

    valid = plan_launch_stages(
        model, demo_piers_with_permanent(226.244, 382.244),
        launch_direction=(1.0, 0.0),
    )
    assert abs(valid.bridge.body_length - 158.0) < 1e-6
    assert abs(valid.bridge.body_center - 78.85) < 1e-6
    assert abs(valid.launch_end - 225.394) < 1e-6
    assert abs(valid.stages[-1].d - 225.394) < 1e-6
    final_tail = valid.bridge.body_tail + valid.launch_end
    final_head = valid.bridge.body_head + valid.launch_end
    assert abs(226.244 - final_tail - 1.0) < 1e-6
    assert abs(final_head - 382.244 - 1.0) < 1e-6

    warning = permanent_pier_warning(
        model, demo_piers_with_permanent(226.244, 386.634),
        launch_direction=(1.0, 0.0),
    )
    assert warning is not None
    assert "永久墩纵向跨度 160.390m 超过允许值 156.000m" in warning
    close_plan = plan_launch_stages(
        model, demo_piers_with_permanent(226.244, 386.634),
        launch_direction=(1.0, 0.0),
    )
    assert abs(close_plan.launch_end - 227.589) < 1e-6

    print(f"model_stage_count={plan.model_stage_count} (ignored by M2)")
    print(f"station_shift={plan.station_shift:.3f} head={plan.bridge.head:.3f} "
          f"D={plan.launch_end:.3f} events={plan.event_count} "
          f"stages={len(plan.stages)} support=[{plan.support_rear:.3f}, "
          f"{plan.support_front:.3f}]")
    for event in plan.events:
        print(f"  event d={event.distance:.3f} {event.kind} "
              f"supports={[e.support_index + 1 for e in event.events]}")
    for stage in plan.stages:
        fixed_id = (f"P{stage.fixed_support + 1:02d}"
                    if stage.fixed_support is not None else None)
        print(f"  {stage.index:2d} {stage.name:18s} {stage.kind:14s} "
              f"d={stage.d:8.3f} fixed={fixed_id} "
              f"active={len(stage.active_supports)}")
    print(f"permanent endpoint D={valid.launch_end:.3f} "
          f"body=[{valid.bridge.body_tail:.3f}, {valid.bridge.body_head:.3f}] "
          f"span-check=OK")
    print(f"permanent over-span warning={warning}")
    print("M2 self-check OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
