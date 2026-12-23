# -*- coding: utf-8 -*-
"""M2 看板数据与 HTML 生成测试。"""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.launch_stage_plan import plan_launch_stages  # noqa: E402
from src.midas_opt.launch_stage_viewer import (  # noqa: E402
    build_viewer_payload,
    render_viewer_html,
)
from src.midas_opt.mct_doc import MctDocument  # noqa: E402

SIMPLE_MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


def demo_piers() -> tuple[Pier, ...]:
    piers: list[Pier] = []
    for x in (20, 60, 100, 140, 190, 250, 300, 350):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    for x in (200, 240):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    return tuple(piers)


class TestLaunchStageViewer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        model = MctDocument.read(SIMPLE_MODEL)
        cls.plan = plan_launch_stages(
            model, demo_piers(), launch_direction=(-1.0, 0.0)
        )
        cls.payload = build_viewer_payload(
            cls.plan,
            case_id="DEMO",
            model_name="TJB_S35_beams.mct",
            launch_direction=(-1.0, 0.0),
        )

    def test_payload_mapping(self):
        payload = self.payload
        self.assertEqual(payload["meta"]["model_stage_count"], 35)
        self.assertEqual(payload["summary"]["stage_count"], 23)
        self.assertEqual(payload["summary"]["event_count"], 11)
        self.assertAlmostEqual(payload["support_system"]["front"], 188.05)
        self.assertAlmostEqual(payload["support_system"]["rear"], -0.15)
        self.assertEqual(
            [round(value, 3) for value in payload["y_mapping"]["guide"]],
            [-14.764, 14.764],
        )
        self.assertEqual(
            [round(value, 3) for value in payload["y_mapping"]["tie"]],
            [-15.8, 15.8],
        )
        self.assertAlmostEqual(payload["summary"]["launch_end"], 192.15)
        self.assertAlmostEqual(payload["normalization"]["first_group_raw_min"], 20.0)
        self.assertAlmostEqual(payload["normalization"]["station_shift"], 0.0)
        self.assertAlmostEqual(payload["normalization"]["first_group_normalized_min"], 20.0)
        self.assertAlmostEqual(payload["normalization"]["last_group_normalized_max"], 350.0)

    def test_supports_stages_and_events(self):
        first = self.payload["supports"][0]
        self.assertEqual(first["raw_x"], 20.0)
        self.assertEqual(first["raw_y"], -15.8)
        self.assertEqual(first["x"], 20.0)
        self.assertTrue(first["initially_active"])
        self.assertAlmostEqual(first["guide_t"], -14.764)
        self.assertAlmostEqual(first["tie_t"], -15.8)
        self.assertEqual(first["event"]["kind"], "release")
        stage = self.payload["stages"][0]
        self.assertEqual(stage["name"], "顶推1.95")
        self.assertEqual(stage["fixed_support_id"], "P05")
        self.assertNotIn("P17", stage["active_support_ids"])
        self.assertEqual(self.payload["events"][1]["kind"], "up")
        self.assertEqual(self.payload["events"][1]["support_ids"], ["P17", "P18"])

    def test_html_is_self_contained_and_embeds_payload(self):
        html = render_viewer_html(self.payload)
        self.assertIn("<title>M2 顶推阶段规划看板</title>", html)
        self.assertIn("拼主拱", html)
        self.assertIn("拼导梁", html)
        self.assertIn("桥尾固定在 x=0", html)
        self.assertIn("统一支承线", html)
        self.assertNotIn("活动系梁支墩", html)
        match = re.search(
            r'<script id="m2-data" type="application/json">(.*?)</script>',
            html, re.S,
        )
        self.assertIsNotNone(match)
        embedded = json.loads(match.group(1))
        self.assertEqual(embedded["meta"]["case_id"], "DEMO")
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)


if __name__ == "__main__":
    unittest.main()
