# -*- coding: utf-8 -*-
"""Geometry-driven launch stage planning (M2).

This module does not learn push rules from the model's old construction
stages.  It derives the launch window from bridge geometry and B-side pier
coordinates, then creates generic support events and event-before/after
stages.  All longitudinal support lines are treated as one continuous line;
support beam types are not distinguished, and no initial stage is emitted.

B coordinates are relative to the initial tail midspan: x is positive along
the launch direction and y is transverse.  The initial bridge tail is fixed
at x=0; support x values are used as supplied, without first-group
normalization.

No MCT is written and no MIDAS API is called here.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Sequence

from .contracts import Pier
from .launch_geometry import (
    LaunchFrame,
    LaunchModelError,
    ModelLaunchProfile,
    SupportBeamIndex,
    SupportLocation,
    SupportYResolver,
    build_support_index,
    launch_frame,
    locate_supports,
)
from .mct_doc import MctDocument


FIXED_DOF = "111000"
SLIDING_DOF = "011000"
EVENT_GROUP_TOL_M = 1e-4
EVENT_EPS_M = 1e-4


@dataclass(frozen=True)
class BridgeExtents:
    tail: float
    head: float
    guide_front: float
    head_source: str
    body_tail: float
    body_head: float

    @property
    def body_length(self) -> float:
        return self.body_head - self.body_tail

    @property
    def body_center(self) -> float:
        return (self.body_tail + self.body_head) / 2.0


@dataclass(frozen=True)
class StationGroup:
    index: int
    raw_min: float
    raw_max: float
    normalized_min: float
    normalized_max: float
    pier_indices: tuple[int, ...]


@dataclass(frozen=True)
class SupportEvent:
    distance: float
    kind: str
    support_index: int


@dataclass(frozen=True)
class EventGroup:
    distance: float
    kind: str
    events: tuple[SupportEvent, ...]


@dataclass(frozen=True)
class PlannedStage:
    index: int
    name: str
    kind: str
    d: float
    active_supports: tuple[int, ...]
    fixed_support: int | None
    event_group_index: int | None = None


@dataclass(frozen=True)
class LaunchPlanningResult:
    frame: LaunchFrame
    support_index: SupportBeamIndex
    support_front: float
    support_rear: float
    raw_piers: tuple[Pier, ...]
    station_groups: tuple[StationGroup, ...]
    station_shift: float
    bridge: BridgeExtents
    supports: tuple[SupportLocation, ...]
    events: tuple[EventGroup, ...]
    stages: tuple[PlannedStage, ...]
    launch_end: float
    event_count: int
    model_stage_count: int
    warnings: tuple[str, ...] = ()


def _group_stations(piers: Sequence[Pier], tolerance: float) -> list[StationGroup]:
    order = sorted(range(len(piers)), key=lambda index: (piers[index].x, piers[index].y, index))
    groups: list[dict[str, object]] = []
    for pier_index in order:
        x = float(piers[pier_index].x)
        if groups and x - float(groups[-1]["raw_max"]) <= tolerance:
            group = groups[-1]
            group["raw_max"] = x
            group["pier_indices"].append(pier_index)
        else:
            groups.append({
                "raw_min": x,
                "raw_max": x,
                "pier_indices": [pier_index],
            })
    return [
        StationGroup(
            index=index,
            raw_min=float(group["raw_min"]),
            raw_max=float(group["raw_max"]),
            normalized_min=0.0,
            normalized_max=0.0,
            pier_indices=tuple(int(i) for i in group["pier_indices"]),
        )
        for index, group in enumerate(groups)
    ]


def _group_node_stations(model: MctDocument, group_name: str,
                         frame: LaunchFrame) -> list[float]:
    group = model.groups.get(group_name)
    if group is None:
        return []
    node_ids: set[int] = set(group.nodes)
    for element_id in group.elems:
        element = model.elements.get(element_id)
        if element is not None:
            node_ids.update(element.nodes or (element.ni, element.nj))
    stations: list[float] = []
    for node_id in node_ids:
        node = model.nodes.get(node_id)
        if node is not None:
            stations.append(frame.project((node.x, node.y))[0])
    return stations


def _main_bridge_body_extents(
    model: MctDocument, profile: ModelLaunchProfile, frame: LaunchFrame,
) -> tuple[float, float]:
    """Return the main-bridge extents excluding the guide beam."""

    stations: list[float] = []
    for group_name in dict.fromkeys((profile.tie_group, "主拱")):
        stations.extend(_group_node_stations(model, group_name, frame))
    if not stations:
        raise LaunchModelError(
            "无法从主桥结构组确定主桥实体范围（不含导梁）",
            code="MODEL_REBUILD_FAILED",
        )
    tail = min(stations)
    head = max(stations)
    if head - tail <= 0.0:
        raise LaunchModelError(
            "主桥实体范围不合法（长度不大于 0）",
            code="MODEL_REBUILD_FAILED",
        )
    return tail, head


def _permanent_pier_center(piers: Sequence[Pier]) -> float | None:
    xs = [float(pier.x) for pier in piers if pier.pier_type == "permanent"]
    if not xs:
        return None
    return (min(xs) + max(xs)) / 2.0


def permanent_pier_warning(
    model: MctDocument,
    piers: Sequence[Pier],
    profile: ModelLaunchProfile | None = None,
    launch_direction: Sequence[float] = (1.0, 0.0),
) -> str | None:
    """Return a warning when permanent piers cannot fit inside the main bridge.

    This is a run-level sanity check used by the B-side UI before A starts
    solving.  It intentionally returns a warning instead of raising: the B
    operator may choose to continue, in which case A still computes using the
    permanent-pier centerline as the final launch position.
    """

    xs = [float(pier.x) for pier in piers if pier.pier_type == "permanent"]
    if not xs:
        return None
    profile = profile or ModelLaunchProfile()
    _frame, bridge = _resolve_launch_frame(model, profile, launch_direction)
    edge_margin = float(profile.permanent_support_edge_margin_m)
    if not math.isfinite(edge_margin) or edge_margin < 0.0:
        raise LaunchModelError(
            "永久墩边距参数必须是大于等于 0 的有限数值",
            code="INVALID_COORDINATE",
        )
    permanent_min = min(xs)
    permanent_max = max(xs)
    permanent_span = permanent_max - permanent_min
    allowed_span = bridge.body_length - 2.0 * edge_margin
    if permanent_span <= allowed_span + 1e-9:
        return None
    return (
        f"永久墩纵向跨度 {permanent_span:.3f}m 超过允许值 "
        f"{allowed_span:.3f}m（主桥实体长 {bridge.body_length:.3f}m，"
        f"两侧各留边距 {edge_margin:.3f}m）；请核对永久墩坐标"
        f"（最左 x={permanent_min:.3f}，最右 x={permanent_max:.3f}）"
        "和主桥长度参数"
    )


def bridge_extents(model: MctDocument, profile: ModelLaunchProfile,
                   frame: LaunchFrame) -> BridgeExtents:
    """Get the main-bridge tail/head and guide front in the launch frame."""
    guide_stations = _group_node_stations(model, profile.guide_group, frame)
    if guide_stations:
        head = min(guide_stations)
        guide_front = max(guide_stations)
        head_source = "guide_root"
    else:
        main_stations: list[float] = []
        for group_name in (profile.tie_group, "主拱"):
            main_stations.extend(_group_node_stations(model, group_name, frame))
        if not main_stations:
            raise LaunchModelError(
                f"无法从 {profile.guide_group!r}/{profile.tie_group!r}/主拱 组确定主桥头部",
                code="MODEL_REBUILD_FAILED",
            )
        head = max(main_stations)
        guide_front = head
        head_source = "main_front"
    if head <= 0.0:
        raise LaunchModelError(
            "主桥头部位置必须大于桥尾（0）",
            code="MODEL_REBUILD_FAILED",
        )
    if guide_front < head:
        guide_front = head
    body_tail, body_head = _main_bridge_body_extents(model, profile, frame)
    return BridgeExtents(
        tail=0.0,
        head=head,
        guide_front=guide_front,
        head_source=head_source,
        body_tail=body_tail,
        body_head=body_head,
    )


def _resolve_launch_frame(model: MctDocument, profile: ModelLaunchProfile,
                          launch_direction: Sequence[float]
                          ) -> tuple[LaunchFrame, BridgeExtents]:
    """Resolve B's positive-x launch direction against the bridge geometry.

    B coordinates always use +x as the launch direction.  Some MCTs are drawn
    with their guide beam at the opposite end of the project x axis; if the
    requested direction points away from the guide, use the opposite project
    direction and still keep the B x signs unchanged.
    """
    frame = launch_frame(model, profile, launch_direction)
    try:
        return frame, bridge_extents(model, profile, frame)
    except LaunchModelError as original_error:
        opposite = (-frame.u[0], -frame.u[1])
        try:
            opposite_frame = launch_frame(model, profile, opposite)
            return opposite_frame, bridge_extents(model, profile, opposite_frame)
        except LaunchModelError:
            raise original_error


def _set_support_intervals(support_index: SupportBeamIndex,
                           supports: Sequence[SupportLocation],
                           profile: ModelLaunchProfile) -> None:
    """Use one continuous support line for every support, without beam-type
    distinction.  The front/rear of the combined support system come from the
    model's longitudinal support lines."""
    tolerance = profile.support_tolerance_m
    front = support_index.s_max
    rear = support_index.s_min
    for support in supports:
        support.d_on = support.s1 - front
        support.d_off = support.s1 - rear
        support.initially_active = rear - tolerance <= support.s1 <= front + tolerance
        if support.s1 < rear - tolerance:
            raise LaunchModelError(
                f"支墩 P{support.index + 1:02d} 位于统一支承线尾端之后，无法参与顶推",
                code="INVALID_COORDINATE",
            )


def _active_at(support: SupportLocation, distance: float, eps: float = 0.0) -> bool:
    current = distance + eps
    return support.d_on <= current <= support.d_off


def _event_groups(events: Iterable[SupportEvent]) -> list[EventGroup]:
    ordered = sorted(events, key=lambda event: (event.distance, event.kind, event.support_index))
    groups: list[list[SupportEvent]] = []
    for event in ordered:
        if groups and abs(event.distance - groups[-1][0].distance) <= EVENT_GROUP_TOL_M:
            groups[-1].append(event)
        else:
            groups.append([event])
    result: list[EventGroup] = []
    for group in groups:
        kinds = {event.kind for event in group}
        if kinds == {"up"}:
            kind = "up"
        elif kinds == {"release"}:
            kind = "release"
        else:
            kind = "mixed"
        result.append(EventGroup(
            distance=group[0].distance,
            kind=kind,
            events=tuple(group),
        ))
    return result


def _format_distance(value: float) -> str:
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def support_y_at_stage(support: SupportLocation, distance: float,
                       bridge: BridgeExtents) -> float:
    """Effective transverse coordinate of a support at a launch position.

    B supplies the tie/main-girder support-line y.  While the pier is under
    the launching nose, the same support automatically uses the outer guide
    support-line y; once the main bridge head reaches the pier, it switches
    back to the input tie support-line y.
    """
    relative = support.s1 - distance
    if support.guide_t is not None and relative > bridge.head:
        return support.guide_t
    if support.tie_t is not None:
        return support.tie_t
    return support.t


def _fixed_support_for(stage_name: str, distance: float,
                       active: Sequence[int], supports: Sequence[SupportLocation],
                       bridge: BridgeExtents) -> int:
    midpoint = bridge.head / 2.0
    candidates = [support for support in supports if support.index in active]
    if not candidates:
        raise LaunchModelError(
            f"阶段 {stage_name!r} 没有活动支墩，无法自动设置固定支座",
            code="INVALID_COORDINATE",
        )
    best = min(candidates, key=lambda support: (
        abs((support.s1 - distance) - midpoint),
        support_y_at_stage(support, distance, bridge),
        support.index,
    ))
    return best.index


def _build_stages(supports: Sequence[SupportLocation],
                  event_groups: Sequence[EventGroup],
                  bridge: BridgeExtents,
                  launch_end: float) -> list[PlannedStage]:
    stages: list[PlannedStage] = []

    def add_stage(name: str, kind: str, distance: float, eps: float,
                  event_group_index: int | None = None) -> None:
        active = tuple(
            support.index for support in supports
            if _active_at(support, distance, eps)
        )
        fixed = _fixed_support_for(name, distance, active, supports, bridge)
        stages.append(PlannedStage(
            index=len(stages) + 1,
            name=name,
            kind=kind,
            d=distance,
            active_supports=active,
            fixed_support=fixed,
            event_group_index=event_group_index,
        ))

    for group_index, group in enumerate(event_groups):
        label = _format_distance(group.distance)
        if group.kind == "up":
            after_kind = "after_up"
            suffix = "上墩"
        elif group.kind == "release":
            after_kind = "after_release"
            suffix = "脱离"
        else:
            after_kind = "after_mixed"
            suffix = "上墩+脱离"
        add_stage(f"顶推{label}", "before", group.distance, -EVENT_EPS_M)
        add_stage(f"顶推{label}-{suffix}", after_kind, group.distance,
                  EVENT_EPS_M, event_group_index=group_index)
    add_stage("最终状态", "final", launch_end, 0.0)
    return stages


def plan_launch_stages(model: MctDocument, piers: Sequence[Pier],
                       profile: ModelLaunchProfile | None = None,
                       launch_direction: Sequence[float] = (1.0, 0.0),
                       support_y_resolver: SupportYResolver | None = None,
                       ) -> LaunchPlanningResult:
    """Plan the full launch window and event stages from geometry only.

    ``launch_direction`` follows B's convention: +x is the launch direction.
    The bridge's project-axis orientation is resolved automatically from the
    guide beam, so a model drawn in the opposite direction needs no B-side
    coordinate flip.

    ``support_y_resolver`` is the optional extension point for support-line y
    lookup.  Its default implementation reads the current model's support
    lines; a later MIDAS/MAPI integration can supply its own resolver without
    changing the stage rules.
    """
    profile = profile or ModelLaunchProfile()
    if not piers:
        raise LaunchModelError("支墩数组为空", code="EMPTY_PIERS")

    frame, bridge = _resolve_launch_frame(model, profile, launch_direction)
    support_index = build_support_index(model, profile, frame)

    raw_piers = tuple(piers)
    groups = _group_stations(raw_piers, profile.station_tolerance_m)
    raw_last = max(float(pier.x) for pier in raw_piers)
    if any(float(pier.x) < 0.0 for pier in raw_piers):
        raise LaunchModelError(
            "支墩 x 坐标不能小于初始桥尾的 x=0",
            code="INVALID_COORDINATE",
        )
    normalized_last = raw_last

    permanent_center = _permanent_pier_center(raw_piers)

    normalized_piers = tuple(
        Pier(
            x=float(pier.x),
            y=float(pier.y),
            section_id=pier.section_id,
            pier_type=pier.pier_type,
            pier_id=pier.pier_id,
        )
        for pier in raw_piers
    )
    supports = locate_supports(
        normalized_piers, model, profile, frame, support_index,
        support_y_resolver=support_y_resolver,
    )
    _set_support_intervals(support_index, supports, profile)
    support_front = support_index.s_max
    support_rear = support_index.s_min

    if permanent_center is not None:
        launch_end = permanent_center - bridge.body_center
    else:
        launch_end = normalized_last - bridge.head
    if launch_end <= 0.0:
        if permanent_center is not None:
            raise LaunchModelError(
                f"永久墩纵向中线（x={permanent_center:.3f}）与主桥实体中线"
                f"（x={bridge.body_center:.3f}）的顶推距离为 "
                f"{launch_end:.3f}m，无法形成有效顶推过程",
                code="INVALID_COORDINATE",
            )
        raise LaunchModelError(
            f"最后一组支墩（x={normalized_last:.3f}）未超过主桥头部"
            f"（x={bridge.head:.3f}），无法形成有效顶推过程",
            code="INVALID_COORDINATE",
        )

    events: list[SupportEvent] = []
    event_tol = profile.support_tolerance_m
    for support in supports:
        if event_tol < support.d_on < launch_end - EVENT_EPS_M:
            events.append(SupportEvent(support.d_on, "up", support.index))
        if event_tol < support.d_off < launch_end - EVENT_EPS_M:
            events.append(SupportEvent(support.d_off, "release", support.index))

    event_groups = _event_groups(events)
    stages = _build_stages(supports, event_groups, bridge, launch_end)

    normalized_groups = [
        StationGroup(
            index=group.index,
            raw_min=group.raw_min,
            raw_max=group.raw_max,
            normalized_min=group.raw_min,
            normalized_max=group.raw_max,
            pier_indices=group.pier_indices,
        )
        for group in groups
    ]

    return LaunchPlanningResult(
        frame=frame,
        support_index=support_index,
        support_front=support_front,
        support_rear=support_rear,
        raw_piers=raw_piers,
        station_groups=tuple(normalized_groups),
        station_shift=0.0,
        bridge=bridge,
        supports=tuple(supports),
        events=tuple(event_groups),
        stages=tuple(stages),
        launch_end=launch_end,
        event_count=len(event_groups),
        model_stage_count=len(model.stages),
    )
