# -*- coding: utf-8 -*-
"""顶推坐标及导梁/系梁支承线识别测试。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.launch_geometry import (  # noqa: E402
    LaunchModelError,
    ModelLaunchProfile,
    build_support_index,
    launch_frame,
    locate_supports,
)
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


class TestLaunchGeometry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = MctDocument.read(SIMPLE_MODEL)
        cls.profile = ModelLaunchProfile()
        cls.frame = launch_frame(cls.model, cls.profile, (-1.0, 0.0))
        cls.index = build_support_index(cls.model, cls.profile, cls.frame)

    def test_frame(self):
        self.assertEqual(self.frame.origin, (156.85, 15.8))
        self.assertEqual(self.frame.u, (-1.0, 0.0))
        self.assertEqual(self.frame.v, (0.0, 1.0))
        self.assertEqual(self.frame.b_to_model(20.0, -15.8), (136.85, 0.0))
        self.assertEqual(self.frame.project((136.85, 0.0)), (20.0, -15.8))

    def test_support_lines(self):
        self.assertEqual(len(self.index.lines["tie"]), 2)
        self.assertEqual(len(self.index.lines["guide"]), 2)
        self.assertEqual(
            sorted(round(line.t, 3) for line in self.index.lines["tie"]),
            [-15.8, 15.8],
        )
        outer = [line for line in self.index.lines["guide"] if abs(line.t) > 10]
        self.assertEqual(len(outer), 2)
        for line in self.index.lines["tie"]:
            self.assertAlmostEqual(line.s_min, -0.15)
            self.assertAlmostEqual(line.s_max, 157.85)
        for line in outer:
            self.assertAlmostEqual(line.s_min, 157.85)
            self.assertAlmostEqual(line.s_max, 188.05)

    def test_locate_supports(self):
        supports = locate_supports(
            demo_piers(), self.model, self.profile, self.frame, self.index
        )
        self.assertEqual(len(supports), 20)
        self.assertEqual(supports[0].kind, "tie")
        self.assertAlmostEqual(supports[0].t, -15.8)
        self.assertAlmostEqual(supports[0].ground[0], 136.85)
        self.assertAlmostEqual(supports[0].ground[1], 0.0)
        self.assertEqual(supports[-1].kind, "guide")
        self.assertAlmostEqual(supports[-1].t, 14.764)
        self.assertAlmostEqual(supports[-1].guide_t, 14.764)
        self.assertAlmostEqual(supports[-1].tie_t, 15.8)
        self.assertTrue(all(support.y_snap <= self.profile.support_tolerance_m
                            for support in supports))

    def test_snaps_within_tolerance(self):
        pier = Pier(x=20.0, y=15.81)
        support = locate_supports(
            (pier,), self.model, self.profile, self.frame, self.index
        )[0]
        self.assertEqual(support.kind, "tie")
        self.assertAlmostEqual(support.t, 15.8)
        self.assertAlmostEqual(support.tie_t, 15.8)
        self.assertAlmostEqual(support.guide_t, 14.764)
        self.assertAlmostEqual(support.y_snap, 0.01)

    def test_tie_input_maps_to_guide_line(self):
        supports = locate_supports(
            (Pier(x=200.0, y=-15.8),), self.model, self.profile,
            self.frame, self.index,
        )
        support = supports[0]
        self.assertEqual(support.kind, "tie")
        self.assertAlmostEqual(support.tie_t, -15.8)
        self.assertAlmostEqual(support.guide_t, -14.764)

    def test_inner_guide_lines_are_ignored(self):
        with self.assertRaises(LaunchModelError) as ctx:
            locate_supports(
                (Pier(x=200.0, y=9.48),), self.model,
                replace(self.profile, snap_support_y=False),
                self.frame, self.index,
            )
        self.assertEqual(ctx.exception.code, "INVALID_COORDINATE")

    def test_invalid_transverse_coordinate(self):
        with self.assertRaises(LaunchModelError) as ctx:
            locate_supports(
                (Pier(x=20.0, y=0.0),), self.model,
                replace(self.profile, snap_support_y=False),
                self.frame, self.index,
            )
        self.assertEqual(ctx.exception.code, "INVALID_COORDINATE")

    def test_off_line_y_snaps_to_nearest_tie_support_line(self):
        supports = locate_supports(
            (
                Pier(x=20.0, y=17.176, pier_type="permanent"),
                Pier(x=60.0, y=-16.277, pier_type="permanent"),
                Pier(x=100.0, y=0.0),
            ),
            self.model, self.profile, self.frame, self.index,
        )
        self.assertEqual([support.kind for support in supports], ["tie"] * 3)
        for support, expected in zip(supports, (15.8, -15.8, 15.8)):
            self.assertAlmostEqual(support.t, expected)
        self.assertAlmostEqual(supports[0].y_snap, 1.376)
        self.assertAlmostEqual(supports[0].tie_t, 15.8)
        self.assertAlmostEqual(supports[0].guide_t, 14.764)

    def test_profile_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            path.write_text(json.dumps({
                "tail_origin": [100.0, 2.0],
                "transverse_sign": -1,
                "support_tolerance_m": 0.02,
            }), encoding="utf-8")
            profile = ModelLaunchProfile.load(SIMPLE_MODEL, explicit=path)
            self.assertEqual(profile.tail_origin, (100.0, 2.0))
            self.assertEqual(profile.support_tolerance_m, 0.02)
            frame = launch_frame(self.model, profile, (-1.0, 0.0))
            self.assertEqual(frame.origin, (100.0, 2.0))
            self.assertEqual(frame.v, (0.0, -1.0))
        with self.assertRaises(LaunchModelError):
            ModelLaunchProfile.load(SIMPLE_MODEL, explicit=Path("missing-profile.json"))

    def test_invalid_launch_direction(self):
        with self.assertRaises(LaunchModelError):
            launch_frame(self.model, self.profile, (0.0, 0.0))
        with self.assertRaises(LaunchModelError):
            launch_frame(self.model, self.profile, (1.0,))


if __name__ == "__main__":
    unittest.main()
