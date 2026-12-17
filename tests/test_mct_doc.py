# -*- coding: utf-8 -*-
"""MCT 模板只读解析测试（以简化后的 TJB 模型为准）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.mct_doc import (  # noqa: E402
    MctDocument,
    expand_ids,
)

SIMPLE_MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


class TestMctDoc(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model = MctDocument.read(SIMPLE_MODEL)

    def test_model_counts(self):
        self.assertEqual(len(self.model.nodes), 2969)
        self.assertEqual(len(self.model.elements), 3029)
        self.assertEqual(len(self.model.stages), 35)
        self.assertEqual(len(self.model.groups), 24)
        self.assertEqual(len(self.model.constraints), 119)
        self.assertEqual(len(self.model.boundary_groups), 70)
        self.assertTrue(all(element.is_beam for element in self.model.elements.values()))

    def test_groups_and_stage_names(self):
        for name in ("主拱", "系梁", "导梁"):
            self.assertIn(name, self.model.groups)
            self.assertTrue(self.model.groups[name].elems)
        self.assertNotIn("临时墩支承梁", self.model.groups)
        self.assertEqual(self.model.stages[0].name, "拼主拱")
        self.assertEqual(self.model.stages[-1].name, "拆除导梁")
        event_names = [
            stage.name for stage in self.model.stages
            if "-上" in stage.name or "脱离" in stage.name
        ]
        self.assertEqual(len(event_names), 16)
        self.assertTrue(any(name.endswith("-脱离") for name in event_names))

    def test_beam_connectivity(self):
        for element in self.model.elements.values():
            self.assertEqual(element.nodes, (element.ni, element.nj))
            self.assertIn(element.ni, self.model.nodes)
            self.assertIn(element.nj, self.model.nodes)
            self.assertEqual(
                [node.id for node in self.model.beam_ends(element.id)],
                [element.ni, element.nj],
            )

    def test_stage_actions(self):
        first = self.model.stages[0]
        self.assertEqual(first.action_order, ["AELEM", "ABNDR", "ALOAD"])
        self.assertIn("AELEM", first.actions)
        self.assertEqual(self.model.list_actions("1, 2 ,3"), ["1", "2", "3"])
        self.assertEqual(
            self.model.pair_actions("1, 2, 3, 4"),
            [("1", "2"), ("3", "4")],
        )

    def test_id_expansion(self):
        self.assertEqual(expand_ids("1 3to5 7to11by2"), {1, 3, 4, 5, 7, 9, 11})
        with self.assertRaises(ValueError):
            expand_ids("1 2to5by0")


if __name__ == "__main__":
    unittest.main()
