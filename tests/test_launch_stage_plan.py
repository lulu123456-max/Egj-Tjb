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
from src.midas_opt.launch_stage_plan import (  # noqa: E402
    permanent_pier_warning,
    plan_launch_stages,
    support_y_at_stage,
)
from src.midas_opt.mct_doc import MctDocument  # noqa: E402

SIMPLE_MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


class OffsetGuideResolver:
    """Test double for the reserved MIDAS support-y resolver interface."""

    def guide_y(self, input_y: float, input_kind: str) -> float | None:
        if input_kind == "guide":
            return input_y
        return -17.0 if input_y < 0 else 17.0

    def tie_y(self, input_y: float, input_kind: str) -> float | None:
        return input_y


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
        self.assertEqual(plan.station_shift, 0.0)
        self.assertEqual(plan.station_groups[0].raw_min, 20.0)
        self.assertEqual(plan.station_groups[0].normalized_min, 20.0)
        self.assertEqual(len(plan.station_groups), 10)
        self.assertAlmostEqual(plan.bridge.head, 157.85)
        self.assertAlmostEqual(plan.bridge.body_tail, -0.15)
        self.assertAlmostEqual(plan.bridge.body_head, 157.85)
        self.assertAlmostEqual(plan.bridge.body_length, 158.0)
        self.assertAlmostEqual(plan.bridge.body_center, 78.85)
        self.assertAlmostEqual(plan.bridge.guide_front, 188.05)
        self.assertEqual(plan.bridge.head_source, "guide_root")
        self.assertAlmostEqual(plan.bridge.tail, 0.0)
        self.assertAlmostEqual(plan.launch_end, 192.15)
        self.assertAlmostEqual(plan.support_front, 188.05)
        self.assertAlmostEqual(plan.support_rear, -0.15)
        self.assertEqual(plan.model_stage_count, 35)
        self.assertAlmostEqual(plan.events[0].distance, 1.95)

    def test_first_group_is_not_shifted_to_bridge_tail(self):
        plan = self.plan
        self.assertEqual(plan.bridge.tail, 0.0)
        self.assertEqual(plan.station_shift, 0.0)
        self.assertGreater(plan.station_groups[0].normalized_min, 0.0)
        self.assertEqual(plan.supports[0].x_b, 20.0)
        self.assertTrue(plan.supports[0].initially_active)

    def test_b_positive_direction_follows_model_orientation(self):
        # B sends +x as the launch direction.  This TJB template is drawn
        # with the guide at the opposite project end, so the resolved
        # project frame must point to -x while bridge data stays unchanged.
        self.assertEqual(self.plan.frame.u, (-1.0, 0.0))

    def test_events_and_stage_count(self):
        plan = self.plan
        distances = [round(event.distance, 2) for event in plan.events]
        self.assertEqual(distances, [
            1.95, 11.95, 20.15, 51.95, 60.15, 61.95,
            100.15, 111.95, 140.15, 161.95, 190.15,
        ])
        self.assertEqual(plan.event_count, 11)
        self.assertEqual(len(plan.stages), 23)
        self.assertNotIn("initial", [stage.kind for stage in plan.stages])
        self.assertEqual([stage.kind for stage in plan.stages[:2]],
                         ["before", "after_up"])
        self.assertEqual(plan.stages[0].name, "顶推1.95")
        self.assertEqual(plan.stages[-1].name, "最终状态")
        self.assertEqual(plan.stages[1].name, "顶推1.95-上墩")
        self.assertEqual(plan.stages[3].name, "顶推11.95-上墩")
        self.assertEqual(plan.stages[-1].d, 192.15)

    def test_first_and_final_support_states(self):
        first = self.plan.stages[0]
        self.assertEqual(first.active_supports, (0, 1, 2, 3, 4, 5, 6, 7))
        self.assertEqual(first.fixed_support, 4)
        final = self.plan.stages[-1]
        self.assertEqual(final.active_supports,
                         (10, 11, 12, 13, 14, 15, 16, 17, 18, 19))
        self.assertEqual(final.fixed_support, 10)

    def test_unified_support_events(self):
        support = self.plan.supports[0]
        self.assertEqual(support.kind, "tie")
        self.assertAlmostEqual(support.d_off, 20.15)
        guide = self.plan.supports[8]
        self.assertFalse(guide.initially_active)
        self.assertAlmostEqual(guide.d_on, 1.95)
        self.assertAlmostEqual(guide.d_off, 190.15)
        self.assertEqual(self.plan.events[0].kind, "up")
        self.assertEqual(
            tuple(event.support_index for event in self.plan.events[0].events),
            (8, 9),
        )
        # Fixed support candidates are all active supports, including guide
        # supports.  At d=140.15 the nearest active pier is the support pair
        # at x=200.
        self.assertEqual(self.plan.stages[16].fixed_support, 16)

    def test_permanent_piers_still_generate_supports_and_center_endpoint(self):
        """永久墩参与支承生成，但终点由永久墩中线决定，不再看最远临时墩。"""
        piers = demo_piers_with_permanent(226.244, 382.244)
        plan = plan_launch_stages(
            self.model, piers, self.profile, self.launch_direction
        )
        self.assertEqual(len(plan.supports), len(piers))
        # 永久墩跨距刚好为 158 - 2×1 = 156m，中心在 304.244m。
        self.assertAlmostEqual(plan.launch_end, 225.394)
        self.assertAlmostEqual(plan.stages[-1].d, 225.394)
        final_tail = plan.bridge.body_tail + plan.launch_end
        final_head = plan.bridge.body_head + plan.launch_end
        self.assertAlmostEqual(226.244 - final_tail, 1.0)
        self.assertAlmostEqual(final_head - 382.244, 1.0)
        permanent_supports = {
            index for index, support in enumerate(plan.supports)
            if support.x_b in (226.244, 382.244)
        }
        self.assertTrue(permanent_supports.issubset(plan.stages[-1].active_supports))

    def test_permanent_pier_span_over_limit_warns_without_failing(self):
        piers = demo_piers_with_permanent(226.244, 386.634)
        warning = permanent_pier_warning(
            self.model, piers, self.profile, self.launch_direction
        )
        self.assertIsNotNone(warning)
        self.assertIn("永久墩纵向跨度 160.390m 超过允许值 156.000m", warning)
        self.assertIn("请核对永久墩坐标", warning)

        plan = plan_launch_stages(
            self.model, piers, self.profile, self.launch_direction
        )
        self.assertAlmostEqual(plan.launch_end, 227.589)
        self.assertAlmostEqual(plan.stages[-1].d, 227.589)

    def test_support_y_switches_from_guide_to_tie(self):
        support = self.plan.supports[8]
        self.assertEqual(support.kind, "tie")
        self.assertAlmostEqual(support.guide_t, -14.764)
        self.assertAlmostEqual(support.tie_t, -15.8)
        self.assertAlmostEqual(
            support_y_at_stage(support, 1.95, self.plan.bridge), -14.764
        )
        self.assertAlmostEqual(
            support_y_at_stage(support, self.plan.launch_end, self.plan.bridge), -15.8
        )

    def test_support_y_resolver_can_be_injected(self):
        plan = plan_launch_stages(
            self.model, demo_piers(), self.profile, self.launch_direction,
            support_y_resolver=OffsetGuideResolver(),
        )
        self.assertAlmostEqual(plan.supports[16].guide_t, -17.0)
        self.assertEqual(plan.events, self.plan.events)
        self.assertEqual(plan.stages, self.plan.stages)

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

    def test_no_active_support_is_rejected(self):
        piers = (
            Pier(x=0.0, y=-15.8),
            Pier(x=300.0, y=-14.764),
            Pier(x=300.0, y=14.764),
        )
        with self.assertRaises(LaunchModelError) as ctx:
            plan_launch_stages(self.model, piers, self.profile, self.launch_direction)
        self.assertEqual(ctx.exception.code, "INVALID_COORDINATE")
        self.assertIn("没有活动支墩", str(ctx.exception))

    def test_empty_piers_is_rejected(self):
        with self.assertRaises(LaunchModelError) as ctx:
            plan_launch_stages(self.model, (), self.profile, self.launch_direction)
        self.assertEqual(ctx.exception.code, "EMPTY_PIERS")

    def test_short_window_is_rejected(self):
        piers = (Pier(x=0.0, y=-15.8),)
        with self.assertRaises(LaunchModelError) as ctx:
            plan_launch_stages(self.model, piers, self.profile, self.launch_direction)
        self.assertEqual(ctx.exception.code, "INVALID_COORDINATE")

    def test_negative_pier_x_is_rejected(self):
        piers = (
            Pier(x=-1.0, y=-15.8),
            Pier(x=300.0, y=-15.8),
        )
        with self.assertRaises(LaunchModelError) as ctx:
            plan_launch_stages(
                self.model, piers, self.profile, self.launch_direction
            )
        self.assertEqual(ctx.exception.code, "INVALID_COORDINATE")


if __name__ == "__main__":
    unittest.main()
