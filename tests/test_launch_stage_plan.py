# -*- coding: utf-8 -*-
"""M2 几何驱动的顶推阶段规划测试。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.launch_geometry import LaunchModelError, ModelLaunchProfile  # noqa: E402
from src.midas_opt.launch_stage_plan import plan_launch_stages  # noqa: E402
from src.midas_opt.mct_doc import MctDocument  # noqa: E402

SIMPLE_MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


def demo_piers() -> tuple[Pier, ...]:
    piers: list[Pier] = []
    for x in (20, 60, 100, 140, 190, 250, 300, 350):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    for x in (200, 240):
        for y in (-14.764, 14.764):
            piers.append(Pier(x=x, y=y))
    return tuple(piers)


class TestLaunchStagePlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = MctDocument.read(SIMPLE_MODEL)
        cls.profile = ModelLaunchProfile()
        cls.launch_direction = (1.0, 0.0)
        cls.plan = plan_launch_stages(
            cls.model, demo_piers(), cls.profile, cls.launch_direction
        )

    def test_window_is_derived_from_geometry(self):
        plan = self.plan
        self.assertEqual(plan.station_shift, 20.0)
        self.assertEqual(plan.station_groups[0].raw_min, 20.0)
        self.assertEqual(plan.station_groups[0].normalized_min, 0.0)
        self.assertEqual(len(plan.station_groups), 10)
        self.assertAlmostEqual(plan.bridge.head, 157.85)
        self.assertAlmostEqual(plan.bridge.guide_front, 188.05)
        self.assertEqual(plan.bridge.head_source, "guide_root")
        self.assertAlmostEqual(plan.launch_end, 172.15)
        self.assertEqual(plan.model_stage_count, 35)
        self.assertAlmostEqual(plan.events[0].distance, 0.15)

    def test_b_positive_direction_follows_model_orientation(self):
        # B sends +x as the launch direction.  This TJB template is drawn
        # with the guide at the opposite project end, so the resolved
        # project frame must point to -x while bridge data stays unchanged.
        self.assertEqual(self.plan.frame.u, (-1.0, 0.0))

    def test_events_and_stage_count(self):
        plan = self.plan
        distances = [round(event.distance, 2) for event in plan.events]
        self.assertEqual(distances, [0.15, 31.95, 40.15, 80.15, 120.15, 170.15])
        self.assertEqual(plan.event_count, 6)
        self.assertEqual(len(plan.stages), 14)
        self.assertEqual([stage.kind for stage in plan.stages[:3]],
                         ["initial", "before", "after_release"])
        self.assertEqual(plan.stages[0].name, "初始状态")
        self.assertEqual(plan.stages[-1].name, "最终状态")
        self.assertEqual(plan.stages[1].name, "顶推0.15")
        self.assertEqual(plan.stages[2].name, "顶推0.15-脱离")
        self.assertEqual(plan.stages[4].name, "顶推31.95-上墩")
        self.assertEqual(plan.stages[-1].d, 172.15)

    def test_initial_and_final_support_states(self):
        initial = self.plan.stages[0]
        self.assertEqual(initial.active_supports, (0, 1, 2, 3, 4, 5, 6, 7, 16, 17))
        self.assertEqual(initial.fixed_support, 4)
        final = self.plan.stages[-1]
        self.assertEqual(final.active_supports, (10, 11, 12, 13, 14, 15))
        self.assertEqual(final.fixed_support, 10)

    def test_initial_guide_and_tail_events(self):
        support = self.plan.supports[0]
        self.assertEqual(support.kind, "tie")
        self.assertAlmostEqual(support.d_off, 0.15)
        guide = self.plan.supports[16]
        self.assertTrue(guide.initially_active)
        self.assertAlmostEqual(guide.d_off, 22.15)
        self.assertEqual(self.plan.events[1].kind, "up")
        self.assertEqual(
            tuple(event.support_index for event in self.plan.events[1].events),
            (18, 19),
        )

    def test_stage_count_does_not_depend_on_old_stages(self):
        lines = self.model.text.splitlines()
        start = next(
            index for index, line in enumerate(lines)
            if line.strip().split()
            and line.strip().split()[0].upper() == "*STAGE"
        )
        end = next(index for index in range(start + 1, len(lines))
                   if lines[index].startswith("*"))
        one_stage_text = "\n".join(
            lines[:start + 1]
            + ["NAME=初始状态"]
            + lines[end:]
        )
        one_stage = MctDocument(one_stage_text, source=SIMPLE_MODEL, encoding="gbk")
        plan = plan_launch_stages(
            one_stage, demo_piers(), self.profile, self.launch_direction
        )
        self.assertEqual(plan.model_stage_count, 1)
        self.assertEqual(plan.event_count, self.plan.event_count)
        self.assertEqual(plan.stages, self.plan.stages)
        self.assertEqual(plan.events, self.plan.events)

    def test_no_active_tie_support_is_rejected(self):
        piers = (
            Pier(x=0.0, y=-15.8),
            Pier(x=300.0, y=-14.764),
            Pier(x=300.0, y=14.764),
        )
        with self.assertRaises(LaunchModelError) as ctx:
            plan_launch_stages(self.model, piers, self.profile, self.launch_direction)
        self.assertEqual(ctx.exception.code, "INVALID_COORDINATE")
        self.assertIn("活动系梁支墩", str(ctx.exception))

    def test_empty_piers_is_rejected(self):
        with self.assertRaises(LaunchModelError) as ctx:
            plan_launch_stages(self.model, (), self.profile, self.launch_direction)
        self.assertEqual(ctx.exception.code, "EMPTY_PIERS")

    def test_short_window_is_rejected(self):
        piers = (Pier(x=0.0, y=-15.8),)
        with self.assertRaises(LaunchModelError) as ctx:
            plan_launch_stages(self.model, piers, self.profile, self.launch_direction)
        self.assertEqual(ctx.exception.code, "INVALID_COORDINATE")


if __name__ == "__main__":
    unittest.main()
