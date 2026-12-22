# -*- coding: utf-8 -*-
"""Build a candidate launch model directly through MIDAS MAPI.

This is the M3 rebuild path.  It deliberately does not write or import an
MCT file: the base model is opened through MAPI, edited through the DB
endpoints, and saved back through MAPI.

The model is a normal construction-stage model, but the final stage table is:

    拼主拱 -> 拼导梁 -> (M2 launch stages) -> 拆导梁

The two assembly stages and the dismantle stage inherit their structure,
load and structural-link boundary actions from the base model.  Support
constraints in boundary groups are removed: it is a superstructure-only
template for supports.  Boundary groups without constraints carry elastic
or rigid links and are kept.  All support boundary groups and constraints,
for both temporary and permanent piers, are rebuilt from B's pier
coordinates.  The launch stage count is whatever M2 returned; it is never
hard-coded.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from .contracts import Pier
from .launch_geometry import (
    BeamSegment,
    LaunchModelError,
    ModelLaunchProfile,
    SupportLocation,
)
from .launch_stage_plan import (
    LaunchPlanningResult,
    plan_launch_stages,
    support_y_at_stage,
)
from .mapi_model import (
    MapiGateway,
    MapiGeometryModel,
    MapiRawModel,
    read_api_model,
)
from .mct_doc import Node

ARCH_STAGE = "拼主拱"
GUIDE_STAGE = "拼导梁"
DISMANTLE_STAGE = "拆导梁"
DISMANTLE_STAGE_ALIASES = ("拆除导梁", DISMANTLE_STAGE)

# MAPI returns seven DOF characters (DX DY DZ RX RY RZ WARP); the older MCT
# export used six.  The builder writes the MAPI form and accepts both when
# inspecting legacy boundary groups.
FIXED_DOF = "1110000"
SLIDING_DOF = "0110000"
SUPPORT_DOFS = frozenset({
    FIXED_DOF, SLIDING_DOF,
    FIXED_DOF[:6], SLIDING_DOF[:6],
})
STAGE_ACTION_FIELDS = (
    "ACT_ELEM",
    "DACT_ELEM",
    "ACT_BNGR",
    "DACT_BNGR",
    "ACT_LOAD",
    "DACT_LOAD",
)


@dataclass
class StageSupportState:
    """Support state for one construction stage."""

    name: str
    source: str
    distance: float
    active_supports: tuple[int, ...]
    fixed_support: int
    guide_active: bool
    group_name: str = ""
    contact_nodes: dict[int, int] = field(default_factory=dict)


@dataclass
class MapiRebuildPlan:
    """A planned set of MAPI edits; no API calls are made while planning."""

    planning: LaunchPlanningResult
    stage_names: tuple[str, ...]
    support_states: tuple[StageSupportState, ...]
    support_group_by_stage: dict[str, str]
    base_assembly_stages: tuple[str, str]
    base_dismantle_stage: str

    node_assignments: dict[int, dict[str, Any]]
    element_assignments: dict[int, dict[str, Any]]
    group_assignments: dict[int, dict[str, Any]]

    boundary_group_deletes: tuple[int, ...]
    boundary_group_assignments: dict[int, dict[str, Any]]
    constraint_assignments: dict[str, dict[str, Any]]
    stage_assignments: dict[str, dict[str, Any]]

    beam_load_assignments: dict[str, dict[str, Any]] | None
    new_node_ids: tuple[int, ...]
    new_element_ids: tuple[int, ...]
    split_elements: tuple[int, ...]
    removed_support_groups: tuple[str, ...]
    warnings: tuple[str, ...] = ()


@dataclass
class MapiRebuildResult:
    """Result of an applied rebuild."""

    base_model: str
    output_model: str | None
    planning: LaunchPlanningResult
    stage_names: tuple[str, ...]
    support_states: tuple[StageSupportState, ...]
    support_group_by_stage: Mapping[str, str]
    new_node_ids: tuple[int, ...]
    new_element_ids: tuple[int, ...]
    split_elements: tuple[int, ...]
    removed_support_groups: tuple[str, ...]
    warnings: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Base stage / boundary group inspection
# ---------------------------------------------------------------------------


def _stage_name(stage: Mapping[str, Any]) -> str:
    return str(stage.get("NAME", "")).strip()


def _find_stage(stages: Sequence[Mapping[str, Any]],
                names: Sequence[str], what: str) -> dict[str, Any]:
    lookup = {_stage_name(stage): stage for stage in stages}
    for name in names:
        stage = lookup.get(name)
        if stage is not None:
            return deepcopy(dict(stage))
    raise LaunchModelError(
        f"基础模型缺少 {what} 阶段（找 {' / '.join(names)}）",
        code="MODEL_REBUILD_FAILED",
    )


def _structure_guide_active(stages: Sequence[Mapping[str, Any]],
                            guide_group: str) -> dict[str, bool]:
    """Simulate the base structure-group state and report guide presence."""
    active: set[str] = set()
    result: dict[str, bool] = {}
    for stage in stages:
        for item in stage.get("ACT_ELEM", []) or []:
            if isinstance(item, dict):
                name = str(item.get("GRUP_NAME", "")).strip()
            else:
                name = str(item).strip()
            if name:
                active.add(name)
        for item in stage.get("DACT_ELEM", []) or []:
            if isinstance(item, dict):
                name = str(item.get("GRUP_NAME", "")).strip()
            else:
                name = str(item).strip()
            if name:
                active.discard(name)
        result[_stage_name(stage)] = guide_group in active
    return result


def temporary_support_groups(raw: MapiRawModel,
                             profile: ModelLaunchProfile) -> set[str]:
    """Find boundary groups that represent temporary launch supports.

    New-style templates use the configured prefix.  Legacy TJB-style models
    have no prefix; there, temporary supports are the boundary groups whose
    constraints are support patterns only, excluding permanent bearings such
    as 落梁支座.
    """
    prefix = profile.temp_support_prefix
    all_group_names = {
        str(item.get("NAME", "")).strip()
        for item in raw.boundary_groups.values()
        if str(item.get("NAME", "")).strip()
    }
    prefixed = {name for name in all_group_names if prefix and name.startswith(prefix)}
    if prefixed:
        return prefixed
    if not profile.allow_legacy_support_groups:
        return set()

    dofs = raw.group_dofs()
    found: set[str] = set()
    for name, patterns in dofs.items():
        if not name or not patterns:
            continue
        if not patterns.issubset(SUPPORT_DOFS):
            continue
        if any(word and word in name for word in profile.permanent_support_keywords):
            continue
        found.add(name)
    return found


def _support_t(support: SupportLocation, distance: float,
               planning: LaunchPlanningResult, guide_active: bool) -> float:
    if guide_active:
        return support_y_at_stage(support, distance, planning.bridge)
    if support.tie_t is not None:
        return support.tie_t
    return support.t


def _assembly_support_state(
    name: str,
    planning: LaunchPlanningResult,
    profile: ModelLaunchProfile,
    *,
    guide_active: bool,
    distance: float = 0.0,
) -> StageSupportState:
    active: list[SupportLocation] = []
    for support in planning.supports:
        if not (support.d_on <= distance <= support.d_off):
            continue
        if not guide_active:
            relative = support.s1 - distance
            if support.guide_t is not None and relative > planning.bridge.head:
                # The guide is not installed in this assembly stage.
                continue
        active.append(support)
    if not active:
        raise LaunchModelError(
            f"阶段 {name!r} 没有活动支墩，无法生成临时支承",
            code="MODEL_REBUILD_FAILED",
        )

    midpoint = planning.bridge.head / 2.0

    def sort_key(support: SupportLocation) -> tuple[float, float, int]:
        return (
            abs((support.s1 - distance) - midpoint),
            _support_t(support, distance, planning, guide_active),
            support.index,
        )

    fixed = min(active, key=sort_key)
    return StageSupportState(
        name=name,
        source="base-assembly",
        distance=distance,
        active_supports=tuple(support.index for support in active),
        fixed_support=fixed.index,
        guide_active=guide_active,
    )


def _m2_support_states(planning: LaunchPlanningResult) -> list[StageSupportState]:
    states: list[StageSupportState] = []
    for stage in planning.stages:
        if stage.fixed_support is None:
            raise LaunchModelError(
                f"M2 阶段 {stage.name!r} 没有固定支座",
                code="MODEL_REBUILD_FAILED",
            )
        states.append(StageSupportState(
            name=stage.name,
            source="m2",
            distance=stage.d,
            active_supports=tuple(stage.active_supports),
            fixed_support=stage.fixed_support,
            guide_active=True,
        ))
    return states


def _assign_support_groups(
    states: Sequence[StageSupportState],
    raw: MapiRawModel,
    profile: ModelLaunchProfile,
    temporary_groups: set[str],
) -> tuple[dict[str, str], dict[int, dict[str, Any]], int]:
    remaining_names = {
        str(item.get("NAME", "")).strip()
        for key, item in raw.boundary_groups.items()
        if str(item.get("NAME", "")).strip() not in temporary_groups
    }
    max_id = max((int(key) for key in raw.boundary_groups), default=0)
    prefix = profile.temp_support_prefix
    counter = 1
    by_stage: dict[str, str] = {}
    new_groups: dict[int, dict[str, Any]] = {}
    for state in states:
        while True:
            name = f"{prefix}GEN_{counter:03d}"
            counter += 1
            if name not in remaining_names and name not in temporary_groups:
                break
        remaining_names.add(name)
        state.group_name = name
        by_stage[state.name] = name
        max_id += 1
        new_groups[max_id] = {"NAME": name, "AUTOTYPE": 0}
    return by_stage, new_groups, max_id


# ---------------------------------------------------------------------------
# Contact-node resolution and beam splitting (planning only)
# ---------------------------------------------------------------------------


@dataclass
class ContactResolution:
    contacts: dict[tuple[int, float, float], int]
    new_nodes: list[Node]
    splits: dict[int, list[tuple[float, int]]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _project_segment(
    segment: BeamSegment,
    point: tuple[float, float],
) -> tuple[float, float, tuple[float, float]]:
    """Return (parameter, distance, nearest point) for a 2D point."""
    dx = segment.p1[0] - segment.p0[0]
    dy = segment.p1[1] - segment.p0[1]
    denom = dx * dx + dy * dy
    if denom <= 1e-24:
        nearest = segment.p0
        return 0.0, math.hypot(point[0] - nearest[0], point[1] - nearest[1]), nearest
    parameter = (
        (point[0] - segment.p0[0]) * dx + (point[1] - segment.p0[1]) * dy
    ) / denom
    clamped = max(0.0, min(1.0, parameter))
    nearest = (
        segment.p0[0] + clamped * dx,
        segment.p0[1] + clamped * dy,
    )
    return parameter, math.hypot(point[0] - nearest[0], point[1] - nearest[1]), nearest


def _resolve_contacts(
    geometry: MapiGeometryModel,
    planning: LaunchPlanningResult,
    profile: ModelLaunchProfile,
    states: Sequence[StageSupportState],
) -> ContactResolution:
    """Resolve all stage contacts to existing or newly inserted nodes."""
    node_tol = 2e-3
    geometry_tol = max(profile.support_tolerance_m, 0.02)
    next_node_id = geometry.max_node_id() + 1
    new_nodes: list[Node] = []
    splits: dict[int, list[tuple[float, int]]] = {}
    interior_nodes: dict[int, list[tuple[float, int]]] = {}
    contacts: dict[tuple[int, float, float], int] = {}
    warnings: list[str] = []

    def resolve(target_support: SupportLocation, distance: float, y: float) -> int:
        nonlocal next_node_id
        line = planning.support_index.classify(y, profile.support_tolerance_m)
        if line is None:
            raise LaunchModelError(
                f"阶段接触点 y={y:.3f} 不在导梁/系梁支承线上",
                code="MODEL_REBUILD_FAILED",
            )
        local_s = target_support.x_b - distance
        target = planning.frame.point(local_s, y)
        candidates: list[tuple[float, float, BeamSegment, tuple[float, float]]] = []
        for segment in line.segments:
            parameter, distance_to_segment, nearest = _project_segment(segment, target)
            if -1e-4 <= parameter <= 1.0 + 1e-4 and distance_to_segment <= geometry_tol:
                candidates.append((distance_to_segment, parameter, segment, nearest))
        if not candidates:
            raise LaunchModelError(
                f"支墩 P{target_support.index + 1:02d} 在顶推 {distance:.3f} m 的"
                f"接触点 ({target[0]:.3f}, {target[1]:.3f}) 不在支承梁单元上",
                code="MODEL_REBUILD_FAILED",
            )
        candidates.sort(key=lambda item: (item[0], item[1]))

        endpoint_hits: list[tuple[float, int]] = []
        for distance_to_segment, parameter, segment, nearest in candidates:
            element = geometry.elements.get(segment.element_id)
            if element is None:
                continue
            for node_id in (element.ni, element.nj):
                node = geometry.nodes.get(node_id)
                if node is None:
                    continue
                delta = math.hypot(target[0] - node.x, target[1] - node.y)
                if delta <= node_tol:
                    endpoint_hits.append((delta, node_id))
        if endpoint_hits:
            endpoint_hits.sort()
            best_distance = endpoint_hits[0][0]
            node_ids = {
                node_id for node_distance, node_id in endpoint_hits
                if node_distance <= best_distance + 1e-6
            }
            if len(node_ids) > 1:
                raise LaunchModelError(
                    f"支墩 P{target_support.index + 1:02d} 的接触点对应多个相邻节点 "
                    f"{sorted(node_ids)}，无法唯一确定",
                    code="MODEL_REBUILD_FAILED",
                )
            return endpoint_hits[0][1]

        best_distance, parameter, segment, _ = candidates[0]
        equal = [item for item in candidates if abs(item[0] - best_distance) <= 1e-6]
        if len({item[2].element_id for item in equal}) > 1:
            raise LaunchModelError(
                f"支墩 P{target_support.index + 1:02d} 的接触点同时位于多个支承梁单元上，"
                "无法唯一确定",
                code="MODEL_REBUILD_FAILED",
            )
        parameter = min(1.0, max(0.0, parameter))
        element = geometry.elements[segment.element_id]
        node_a = geometry.node(element.ni)
        node_b = geometry.node(element.nj)
        element_length = math.dist(
            (node_a.x, node_a.y, node_a.z),
            (node_b.x, node_b.y, node_b.z),
        )
        # Two different stage/support contacts can land on almost the same
        # point (sub-millimetre apart because B round-trips station values).
        # On the same member, reuse the first node instead of creating a
        # near-zero-length beam that MIDAS rejects.
        for existing_parameter, existing_node_id in interior_nodes.get(element.id, []):
            if (
                element_length > 0.0
                and abs(parameter - existing_parameter) * element_length <= node_tol
            ):
                return existing_node_id

        node = Node(
            next_node_id,
            node_a.x + parameter * (node_b.x - node_a.x),
            node_a.y + parameter * (node_b.y - node_a.y),
            node_a.z + parameter * (node_b.z - node_a.z),
        )
        next_node_id += 1
        new_nodes.append(node)
        interior_nodes.setdefault(element.id, []).append((parameter, node.id))
        splits.setdefault(element.id, []).append((parameter, node.id))
        return node.id

    for state in states:
        for support_id in state.active_supports:
            support = planning.supports[support_id]
            y = _support_t(support, state.distance, planning, state.guide_active)
            key = (support.index, round(state.distance, 6), round(y, 6))
            if key not in contacts:
                contacts[key] = resolve(support, state.distance, y)
            state.contact_nodes[support_id] = contacts[key]
    return ContactResolution(contacts, new_nodes, splits, warnings)


def _allocate_element_updates(
    raw: MapiRawModel,
    geometry: MapiGeometryModel,
    resolution: ContactResolution,
) -> tuple[
    dict[int, dict[str, Any]],
    dict[int, dict[str, Any]],
    dict[int, dict[str, Any]],
    dict[int, list[tuple[int, float, float]]],
    list[int],
    list[int],
]:
    """Build node/element updates and group updates from split contacts."""
    node_updates: dict[int, dict[str, Any]] = {
        node.id: {"X": node.x, "Y": node.y, "Z": node.z}
        for node in resolution.new_nodes
    }
    element_updates: dict[int, dict[str, Any]] = {}
    group_updates: dict[int, dict[str, Any]] = {}
    split_ranges: dict[int, list[tuple[int, float, float]]] = {}
    new_element_ids: list[int] = []
    next_element_id = max(
        [int(key) for key in raw.elements] + [0]
    ) + 1

    element_groups: dict[int, list[str]] = {}
    for group_id, group in raw.groups.items():
        for eid in group.get("E_LIST", []) or []:
            try:
                element_groups.setdefault(int(eid), []).append(str(group_id))
            except (TypeError, ValueError):
                continue

    for original_id, points in resolution.splits.items():
        original = geometry.elements.get(original_id)
        if original is None or not original.is_beam:
            raise LaunchModelError(
                f"待拆分单元 {original_id} 不是梁单元",
                code="MODEL_REBUILD_FAILED",
            )
        raw_element = raw.elements.get(str(original_id))
        if raw_element is None:
            raise LaunchModelError(
                f"MAPI 元素 {original_id} 不存在", code="MODEL_REBUILD_FAILED"
            )
        ordered = sorted(points, key=lambda item: item[0])
        if not ordered:
            continue
        original_raw = deepcopy(raw_element)
        original_raw["NODE"] = [original.ni, ordered[0][1]]
        element_updates[original_id] = original_raw

        segment_ids = [original_id]
        previous_node = ordered[0][1]
        for _parameter, node_id in ordered[1:]:
            new_id = next_element_id
            next_element_id += 1
            new_raw = deepcopy(raw_element)
            new_raw["NODE"] = [previous_node, node_id]
            element_updates[new_id] = new_raw
            segment_ids.append(new_id)
            new_element_ids.append(new_id)
            previous_node = node_id
        new_id = next_element_id
        next_element_id += 1
        new_raw = deepcopy(raw_element)
        new_raw["NODE"] = [previous_node, original.nj]
        element_updates[new_id] = new_raw
        segment_ids.append(new_id)
        new_element_ids.append(new_id)

        ranges: list[tuple[int, float, float]] = [(original_id, 0.0, ordered[0][0])]
        for index, segment_id in enumerate(segment_ids[1:]):
            start = ordered[index][0]
            end = ordered[index + 1][0] if index + 1 < len(ordered) else 1.0
            ranges.append((segment_id, start, end))
        split_ranges[original_id] = ranges

        touched_group_ids = list(dict.fromkeys(element_groups.get(original_id, [])))
        for group_id in touched_group_ids:
            group = raw.groups.get(group_id)
            if group is None:
                continue
            updated = group_updates.setdefault(group_id, deepcopy(group))
            elem_list = [int(x) for x in updated.get("E_LIST", []) or []]
            node_list = [int(x) for x in updated.get("N_LIST", []) or []]
            for segment_id in segment_ids[1:]:
                if segment_id not in elem_list:
                    elem_list.append(segment_id)
            for _parameter, node_id in ordered:
                if node_id not in node_list:
                    node_list.append(node_id)
            updated["E_LIST"] = elem_list
            updated["N_LIST"] = node_list

    return (
        node_updates,
        element_updates,
        group_updates,
        split_ranges,
        new_element_ids,
        [node.id for node in resolution.new_nodes],
    )


# ---------------------------------------------------------------------------
# Beam loads on split support members
# ---------------------------------------------------------------------------


def _load_items_by_element(raw: MapiRawModel) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for element_key, entry in raw.beam_loads.items():
        items = entry.get("ITEMS", []) if isinstance(entry, dict) else []
        if isinstance(items, list) and items:
            result[str(element_key)] = [deepcopy(item) for item in items if isinstance(item, dict)]
    return result


def split_beam_loads(
    raw: MapiRawModel,
    split_ranges: Mapping[int, Sequence[tuple[int, float, float]]],
) -> dict[str, dict[str, Any]] | None:
    """Return a complete ``BMLD`` Assign table with split UNILOAD rows.

    Rows on unsplit elements are kept verbatim.  Rows on a split element are
    intersected with each new segment and re-based to that segment's 0..1
    axis.  Other beam-load types are rejected because silently dropping or
    guessing their redistribution would corrupt the launch analysis.
    """
    if not split_ranges:
        return None
    source = _load_items_by_element(raw)
    affected = {
        int(element_id)
        for element_id, ranges in split_ranges.items()
        if str(element_id) in source
    }
    if not affected:
        return None

    max_item_id = 0
    for items in source.values():
        for item in items:
            try:
                max_item_id = max(max_item_id, int(item.get("ID", 0) or 0))
            except (TypeError, ValueError):
                continue

    def next_id() -> int:
        nonlocal max_item_id
        max_item_id += 1
        return max_item_id

    output: dict[str, list[dict[str, Any]]] = {}
    for element_key, items in source.items():
        element_id = int(element_key)
        if element_id not in affected:
            output[element_key] = items
            continue
        ranges = list(split_ranges[element_id])
        for item in items:
            load_type = str(item.get("TYPE", "")).upper()
            if load_type != "UNILOAD":
                raise LaunchModelError(
                    f"梁单元 {element_id} 上有非 UNILOAD 荷载（{load_type}），"
                    "无法安全拆分",
                    code="MODEL_REBUILD_FAILED",
                )
            d = [float(value) for value in (item.get("D") or [])]
            p = [float(value) for value in (item.get("P") or [])]
            d = (d + [0.0] * 4)[:4]
            p = (p + [0.0] * 4)[:4]
            if any(abs(value) > 1e-9 for value in (d[2], d[3], p[2], p[3])):
                raise LaunchModelError(
                    f"梁单元 {element_id} 的 UNILOAD 含第二组加载位置，"
                    "当前版本无法安全拆分",
                    code="MODEL_REBUILD_FAILED",
                )
            d1, d2, p1, p2 = d[0], d[1], p[0], p[1]
            if not (0.0 <= d1 < d2 <= 1.0):
                raise LaunchModelError(
                    f"梁单元 {element_id} 的 UNILOAD 加载区间非法（D={d[:2]}）",
                    code="MODEL_REBUILD_FAILED",
                )
            for segment_id, start, end in ranges:
                if end <= start + 1e-12:
                    continue
                lo = max(start, d1)
                hi = min(end, d2)
                if hi <= lo + 1e-12:
                    continue
                span = end - start
                local_d1 = (lo - start) / span
                local_d2 = (hi - start) / span
                p_lo = p1 + (p2 - p1) * ((lo - d1) / (d2 - d1))
                p_hi = p1 + (p2 - p1) * ((hi - d1) / (d2 - d1))
                new_item = deepcopy(item)
                new_item["ID"] = next_id()
                new_item["D"] = [local_d1, local_d2, 0.0, 0.0]
                new_item["P"] = [p_lo, p_hi, 0.0, 0.0]
                output.setdefault(str(segment_id), []).append(new_item)
    return {
        element_key: {"ITEMS": items}
        for element_key, items in output.items()
        if items
    }


def _constraints_by_node(raw: MapiRawModel) -> dict[str, dict[str, Any]]:
    """Return a mutable CONS table for the rebuilt support groups."""
    table: dict[str, dict[str, Any]] = {}
    for node_key, entry in raw.constraints.items():
        items = entry.get("ITEMS", []) if isinstance(entry, dict) else []
        if isinstance(items, list):
            table[str(node_key)] = {"ITEMS": [deepcopy(item) for item in items if isinstance(item, dict)]}
    return table


# ---------------------------------------------------------------------------
# Stage actions and construction-stage generation
# ---------------------------------------------------------------------------


def _boundary_name(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("BNGR_NAME", "")).strip()
    return str(item).strip()


def _support_boundary_group_names(raw: MapiRawModel) -> set[str]:
    """Boundary groups that contain constraints (external support groups).

    The base model also has boundary groups without any constraint items;
    those groups carry elastic/rigid links that connect parts of the
    superstructure.  They are not supports and must be preserved.
    """
    names: set[str] = set()
    for entry in raw.constraints.values():
        if not isinstance(entry, Mapping):
            continue
        for item in entry.get("ITEMS", []):
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("GROUP_NAME", "")).strip()
            if name:
                names.add(name)
    return names


def _strip_boundary_actions(
    stage: Mapping[str, Any],
    support_groups: set[str],
) -> dict[str, Any]:
    """Copy a base stage without actions for external support groups.

    Actions of structural link groups are preserved; the base model is a
    superstructure template and those links are part of its stiffness.
    """
    result = deepcopy(dict(stage))
    for key in ("ACT_BNGR", "DACT_BNGR"):
        value = result.get(key)
        if not isinstance(value, list):
            continue
        kept = [
            item for item in value
            if _boundary_name(item) not in support_groups
        ]
        if kept:
            result[key] = kept
        else:
            result.pop(key, None)
    return result


def _add_boundary_action(stage: dict[str, Any], key: str,
                         group_name: str) -> None:
    value = stage.get(key)
    if not isinstance(value, list):
        value = []
    if key == "ACT_BNGR":
        if not any(_boundary_name(item) == group_name for item in value):
            value.append({"BNGR_NAME": group_name, "POS": "ORIGINAL"})
    else:
        if not any(_boundary_name(item) == group_name for item in value):
            value.append(group_name)
    stage[key] = value


def _stage_shell(template: Mapping[str, Any], name: str, no: int) -> dict[str, Any]:
    result = {
        key: deepcopy(value)
        for key, value in template.items()
        if key not in STAGE_ACTION_FIELDS and key not in ("NAME", "NO", "ID")
    }
    result["NAME"] = name
    result["NO"] = no
    return result


def _build_stage_assignments(
    raw: MapiRawModel,
    planning: LaunchPlanningResult,
    profile: ModelLaunchProfile,
    *,
    arch_stage: Mapping[str, Any],
    guide_stage: Mapping[str, Any],
    dismantle_stage: Mapping[str, Any],
    arch_name: str,
    guide_name: str,
    dismantle_name: str,
    states: Sequence[StageSupportState],
    support_groups: set[str],
) -> dict[str, dict[str, Any]]:
    stages = raw.stage_records()
    # A launch stage is only a source of non-action metadata (durations, save
    # flags).  Its old support actions are intentionally not copied.
    launch_template = next(
        (stage for stage in stages if "顶推" in _stage_name(stage)),
        guide_stage,
    )
    m2_by_name = {state.name: state for state in states if state.source == "m2"}
    support_by_name = {state.name: state for state in states}
    last_group = states[-1].group_name if states else ""

    specs: list[tuple[str, Mapping[str, Any] | None, str, str]] = [
        ("base", arch_stage, arch_name, support_by_name[arch_name].group_name),
        ("base", guide_stage, guide_name, support_by_name[guide_name].group_name),
    ]
    for stage in planning.stages:
        state = m2_by_name[stage.name]
        specs.append(("m2", None, stage.name, state.group_name))
    specs.append(("base", dismantle_stage, dismantle_name, last_group))

    stage_assignments: dict[str, dict[str, Any]] = {}
    previous_group = ""
    for no, (kind, source, name, target_group) in enumerate(specs, start=1):
        if kind == "base" and source is not None:
            stage = _strip_boundary_actions(source, support_groups)
            stage.pop("ID", None)
            stage["NAME"] = name
            stage["NO"] = no
        else:
            stage = _stage_shell(launch_template, name, no)

        if target_group and target_group != previous_group:
            _add_boundary_action(stage, "ACT_BNGR", target_group)
        if previous_group and previous_group != target_group:
            _add_boundary_action(stage, "DACT_BNGR", previous_group)
        stage_assignments[str(no)] = stage
        previous_group = target_group

    return stage_assignments


def _build_constraint_assignments(
    *,
    states: Sequence[StageSupportState],
) -> dict[str, dict[str, Any]]:
    # The base model's constraints are intentionally discarded.  Supports
    # (temporary and permanent) are rebuilt solely from B's pier coordinates.
    table: dict[str, dict[str, Any]] = {}
    max_item_id = 0
    for state in states:
        for support_id in state.active_supports:
            node_id = state.contact_nodes.get(support_id)
            if node_id is None:
                raise LaunchModelError(
                    f"阶段 {state.name!r} 缺少支墩 P{support_id + 1:02d} 的接触节点",
                    code="MODEL_REBUILD_FAILED",
                )
            dof = FIXED_DOF if support_id == state.fixed_support else SLIDING_DOF
            max_item_id += 1
            node_key = str(node_id)
            entry = table.setdefault(node_key, {"ITEMS": []})
            entry.setdefault("ITEMS", []).append({
                "ID": max_item_id,
                "GROUP_NAME": state.group_name,
                "CONSTRAINT": dof,
            })
    return table


def _reference_stage_names(raw: MapiRawModel) -> tuple[str, str, str]:
    stages = raw.stage_records()
    arch = _find_stage(stages, (ARCH_STAGE,), "拼主拱")
    guide = _find_stage(stages, (GUIDE_STAGE,), "拼导梁")
    dismantle = _find_stage(stages, DISMANTLE_STAGE_ALIASES, "拆除导梁")
    return _stage_name(arch), _stage_name(guide), _stage_name(dismantle)


def plan_launch_mapi_rebuild(
    raw: MapiRawModel,
    geometry: MapiGeometryModel,
    piers: Sequence[Pier],
    *,
    profile: ModelLaunchProfile | None = None,
    launch_direction: Sequence[float] = (1.0, 0.0),
) -> MapiRebuildPlan:
    """Plan all MAPI edits without touching the live model."""
    profile = profile or ModelLaunchProfile()
    base_stages = raw.stage_records()
    arch_name, guide_name, _base_dismantle_name = _reference_stage_names(raw)
    dismantle_name = DISMANTLE_STAGE
    arch_stage = _find_stage(base_stages, (arch_name,), "拼主拱")
    guide_stage = _find_stage(base_stages, (guide_name,), "拼导梁")
    dismantle_stage = _find_stage(base_stages, DISMANTLE_STAGE_ALIASES, "拆除导梁")

    # The base model is a superstructure-only template.  Boundary groups that
    # hold constraints are external supports and are removed; boundary groups
    # without constraints carry structural elastic/rigid links and are kept.
    # Keep all old names to avoid reusing boundary-group names while rebuilding.
    base_boundary_groups = {
        str(item.get("NAME", "")).strip()
        for item in raw.boundary_groups.values()
        if str(item.get("NAME", "")).strip()
    }
    base_support_groups = _support_boundary_group_names(raw)
    guide_state = _structure_guide_active(base_stages, profile.guide_group)
    planning = plan_launch_stages(
        geometry,
        piers,
        profile,
        launch_direction=launch_direction,
    )

    arch_state = _assembly_support_state(
        arch_name,
        planning,
        profile,
        guide_active=guide_state.get(arch_name, False),
        distance=0.0,
    )
    guide_assembly_state = _assembly_support_state(
        guide_name,
        planning,
        profile,
        guide_active=guide_state.get(guide_name, False),
        distance=0.0,
    )
    states: list[StageSupportState] = [
        arch_state,
        guide_assembly_state,
        *_m2_support_states(planning),
    ]

    _group_by_stage, new_boundary_groups, _max_group_id = _assign_support_groups(
        states, raw, profile, base_boundary_groups
    )
    contacts = _resolve_contacts(geometry, planning, profile, states)
    (
        node_updates,
        element_updates,
        group_updates,
        split_ranges,
        new_element_ids,
        new_node_ids,
    ) = _allocate_element_updates(raw, geometry, contacts)
    beam_load_assignments = split_beam_loads(raw, split_ranges)

    stage_names = (
        arch_name,
        guide_name,
        *(stage.name for stage in planning.stages),
        dismantle_name,
    )
    stage_assignments = _build_stage_assignments(
        raw,
        planning,
        profile,
        arch_stage=arch_stage,
        guide_stage=guide_stage,
        dismantle_stage=dismantle_stage,
        arch_name=arch_name,
        guide_name=guide_name,
        dismantle_name=dismantle_name,
        states=states,
        support_groups=base_support_groups,
    )
    constraint_assignments = _build_constraint_assignments(
        states=states
    )

    base_boundary_ids = tuple(
        sorted(
            int(group_id)
            for group_id, item in raw.boundary_groups.items()
            if str(item.get("NAME", "")).strip() in base_support_groups
        )
    )
    support_group_by_stage = {state.name: state.group_name for state in states}
    # The dismantle stage keeps the final launch support group.
    if states:
        support_group_by_stage[dismantle_name] = states[-1].group_name

    return MapiRebuildPlan(
        planning=planning,
        stage_names=stage_names,
        support_states=tuple(states),
        support_group_by_stage=support_group_by_stage,
        base_assembly_stages=(arch_name, guide_name),
        base_dismantle_stage=_base_dismantle_name,
        node_assignments={str(key): value for key, value in node_updates.items()},
        element_assignments={str(key): value for key, value in element_updates.items()},
        group_assignments={str(key): value for key, value in group_updates.items()},
        boundary_group_deletes=base_boundary_ids,
        boundary_group_assignments={
            str(key): value for key, value in new_boundary_groups.items()
        },
        constraint_assignments=constraint_assignments,
        stage_assignments=stage_assignments,
        beam_load_assignments=beam_load_assignments,
        new_node_ids=tuple(new_node_ids),
        new_element_ids=tuple(new_element_ids),
        split_elements=tuple(sorted(split_ranges)),
        removed_support_groups=tuple(sorted(base_support_groups)),
    )


def apply_mapi_rebuild(gateway: MapiGateway, plan: MapiRebuildPlan) -> None:
    """Send a planned rebuild to the currently opened MIDAS model."""
    if plan.node_assignments:
        gateway.put_db("NODE", plan.node_assignments)
    if plan.element_assignments:
        gateway.put_db("ELEM", plan.element_assignments)
    if plan.group_assignments:
        gateway.put_db("GRUP", plan.group_assignments)

    if plan.beam_load_assignments is not None:
        # Replacing only entries for split elements is not sufficient if the
        # server keeps old item IDs.  A full replace keeps each load row and
        # its ID unambiguous.
        gateway.delete_db("BMLD")
        gateway.put_db("BMLD", plan.beam_load_assignments)

    # Remove old stages and constraints before their boundary groups so the
    # server never sees a deleted group still referenced by an active record.
    gateway.delete_db("STAG")
    gateway.delete_db("CONS")
    if plan.boundary_group_deletes:
        gateway.delete_db_items("BNGR", plan.boundary_group_deletes)
    if plan.boundary_group_assignments:
        gateway.put_db("BNGR", plan.boundary_group_assignments)
    gateway.put_db("CONS", plan.constraint_assignments)

    gateway.put_db("STAG", plan.stage_assignments)


def verify_mapi_rebuild(gateway: MapiGateway, plan: MapiRebuildPlan) -> None:
    """Read back the critical DB collections and check the rebuilt skeleton."""
    stage_payload = gateway.get_db("STAG")
    stage_table = stage_payload.get("STAG", {}) if isinstance(stage_payload, dict) else {}
    stages = sorted(
        (item for item in stage_table.values() if isinstance(item, dict)),
        key=lambda item: int(item.get("NO", 0) or 0),
    )
    names = tuple(str(item.get("NAME", "")).strip() for item in stages)
    if names != tuple(plan.stage_names):
        raise LaunchModelError(
            "MAPI 写回后的施工阶段与重建计划不一致",
            code="MODEL_REBUILD_FAILED",
        )

    group_payload = gateway.get_db("BNGR")
    group_table = group_payload.get("BNGR", {}) if isinstance(group_payload, dict) else {}
    group_names = {
        str(item.get("NAME", "")).strip()
        for item in group_table.values()
        if isinstance(item, dict)
    }
    expected_groups = {
        state.group_name for state in plan.support_states if state.group_name
    }
    if not expected_groups.issubset(group_names):
        raise LaunchModelError(
            "MAPI 写回后缺少新建的临时支墩边界组",
            code="MODEL_REBUILD_FAILED",
        )
    leftovers = set(plan.removed_support_groups) & group_names
    if leftovers:
        raise LaunchModelError(
            "MAPI 写回后仍残留基础模型边界组：" + "、".join(sorted(leftovers)),
            code="MODEL_REBUILD_FAILED",
        )

    constraint_payload = gateway.get_db("CONS")
    constraint_table = (
        constraint_payload.get("CONS", {})
        if isinstance(constraint_payload, dict) else {}
    )
    constraint_groups: set[str] = set()
    for entry in constraint_table.values():
        if not isinstance(entry, dict):
            continue
        for item in entry.get("ITEMS", []) or []:
            if isinstance(item, dict):
                name = str(item.get("GROUP_NAME", "")).strip()
                if name:
                    constraint_groups.add(name)
    if old_in_constraints := (set(plan.removed_support_groups) & constraint_groups):
        raise LaunchModelError(
            "MAPI 写回后仍残留基础模型约束：" + "、".join(sorted(old_in_constraints)),
            code="MODEL_REBUILD_FAILED",
        )


def _verify_saved_model(
    gateway: MapiGateway,
    plan: MapiRebuildPlan,
    output_path: str,
) -> None:
    """Reopen the saved .mcb and check its stage/boundary skeleton."""
    gateway.open_model(output_path)
    # MAPI's node/element DB reads can reflect the currently displayed
    # construction stage (deactivated members disappear), so they are not a
    # valid file-completeness test.  The stage and boundary skeleton is.
    verify_mapi_rebuild(gateway, plan)


def _result_from_plan(base_model: str, output_model: str | None,
                      plan: MapiRebuildPlan) -> MapiRebuildResult:
    return MapiRebuildResult(
        base_model=base_model,
        output_model=output_model,
        planning=plan.planning,
        stage_names=plan.stage_names,
        support_states=plan.support_states,
        support_group_by_stage=plan.support_group_by_stage,
        new_node_ids=plan.new_node_ids,
        new_element_ids=plan.new_element_ids,
        split_elements=plan.split_elements,
        removed_support_groups=plan.removed_support_groups,
        warnings=plan.warnings,
    )


def rebuild_launch_model_via_api(
    gateway: MapiGateway,
    base_model: str | Path,
    piers: Sequence[Pier],
    *,
    profile: ModelLaunchProfile | None = None,
    launch_direction: Sequence[float] = (1.0, 0.0),
    output_model: str | Path | None = None,
    dry_run: bool = False,
    verify: bool = True,
    verify_saved: bool = True,
) -> MapiRebuildResult:
    """Open a base .mcb model, rebuild it through MAPI, and optionally save it.

    A failure while applying edits reopens the untouched base model, so a
    half-written candidate is not left active for the next case.
    """
    base_path = str(Path(base_model).expanduser().resolve())
    if Path(base_path).suffix.lower() == ".mct":
        raise LaunchModelError(
            "M3 使用 MIDAS API 重建模型，基础模型必须是 .mcb，不接受 .mct",
            code="MODEL_REBUILD_FAILED",
        )
    output_path = (
        str(Path(output_model).expanduser().resolve())
        if output_model is not None else None
    )
    if output_path and Path(output_path).suffix.lower() == ".mct":
        raise LaunchModelError(
            "M3 不生成 MCT；输出模型必须通过 API 保存为 .mcb",
            code="MODEL_REBUILD_FAILED",
        )
    if output_path and Path(output_path) == Path(base_path):
        raise LaunchModelError(
            "输出路径不能覆盖基础模型；请另存到 runs/ 等输出目录",
            code="MODEL_REBUILD_FAILED",
        )
    profile = profile or ModelLaunchProfile.load(base_path)

    raw, geometry = read_api_model(gateway, base_path)
    plan = plan_launch_mapi_rebuild(
        raw,
        geometry,
        piers,
        profile=profile,
        launch_direction=launch_direction,
    )
    if dry_run:
        return _result_from_plan(base_path, output_path, plan)

    try:
        apply_mapi_rebuild(gateway, plan)
        if verify:
            verify_mapi_rebuild(gateway, plan)
        if output_path:
            gateway.save_as(output_path)
            if verify_saved:
                _verify_saved_model(gateway, plan, output_path)
    except Exception:
        try:
            gateway.open_model(base_path)
        except Exception:
            pass
        raise
    return _result_from_plan(base_path, output_path, plan)


__all__ = [
    "MapiRebuildPlan",
    "MapiRebuildResult",
    "StageSupportState",
    "apply_mapi_rebuild",
    "plan_launch_mapi_rebuild",
    "rebuild_launch_model_via_api",
    "temporary_support_groups",
    "verify_mapi_rebuild",
]
