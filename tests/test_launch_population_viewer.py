# -*- coding: utf-8 -*-
"""初始种群批量看板测试。"""
from __future__ import annotations

import base64
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.exchange import build_analysis_request, parse_analysis_request  # noqa: E402
from src.midas_opt.launch_geometry import ModelLaunchProfile  # noqa: E402
from src.midas_opt.launch_population_viewer import (  # noqa: E402
    build_population_viewer_payload,
    render_population_viewer_html,
)
from src.midas_opt.mct_doc import MctDocument  # noqa: E402

SIMPLE_MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


def _request() -> dict:
    valid_piers = [
        (0.0, -15.8), (0.0, 15.8),
        (50.0, -15.8), (50.0, 15.8),
        (100.0, -15.8), (100.0, 15.8),
        (150.0, -15.8), (150.0, 15.8),
        (200.0, -15.8), (200.0, 15.8),
    ]
    return build_analysis_request(
        "TASK-GA-INIT",
        "TiedArchBridge_Push_01",
        [
            {
                "case_id": "G0000_I001",
                "generation": 0,
                "individual_id": 1,
                "piers": [(0.0, -15.8), (0.0, 15.8),
                           (50.0, -15.8), (50.0, 15.8)],
            },
            {
                "case_id": "G0000_I002",
                "generation": 0,
                "individual_id": 2,
                "piers": valid_piers,
            },
        ],
    )


class TestLaunchPopulationViewer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = MctDocument.read(SIMPLE_MODEL)
        cls.request = parse_analysis_request(_request())
        cls.profile = ModelLaunchProfile()
        cls.payload = build_population_viewer_payload(
            cls.model,
            cls.request,
            model_name=SIMPLE_MODEL.name,
            source_name="GA_InitialPopulation(3).json",
            profile=cls.profile,
        )

    def test_valid_and_invalid_individuals(self):
        meta = self.payload["meta"]
        self.assertEqual(meta["total"], 2)
        self.assertEqual(meta["valid"], 1)
        self.assertEqual(meta["invalid"], 1)
        first, second = self.payload["cases"]
        self.assertFalse(first["valid"])
        self.assertEqual(first["case_id"], "G0000_I001")
        self.assertIsNone(first["viewer_b64"])
        self.assertEqual(first["error_code"], "INVALID_COORDINATE")
        self.assertTrue(second["valid"])
        self.assertEqual(second["case_id"], "G0000_I002")
        self.assertGreater(second["events"], 0)
        self.assertGreater(second["stages"], 0)
        self.assertIsNotNone(second["viewer_b64"])

    def test_embedded_case_viewer_is_self_contained(self):
        viewer = base64.b64decode(self.payload["cases"][1]["viewer_b64"]).decode("utf-8")
        self.assertIn("<title>M2 顶推阶段规划看板</title>", viewer)
        self.assertNotIn("http://", viewer)
        self.assertNotIn("https://", viewer)

    def test_population_page_has_number_selector(self):
        html = render_population_viewer_html(self.payload)
        self.assertIn("选择数据编号", html)
        self.assertIn("G0000_I001", html)
        self.assertIn("G0000_I002", html)
        self.assertIn("不合理", html)
        self.assertIn("caseGrid", html)
        self.assertNotIn("__POPULATION_VIEWER_DATA__", html)


if __name__ == "__main__":
    unittest.main()
