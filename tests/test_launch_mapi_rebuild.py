# -*- coding: utf-8 -*-
"""M3 API rebuild tests using an in-memory MAPI backend."""
from __future__ import annotations

import copy
import json
import math
import sys
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.launch_geometry import LaunchModelError, ModelLaunchProfile  # noqa: E402
from src.midas_opt.launch_mapi_rebuild import (  # noqa: E402
    plan_launch_mapi_rebuild,
    rebuild_launch_model_via_api,
    split_beam_loads,
)
from src.midas_opt.launch_stage_plan import plan_launch_stages  # noqa: E402
from src.midas_opt.mapi_model import (  # noqa: E402
    HttpMapiGateway,
    MapiModelError,
    MapiRawModel,
    read_api_model,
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


def shorter_piers() -> tuple[Pier, ...]:
    return tuple(
        Pier(x=x, y=y)
        for x in (20, 100, 180, 250, 300, 350)
        for y in (-15.8, 15.8)
    )


def evenly_spaced_population_piers() -> tuple[Pier, ...]:
    """A real GA_InitialPopulation(3) case, with 14 supports and 20 stages."""
    return tuple(
        Pier(x=x, y=y)
        for x in (
            28.577536,
            82.888418,
            137.199301,
            191.510183,
            245.821065,
            300.131947,
            354.442829,
        )
        for y in (-15.8, 15.8)
    )


def _to_api_raw(model: MctDocument) -> MapiRawModel:
    nodes = {
        str(node_id): {"X": node.x, "Y": node.y, "Z": node.z}
        for node_id, node in model.nodes.items()
    }
    elements = {
        str(element_id): {
            "TYPE": element.type,
            "MATL": element.mat,
            "SECT": element.sect,
            "NODE": list(element.nodes) if element.nodes else [element.ni, element.nj],
            "ANGLE": element.angle,
        }
        for element_id, element in model.elements.items()
    }
    groups = {
        str(index): {
            "NAME": group.name,
            "N_LIST": sorted(group.nodes),
            "E_LIST": sorted(group.elems),
            "P_TYPE": group.plane or "0",
        }
        for index, group in enumerate(model.groups.values(), 1)
    }
    boundary_groups = {
        str(index): {"NAME": group.name, "AUTOTYPE": 0}
        for index, group in enumerate(model.boundary_groups, 1)
    }

    constraints: dict[str, dict[str, Any]] = {}
    item_id = 0
    for row in model.constraints:
        for node_id in sorted(row.nodes):
            item_id += 1
            constraints.setdefault(str(node_id), {"ITEMS": []})["ITEMS"].append(
                {
                    "ID": item_id,
                    "GROUP_NAME": row.group,
                    "CONSTRAINT": row.dof if len(row.dof) == 7 else row.dof + "0",
                }
            )

    stages: dict[str, dict[str, Any]] = {}
    for number, stage in enumerate(model.stages, 1):
        record: dict[str, Any] = {
            "NAME": stage.name,
            "NO": number,
            "DURATION": 0,
            "bSV_RSLT": True,
            "bSV_STEP": False,
            "bLOAD_STEP": False,
            "ADD_STEP": [],
        }
        for source, target, fields in (
            ("AELEM", "ACT_ELEM", ("GRUP_NAME", "AGE")),
            ("DELEM", "DACT_ELEM", ("GRUP_NAME", "REDIST")),
            ("ABNDR", "ACT_BNGR", ("BNGR_NAME", "POS")),
            ("ALOAD", "ACT_LOAD", ("LOAD_NAME", "DAY")),
            ("DLOAD", "DACT_LOAD", ("LOAD_NAME", "DAY")),
        ):
            for text in stage.actions.get(source, []):
                for name, value in model.pair_actions(text):
                    record.setdefault(target, []).append({
                        fields[0]: name,
                        fields[1]: int(value) if source in ("AELEM", "DELEM") else (value or ("ORIGINAL" if target == "ACT_BNGR" else "FIRST")),
                    })
        for text in stage.actions.get("DBNDR", []):
            record.setdefault("DACT_BNGR", []).extend(model.list_actions(text))
        stages[str(number)] = record

    return MapiRawModel(
        nodes=nodes,
        elements=elements,
        groups=groups,
        constraints=constraints,
        boundary_groups=boundary_groups,
        stages=stages,
        beam_loads={},
    )


class FakeMapiGateway:
    """Small in-memory MAPI DB used to test API-side writes."""

    _ATTR = {
        "NODE": "nodes",
        "ELEM": "elements",
        "GRUP": "groups",
        "CONS": "constraints",
        "BNGR": "boundary_groups",
        "STAG": "stages",
        "BMLD": "beam_loads",
    }

    def __init__(self, raw: MapiRawModel, *, fail_on: str | None = None) -> None:
        self.initial = copy.deepcopy(raw)
        self.current = copy.deepcopy(raw)
        self.opened: list[str] = []
        self.saved: list[str] = []
        self.saved_models: dict[str, MapiRawModel] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail_on = fail_on

    def open_model(self, path: str) -> Any:
        self.opened.append(path)
        self.current = copy.deepcopy(self.saved_models.get(path, self.initial))
        return {"message": "ok"}

    def save_as(self, path: str) -> Any:
        self.saved.append(path)
        self.saved_models[path] = copy.deepcopy(self.current)
        return {"message": "ok"}

    def get_db(self, code: str) -> dict[str, Any]:
        self.calls.append(("get", code))
        return {code: copy.deepcopy(getattr(self.current, self._ATTR[code]))}

    def put_db(self, code: str, assignments: dict[str, Any]) -> Any:
        self.calls.append(("put", code))
        if self.fail_on == code:
            raise RuntimeError(f"injected failure on {code}")
        target = getattr(self.current, self._ATTR[code])
        for key, value in assignments.items():
            target[str(key)] = copy.deepcopy(value)
        return {"message": "ok"}

    def delete_db(self, code: str) -> Any:
        self.calls.append(("delete", code))
        getattr(self.current, self._ATTR[code]).clear()
        return {"message": "ok"}

    def delete_db_items(self, code: str, ids: list[int]) -> Any:
        self.calls.append(("delete_items", code))
        target = getattr(self.current, self._ATTR[code])
        for item_id in ids:
            target.pop(str(item_id), None)
        return {"message": "ok"}


class TestMapiPlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.base_mct = MctDocument.read(SIMPLE_MODEL)
        cls.base_raw = _to_api_raw(cls.base_mct)
        cls.geometry = cls.base_raw.geometry_model()
        cls.plan = plan_launch_mapi_rebuild(
            cls.base_raw, cls.geometry, demo_piers()
        )

    def test_geometry_from_api_snapshot_matches_mct_plan(self) -> None:
        via_mct = plan_launch_stages(self.base_mct, demo_piers())
        via_api = plan_launch_stages(self.geometry, demo_piers())
        self.assertEqual(len(via_api.stages), len(via_mct.stages))
        self.assertEqual(
            [stage.name for stage in via_api.stages],
            [stage.name for stage in via_mct.stages],
        )
        self.assertAlmostEqual(via_api.bridge.head, via_mct.bridge.head)

    def test_stage_count_is_derived_not_fixed(self) -> None:
        self.assertEqual(len(self.plan.stage_names), len(self.plan.planning.stages) + 3)
        self.assertEqual(
            self.plan.stage_names,
            (
                "拼主拱",
                "拼导梁",
                *(stage.name for stage in self.plan.planning.stages),
                "拆导梁",
            ),
        )
        shorter = plan_launch_mapi_rebuild(
            self.base_raw, self.geometry, shorter_piers()
        )
        self.assertNotEqual(
            len(shorter.stage_names), len(self.plan.stage_names)
        )
        self.assertEqual(len(shorter.stage_names), len(shorter.planning.stages) + 3)

    def test_sub_millimetre_contacts_are_not_split_into_zero_length_beams(self) -> None:
        plan = plan_launch_mapi_rebuild(
            self.base_raw, self.geometry, evenly_spaced_population_piers()
        )
        self.assertEqual(len(plan.stage_names), 20)
        self.assertTrue(plan.new_element_ids)

        def coordinates(node_id: int) -> tuple[float, float, float]:
            if str(node_id) in plan.node_assignments:
                item = plan.node_assignments[str(node_id)]
                return float(item["X"]), float(item["Y"]), float(item["Z"])
            item = self.base_raw.nodes[str(node_id)]
            return float(item["X"]), float(item["Y"]), float(item["Z"])

        for element_id in plan.new_element_ids:
            node_a, node_b = plan.element_assignments[str(element_id)]["NODE"]
            self.assertGreater(
                math.dist(coordinates(node_a), coordinates(node_b)),
                2e-3,
                f"新单元 {element_id} 过短，MIDAS 会拒绝",
            )

    def test_assembly_support_states_follow_base_structure(self) -> None:
        arch, guide = self.plan.support_states[:2]
        self.assertEqual(arch.name, "拼主拱")
        self.assertFalse(arch.guide_active)
        self.assertEqual(len(arch.active_supports), 8)
        self.assertTrue(guide.guide_active)
        self.assertEqual(len(guide.active_supports), 8)
        # Both initial assembly force stages are at the bridge-tail x=0.
        self.assertEqual(arch.distance, 0.0)
        self.assertEqual(guide.distance, 0.0)
        self.assertEqual(arch.fixed_support, 2)
        self.assertEqual(guide.fixed_support, 2)
        # The guide stage has the same initial supports as the main bridge
        # stage; it differs by the guide structural group and loads.
        self.assertEqual(
            set(guide.active_supports) - set(arch.active_supports), set()
        )
        self.assertEqual(self.plan.stage_names[:2], ("拼主拱", "拼导梁"))

    def test_permanent_piers_are_generated_from_b_coordinates(self) -> None:
        piers = tuple(
            Pier(
                x=pier.x,
                y=pier.y,
                pier_type="permanent" if index % 2 == 0 else "temporary",
            )
            for index, pier in enumerate(demo_piers())
        )
        plan = plan_launch_mapi_rebuild(self.base_raw, self.geometry, piers)
        self.assertEqual(len(plan.planning.supports), len(piers))
        self.assertIn("落梁支座", plan.removed_support_groups)
        self.assertEqual(len(plan.support_states), len(self.plan.support_states))
        self.assertEqual(len(plan.stage_names), len(self.plan.stage_names))
        self.assertNotIn(
            "落梁支座",
            {str(item.get("NAME", "")) for item in plan.boundary_group_assignments.values()},
        )

    def test_support_groups_and_constraints(self) -> None:
        self.assertEqual(
            len(self.plan.support_states),
            len(self.plan.planning.stages) + 2,
        )
        self.assertEqual(
            len(self.plan.boundary_group_assignments),
            len(self.plan.support_states),
        )
        for state in self.plan.support_states:
            self.assertTrue(state.group_name.startswith("TEMP_SUP_GEN_"))
            constraints = [
                item
                for entry in self.plan.constraint_assignments.values()
                for item in entry.get("ITEMS", [])
                if item.get("GROUP_NAME") == state.group_name
            ]
            self.assertEqual(len(constraints), len(state.active_supports))
            fixed = [item for item in constraints if item.get("CONSTRAINT") == "1110000"]
            self.assertEqual(len(fixed), 1)
            self.assertEqual(
                {item.get("CONSTRAINT") for item in constraints},
                {"1110000", "0110000"},
            )

    def test_all_base_support_constraints_removed_but_link_groups_kept(self) -> None:
        """旧支座约束全部清空；承载结构连接的边界组保留。"""
        base_names = {
            str(item.get("NAME", "")).strip()
            for item in self.base_raw.boundary_groups.values()
            if str(item.get("NAME", "")).strip()
        }
        support_names = {
            str(item.get("GROUP_NAME", "")).strip()
            for entry in self.base_raw.constraints.values()
            for item in entry.get("ITEMS", [])
            if isinstance(item, dict)
        }
        link_names = base_names - support_names
        removed = set(self.plan.removed_support_groups)
        self.assertEqual(removed, support_names)
        self.assertIn("顶推2.7m", removed)
        self.assertIn("拼梁支撑", removed)
        self.assertIn("落梁支座", removed)
        self.assertNotIn("导梁", removed)
        self.assertIn("导梁", link_names)
        self.assertEqual(
            len(self.plan.boundary_group_deletes),
            sum(
                1
                for item in self.base_raw.boundary_groups.values()
                if str(item.get("NAME", "")).strip() in support_names
            ),
        )

        boundary_actions = {
            str(item.get("BNGR_NAME", "") if isinstance(item, dict) else item).strip()
            for stage in self.plan.stage_assignments.values()
            for key in ("ACT_BNGR", "DACT_BNGR")
            for item in stage.get(key, [])
        }
        self.assertFalse(boundary_actions & support_names)
        new_groups = {state.group_name for state in self.plan.support_states}
        self.assertTrue(new_groups)
        self.assertTrue(boundary_actions.issubset(new_groups | link_names))
        self.assertTrue(boundary_actions & link_names)

    def test_base_structure_and_load_actions_are_preserved(self) -> None:
        base = {stage.name: stage for stage in self.base_mct.stages}
        new_arch = self.plan.stage_assignments["1"]
        base_arch = base["拼主拱"]
        self.assertEqual(new_arch.get("ACT_ELEM"), [
            {"GRUP_NAME": name, "AGE": int(value or 0)}
            for text in base_arch.actions.get("AELEM", [])
            for name, value in self.base_mct.pair_actions(text)
        ])
        self.assertEqual(
            new_arch.get("ACT_LOAD"),
            [
                {"LOAD_NAME": name, "DAY": value or "FIRST"}
                for text in base_arch.actions.get("ALOAD", [])
                for name, value in self.base_mct.pair_actions(text)
            ],
        )
        new_final = self.plan.stage_assignments[str(len(self.plan.stage_assignments))]
        base_final = base["拆除导梁"]
        self.assertEqual(new_final.get("DACT_ELEM"), [
            {"GRUP_NAME": name, "REDIST": int(value or 0)}
            for text in base_final.actions.get("DELEM", [])
            for name, value in self.base_mct.pair_actions(text)
        ])
        self.assertIn("导梁", new_final.get("DACT_BNGR", []))

    def test_contact_y_uses_guide_line_in_guide_assembly(self) -> None:
        plan = plan_launch_mapi_rebuild(
            self.base_raw, self.geometry, shorter_piers()
        )
        guide_state = plan.support_states[1]
        support = next(
            item for item in plan.planning.supports
            if abs(item.x_b - 180.0) < 1e-6 and item.y_b < 0
        )
        support_id = support.index
        node_id = guide_state.contact_nodes[support_id]
        node = plan.node_assignments.get(str(node_id))
        if node is None:
            node = self.base_raw.nodes[str(node_id)]
        x = float(node["X"])
        y = float(node["Y"])
        s, t = plan.planning.frame.project((x, y))
        self.assertAlmostEqual(s, support.x_b, places=4)
        self.assertAlmostEqual(t, support.guide_t, places=4)

    def test_new_geometry_is_added_to_parent_groups(self) -> None:
        self.assertTrue(self.plan.new_node_ids)
        self.assertTrue(self.plan.new_element_ids)
        self.assertTrue(self.plan.split_elements)
        assigned_groups = self.plan.group_assignments
        all_elems = {
            int(element_id)
            for group in assigned_groups.values()
            for element_id in group.get("E_LIST", [])
        }
        self.assertTrue(set(self.plan.new_element_ids).issubset(all_elems))
        all_nodes = {
            int(node_id)
            for group in assigned_groups.values()
            for node_id in group.get("N_LIST", [])
        }
        self.assertTrue(set(self.plan.new_node_ids).issubset(all_nodes))


class TestMapiApply(unittest.TestCase):
    def test_apply_creates_stages_and_removes_old_support_groups(self) -> None:
        raw = _to_api_raw(MctDocument.read(SIMPLE_MODEL))
        gateway = FakeMapiGateway(raw)
        result = rebuild_launch_model_via_api(
            gateway,
            "base.mcb",
            demo_piers(),
            output_model="candidate.mcb",
        )
        self.assertEqual(
            gateway.opened,
            [str(Path("base.mcb").resolve()), str(Path("candidate.mcb").resolve())],
        )
        self.assertEqual(gateway.saved, [str(Path("candidate.mcb").resolve())])
        final_stages = gateway.current.stages
        final_names = [
            str(final_stages[key]["NAME"])
            for key in sorted(final_stages, key=lambda item: int(item))
        ]
        self.assertEqual(final_names, list(result.stage_names))
        self.assertEqual(len(final_names), len(result.planning.stages) + 3)
        self.assertEqual(final_names[-1], "拆导梁")
        final_groups = {
            str(item.get("NAME", ""))
            for item in gateway.current.boundary_groups.values()
        }
        self.assertNotIn("顶推2.7m", final_groups)
        self.assertNotIn("落梁支座", final_groups)
        self.assertIn("TEMP_SUP_GEN_001", final_groups)
        new_group_names = {state.group_name for state in result.support_states}
        support_names = {
            str(item.get("GROUP_NAME", "")).strip()
            for entry in raw.constraints.values()
            for item in entry.get("ITEMS", [])
            if isinstance(item, dict)
        }
        link_names = {
            str(item.get("NAME", "")).strip()
            for item in raw.boundary_groups.values()
            if str(item.get("NAME", "")).strip()
        } - support_names
        self.assertFalse(final_groups & set(result.removed_support_groups))
        self.assertTrue(link_names.issubset(final_groups))
        constraint_groups = {
            str(item.get("GROUP_NAME", "")).strip()
            for entry in gateway.current.constraints.values()
            for item in entry.get("ITEMS", [])
            if isinstance(item, dict)
        }
        self.assertTrue(constraint_groups)
        self.assertTrue(constraint_groups.issubset(new_group_names))
        final_boundary_actions = {
            str(item.get("BNGR_NAME", "") if isinstance(item, dict) else item).strip()
            for stage in final_stages.values()
            for key in ("ACT_BNGR", "DACT_BNGR")
            for item in stage.get(key, [])
        }
        self.assertTrue(
            final_boundary_actions.issubset(new_group_names | link_names)
        )

    def test_dry_run_does_not_modify_or_save(self) -> None:
        raw = _to_api_raw(MctDocument.read(SIMPLE_MODEL))
        gateway = FakeMapiGateway(raw)
        result = rebuild_launch_model_via_api(
            gateway, "base.mcb", demo_piers(), dry_run=True
        )
        self.assertEqual(len(result.stage_names), len(result.planning.stages) + 3)
        self.assertEqual(gateway.current.stages, gateway.initial.stages)
        self.assertEqual(gateway.saved, [])
        self.assertIn(("get", "STAG"), gateway.calls)
        self.assertNotIn(("delete", "STAG"), gateway.calls)

    def test_rejects_mct_paths(self) -> None:
        raw = _to_api_raw(MctDocument.read(SIMPLE_MODEL))
        gateway = FakeMapiGateway(raw)
        with self.assertRaises(LaunchModelError) as ctx:
            rebuild_launch_model_via_api(gateway, "base.mct", demo_piers())
        self.assertEqual(ctx.exception.code, "MODEL_REBUILD_FAILED")
        self.assertEqual(gateway.opened, [])
        with self.assertRaises(LaunchModelError):
            rebuild_launch_model_via_api(
                gateway, "base.mcb", demo_piers(), output_model="candidate.mct"
            )

    def test_output_cannot_overwrite_base_model(self) -> None:
        raw = _to_api_raw(MctDocument.read(SIMPLE_MODEL))
        gateway = FakeMapiGateway(raw)
        with self.assertRaises(LaunchModelError) as ctx:
            rebuild_launch_model_via_api(
                gateway, "base.mcb", demo_piers(), output_model="base.mcb"
            )
        self.assertEqual(ctx.exception.code, "MODEL_REBUILD_FAILED")
        self.assertEqual(gateway.opened, [])

    def test_failed_apply_reopens_base_model(self) -> None:
        raw = _to_api_raw(MctDocument.read(SIMPLE_MODEL))
        gateway = FakeMapiGateway(raw, fail_on="STAG")
        with self.assertRaises(RuntimeError):
            rebuild_launch_model_via_api(
                gateway,
                "base.mcb",
                demo_piers(),
                output_model="candidate.mcb",
            )
        base = str(Path("base.mcb").resolve())
        self.assertEqual(gateway.opened, [base, base])
        self.assertEqual(gateway.saved, [])
        self.assertEqual(gateway.current.stages, gateway.initial.stages)

    def test_partial_stage_view_is_rejected_when_reading_base(self) -> None:
        raw = _to_api_raw(MctDocument.read(SIMPLE_MODEL))
        referenced = next(
            group["N_LIST"][0]
            for group in raw.groups.values()
            if group.get("N_LIST")
        )
        raw.nodes.pop(str(referenced))
        gateway = FakeMapiGateway(raw)
        with self.assertRaises(MapiModelError):
            read_api_model(gateway, "base.mcb")


class TestBeamLoads(unittest.TestCase):
    def test_uniload_is_split_exactly(self) -> None:
        raw = MapiRawModel(beam_loads={
            "10": {"ITEMS": [{
                "ID": 1, "LCNAME": "LC", "GROUP_NAME": "G",
                "CMD": "BEAM", "TYPE": "UNILOAD", "DIRECTION": "GZ",
                "D": [0.0, 1.0, 0.0, 0.0],
                "P": [-10.0, -10.0, 0.0, 0.0],
            }]},
            "2": {"ITEMS": [{
                "ID": 2, "LCNAME": "LC", "GROUP_NAME": "G",
                "CMD": "BEAM", "TYPE": "UNILOAD", "DIRECTION": "GZ",
                "D": [0.0, 1.0, 0.0, 0.0],
                "P": [-5.0, -5.0, 0.0, 0.0],
            }]},
        })
        result = split_beam_loads(
            raw,
            {10: [(10, 0.0, 0.3), (110, 0.3, 1.0)]},
        )
        self.assertIsNotNone(result)
        self.assertEqual(set(result), {"10", "110", "2"})
        self.assertEqual(len(result["10"]["ITEMS"]), 1)
        self.assertEqual(len(result["110"]["ITEMS"]), 1)
        self.assertEqual(result["2"]["ITEMS"][0]["ID"], 2)
        for key in ("10", "110"):
            item = result[key]["ITEMS"][0]
            self.assertEqual(item["D"], [0.0, 1.0, 0.0, 0.0])
            self.assertEqual(item["P"], [-10.0, -10.0, 0.0, 0.0])
        self.assertNotEqual(
            result["10"]["ITEMS"][0]["ID"],
            result["110"]["ITEMS"][0]["ID"],
        )

    def test_partial_uniload_is_rebased(self) -> None:
        raw = MapiRawModel(beam_loads={
            "10": {"ITEMS": [{
                "ID": 1, "LCNAME": "LC", "GROUP_NAME": "G",
                "CMD": "BEAM", "TYPE": "UNILOAD", "DIRECTION": "GZ",
                "D": [0.1, 0.5, 0.0, 0.0],
                "P": [-10.0, -20.0, 0.0, 0.0],
            }]},
        })
        result = split_beam_loads(
            raw,
            {10: [(10, 0.0, 0.3), (110, 0.3, 1.0)]},
        )
        first = result["10"]["ITEMS"][0]
        second = result["110"]["ITEMS"][0]
        self.assertAlmostEqual(first["D"][0], 1.0 / 3.0)
        self.assertAlmostEqual(first["D"][1], 1.0)
        self.assertAlmostEqual(first["P"][0], -10.0)
        self.assertAlmostEqual(first["P"][1], -15.0)
        self.assertAlmostEqual(second["D"][0], 0.0)
        self.assertAlmostEqual(second["D"][1], 2.0 / 7.0)
        self.assertAlmostEqual(second["P"][0], -15.0)
        self.assertAlmostEqual(second["P"][1], -20.0)

    def test_other_beam_load_is_rejected(self) -> None:
        raw = MapiRawModel(beam_loads={
            "10": {"ITEMS": [{
                "ID": 1, "LCNAME": "LC", "GROUP_NAME": "G",
                "CMD": "BEAM", "TYPE": "PRESSURE", "DIRECTION": "GZ",
                "D": [0.0, 1.0, 0.0, 0.0],
                "P": [-10.0, -10.0, 0.0, 0.0],
            }]},
        })
        with self.assertRaises(LaunchModelError) as ctx:
            split_beam_loads(
                raw,
                {10: [(10, 0.0, 0.3), (110, 0.3, 1.0)]},
            )
        self.assertEqual(ctx.exception.code, "MODEL_REBUILD_FAILED")


class TestHttpGateway(unittest.TestCase):
    def test_gateway_uses_api_db_routes(self) -> None:
        class FakeClient:
            def __init__(self):
                self.calls = []
                self.opened = []
                self.saved = []

            def open_model(self, path):
                self.opened.append(path)
                return {}

            def save_as(self, path):
                self.saved.append(path)
                return {}

            def get_db(self, code):
                return {code: {}}

            def call(self, method, command, body=None, **kwargs):
                self.calls.append((method, command, body))
                return {}

        client = FakeClient()
        gateway = HttpMapiGateway(client)
        gateway.put_db("NODE", {"1": {"X": 1.0, "Y": 2.0, "Z": 0.0}})
        gateway.delete_db("STAG")
        gateway.delete_db_items("BNGR", [4, 5])
        self.assertEqual(
            client.calls,
            [
                ("Put", "/db/NODE", {"Assign": {"1": {"X": 1.0, "Y": 2.0, "Z": 0.0}}}),
                ("Delete", "/db/STAG", None),
                ("Delete", "/db/BNGR/4", None),
                ("Delete", "/db/BNGR/5", None),
            ],
        )


if __name__ == "__main__":
    unittest.main()
