# -*- coding: utf-8 -*-
"""Model contract, coordinate frame and support-beam geometry for launch rebuilds.

B-side pier coordinates are relative to the initial tail midspan: ``x`` is
positive along the launch direction and ``y`` is transverse.  This module
keeps that contract free of any HTTP/API code and locates the longitudinal
support beams in the base MCT.

The generated launch window and stages are derived from geometry and B pier
positions only; old construction-stage history is not used as a rule source.
Stage planning itself lives in ``launch_stage_plan``.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Protocol, Sequence

from .contracts import Pier
from .mct_doc import MctDocument


class LaunchModelError(ValueError):
    """A candidate layout or reference model cannot be rebuilt."""

    def __init__(self, message: str, *, code: str = "MODEL_REBUILD_FAILED",
                 detail: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.detail = detail


DEFAULT_TEMP_PREFIX = "TEMP_SUP_"


def _norm(a: tuple[float, float]) -> float:
    return math.hypot(a[0], a[1])


def _unit(a: tuple[float, float]) -> tuple[float, float]:
    length = _norm(a)
    if length <= 1e-12:
        raise LaunchModelError("顶推方向向量不能为零向量", code="INVALID_COORDINATE")
    return (a[0] / length, a[1] / length)


@dataclass(frozen=True)
class ModelLaunchProfile:
    """Optional per-model overrides; defaults cover TJB-like models."""

    model_version: str | None = None
    temp_support_prefix: str = DEFAULT_TEMP_PREFIX
    allow_legacy_support_groups: bool = True
    permanent_support_keywords: tuple[str, ...] = ("落梁",)
    support_beam_group: str = "临时墩支承梁"
    tie_group: str = "系梁"
    guide_group: str = "导梁"
    transverse_sign: float = 1.0
    tail_origin: tuple[float, float] | None = None
    support_tolerance_m: float = 0.05
    snap_support_y: bool = True
    station_tolerance_m: float = 0.05
    tail_capture_tolerance_m: float = 0.5
    permanent_support_edge_margin_m: float = 1.0

    @classmethod
    def load(cls, model_path: str | Path,
             explicit: str | Path | None = None) -> "ModelLaunchProfile":
        model_path = Path(model_path)
        candidates: list[Path] = []
        if explicit:
            candidates.append(Path(explicit))
        candidates.extend([
            model_path.with_name(model_path.stem + ".launch_profile.json"),
            model_path.with_name("launch_profile.json"),
            model_path.with_suffix(".launch_profile.json"),
        ])
        for path in candidates:
            if path.is_file():
                raw = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(raw, Mapping):
                    raise LaunchModelError(f"模型配置文件必须是 JSON 对象：{path}")
                known = set(cls.__dataclass_fields__)
                data = {key: value for key, value in raw.items() if key in known}
                if "tail_origin" in data and data["tail_origin"] is not None:
                    tail = data["tail_origin"]
                    if not isinstance(tail, (list, tuple)) or len(tail) != 2:
                        raise LaunchModelError("tail_origin 必须是 [x, y]")
                    data["tail_origin"] = (float(tail[0]), float(tail[1]))
                if "permanent_support_keywords" in data:
                    data["permanent_support_keywords"] = tuple(
                        data["permanent_support_keywords"]
                    )
                return cls(**data)
        if explicit:
            raise LaunchModelError(f"模型配置文件不存在：{Path(explicit)}")
        return cls()

    def apply_to_frame_sign(self) -> float:
        return 1.0 if self.transverse_sign >= 0 else -1.0


@dataclass(frozen=True)
class LaunchFrame:
    """B coordinate frame expressed in the MCT coordinate system."""

    origin: tuple[float, float]
    u: tuple[float, float]
    v: tuple[float, float]

    def project(self, point: tuple[float, float]) -> tuple[float, float]:
        dx, dy = point[0] - self.origin[0], point[1] - self.origin[1]
        return dx * self.u[0] + dy * self.u[1], dx * self.v[0] + dy * self.v[1]

    def point(self, s: float, t: float) -> tuple[float, float]:
        return (self.origin[0] + s * self.u[0] + t * self.v[0],
                self.origin[1] + s * self.u[1] + t * self.v[1])

    def b_to_model(self, x: float, y: float) -> tuple[float, float]:
        return (self.origin[0] + x * self.u[0] + y * self.v[0],
                self.origin[1] + x * self.u[1] + y * self.v[1])


def _choose_transverse(u: tuple[float, float], sign: float) -> tuple[float, float]:
    """Pick a perpendicular axis that points towards global +Y by default."""
    c1 = (-u[1], u[0])
    c2 = (u[1], -u[0])
    v = c1 if (c1[1], c1[0]) > (c2[1], c2[0]) else c2
    if sign < 0:
        v = (-v[0], -v[1])
    return v


def _tail_origin(model: MctDocument, profile: ModelLaunchProfile,
                 u: tuple[float, float], v: tuple[float, float]) -> tuple[float, float]:
    if profile.tail_origin is not None:
        return (float(profile.tail_origin[0]), float(profile.tail_origin[1]))
    tie = model.groups.get(profile.tie_group)
    if tie is None:
        raise LaunchModelError(
            f"模型缺少 {profile.tie_group!r} 组，无法确定尾部跨中",
            code="MODEL_REBUILD_FAILED",
        )
    nodes = [(nid, model.nodes[nid]) for nid in tie.nodes if nid in model.nodes]
    if not nodes:
        raise LaunchModelError(f"{profile.tie_group!r} 组没有节点，无法确定尾部跨中")
    values = [(node.x * u[0] + node.y * u[1], node) for _id, node in nodes]
    lowest = min(s for s, _ in values)
    tail_nodes = [node for s, node in values
                  if abs(s - lowest) <= profile.tail_capture_tolerance_m]
    if not tail_nodes:
        tail_nodes = [min(values, key=lambda pair: pair[0])[1]]
    return (sum(node.x for node in tail_nodes) / len(tail_nodes),
            sum(node.y for node in tail_nodes) / len(tail_nodes))


def launch_frame(model: MctDocument, profile: ModelLaunchProfile,
                 launch_direction: Sequence[float]) -> LaunchFrame:
    """Build the B→model coordinate frame for a launch direction."""
    try:
        if len(launch_direction) != 2:
            raise ValueError
        direction = (float(launch_direction[0]), float(launch_direction[1]))
    except (TypeError, ValueError) as exc:
        raise LaunchModelError(
            "launch_direction 必须是二维数值向量",
            code="INVALID_COORDINATE",
        ) from exc
    u = _unit(direction)
    v = _choose_transverse(u, profile.apply_to_frame_sign())
    origin = _tail_origin(model, profile, u, v)
    return LaunchFrame(origin=origin, u=u, v=v)


@dataclass
class BeamSegment:
    element_id: int
    kind: str
    s0: float
    s1: float
    t0: float
    t1: float
    p0: tuple[float, float]
    p1: tuple[float, float]

    @property
    def t(self) -> float:
        return (self.t0 + self.t1) / 2.0

    @property
    def s_min(self) -> float:
        return min(self.s0, self.s1)

    @property
    def s_max(self) -> float:
        return max(self.s0, self.s1)


@dataclass
class SupportLine:
    kind: str
    t: float
    segments: list[BeamSegment] = field(default_factory=list)

    @property
    def s_min(self) -> float:
        return min(seg.s_min for seg in self.segments)

    @property
    def s_max(self) -> float:
        return max(seg.s_max for seg in self.segments)


@dataclass
class SupportBeamIndex:
    lines: dict[str, list[SupportLine]]
    all_segments: list[BeamSegment]

    @property
    def s_min(self) -> float:
        """Rear end of the combined longitudinal support system."""
        values = [line.s_min for lines in self.lines.values() for line in lines]
        if not values:
            raise LaunchModelError("模型没有可用的纵向支承线")
        return min(values)

    @property
    def s_max(self) -> float:
        """Front end of the combined longitudinal support system."""
        values = [line.s_max for lines in self.lines.values() for line in lines]
        if not values:
            raise LaunchModelError("模型没有可用的纵向支承线")
        return max(values)

    def classify(self, t: float, tolerance: float) -> SupportLine | None:
        candidates = [
            line
            for lines in self.lines.values()
            for line in lines
            if abs(t - line.t) <= tolerance
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda line: (abs(t - line.t), line.kind, line.t))

    def nearest_tie(self, t: float) -> SupportLine | None:
        """Nearest same-side tie-beam support line for an off-line B y."""
        lines = self.lines.get("tie", [])
        if not lines:
            return None
        same_side = [
            line for line in lines
            if (line.t >= 0.0) == (t >= 0.0)
        ]
        return min(same_side or lines, key=lambda line: (abs(t - line.t), line.t))


def _nearest_same_side_t(lines: Sequence[SupportLine], target_t: float) -> float | None:
    """Return the nearest support-line y on the same transverse side."""
    same_side = [
        line for line in lines
        if (line.t >= 0.0) == (target_t >= 0.0)
    ]
    if not same_side:
        return None
    return min(same_side, key=lambda line: abs(line.t - target_t)).t


class SupportYResolver(Protocol):
    """Reserved interface for mapping input support y to model support lines.

    A future MIDAS/MAPI reader can implement these methods from the opened
    MIDAS model and pass the instance to ``plan_launch_stages``.
    """

    def guide_y(self, input_y: float, input_kind: str) -> float | None:
        ...

    def tie_y(self, input_y: float, input_kind: str) -> float | None:
        ...


@dataclass(frozen=True)
class ModelSupportYResolver:
    """Default resolver: read support-line y values from the loaded model."""

    support_index: SupportBeamIndex

    def guide_y(self, input_y: float, input_kind: str) -> float | None:
        if input_kind == "guide":
            return input_y
        return _nearest_same_side_t(
            self.support_index.lines.get("guide", []), input_y
        )

    def tie_y(self, input_y: float, input_kind: str) -> float | None:
        if input_kind == "tie":
            return input_y
        return _nearest_same_side_t(
            self.support_index.lines.get("tie", []), input_y
        )


def build_support_index(model: MctDocument, profile: ModelLaunchProfile,
                        frame: LaunchFrame) -> SupportBeamIndex:
    """Find longitudinal support lines in the tie and guide-beam groups."""
    tie_elems = (set(model.groups[profile.tie_group].elems)
                 if profile.tie_group in model.groups else set())
    guide_elems = (set(model.groups[profile.guide_group].elems)
                   if profile.guide_group in model.groups else set())
    if profile.support_beam_group in model.groups:
        eligible = set(model.groups[profile.support_beam_group].elems)
    else:
        eligible = tie_elems | guide_elems

    segments: list[BeamSegment] = []
    for eid in sorted(eligible):
        element = model.elements.get(eid)
        if element is None or not element.is_beam:
            continue
        in_tie, in_guide = eid in tie_elems, eid in guide_elems
        if in_tie and in_guide:
            # A member shared by both groups is not a legal support line.
            continue
        kind = "guide" if in_guide else ("tie" if in_tie else "")
        if not kind:
            continue
        node0, node1 = model.node(element.ni), model.node(element.nj)
        p0, p1 = (node0.x, node0.y), (node1.x, node1.y)
        s0, t0 = frame.project(p0)
        s1, t1 = frame.project(p1)
        if abs(t1 - t0) > profile.support_tolerance_m:
            continue  # transverse member, not a longitudinal support line
        if abs(s1 - s0) <= profile.support_tolerance_m:
            continue
        segments.append(BeamSegment(eid, kind, s0, s1, t0, t1, p0, p1))

    by_kind: dict[str, list[SupportLine]] = {"tie": [], "guide": []}
    for kind in ("tie", "guide"):
        kind_segments = sorted((seg for seg in segments if seg.kind == kind),
                               key=lambda seg: seg.t)
        clusters: list[list[BeamSegment]] = []
        for segment in kind_segments:
            if clusters and abs(segment.t - clusters[-1][0].t) <= profile.support_tolerance_m:
                clusters[-1].append(segment)
            else:
                clusters.append([segment])
        for cluster in clusters:
            t_center = sum(seg.t for seg in cluster) / len(cluster)
            by_kind[kind].append(SupportLine(kind, t_center, cluster))

    # Only the outermost pair of guide-beam longitudinal lines is used as
    # guide-support lines.  Inner longitudinal guide beams (for example the
    # currently detected +/-9.48 and +/-3.16 lines) are not temporary-support
    # locations.
    guide_lines = by_kind.get("guide", [])
    if guide_lines:
        outer = max(abs(line.t) for line in guide_lines)
        by_kind["guide"] = [
            line for line in guide_lines
            if abs(abs(line.t) - outer) <= profile.support_tolerance_m
        ]

    return SupportBeamIndex(by_kind, segments)


@dataclass
class SupportLocation:
    index: int
    x_b: float
    y_b: float
    ground: tuple[float, float]
    s1: float
    t: float
    y_snap: float
    kind: str
    line: SupportLine
    guide_t: float | None = None
    tie_t: float | None = None
    initially_active: bool = False
    d_on: float = 0.0
    d_off: float = 0.0


def locate_supports(piers: Sequence[Pier], model: MctDocument,
                    profile: ModelLaunchProfile, frame: LaunchFrame,
                    support_index: SupportBeamIndex,
                    support_y_resolver: SupportYResolver | None = None
                    ) -> list[SupportLocation]:
    """Validate B pier coordinates and snap them onto support lines."""
    supports: list[SupportLocation] = []
    resolver = support_y_resolver or ModelSupportYResolver(support_index)
    seen: set[tuple[float, float, str]] = set()
    tolerance = profile.support_tolerance_m
    for index, pier in enumerate(piers):
        s = float(pier.x)
        t_ground = float(pier.y)
        line = support_index.classify(t_ground, tolerance)
        if line is None and profile.snap_support_y:
            # B 的永久/临时墩 y 可能画在系梁支承线之外。按用户约定，
            # 统一固定到同侧最近的系梁支承线，再沿用原有的导梁 y 映射。
            line = support_index.nearest_tie(t_ground)
        if line is None:
            raise LaunchModelError(
                f"第 {index + 1} 根支墩 (x={pier.x:.3f}, y={pier.y:.3f}) "
                "没有落在纵向支承线上",
                code="INVALID_COORDINATE",
                detail="支墩 y 应等于某条临时墩支承梁的横向坐标",
            )
        key = (round(s, 5), round(line.t, 5), line.kind)
        if key in seen:
            raise LaunchModelError(
                f"第 {index + 1} 根支墩与前一根坐标重合",
                code="INVALID_COORDINATE",
            )
        seen.add(key)
        supports.append(SupportLocation(
            index=index,
            x_b=s,
            y_b=t_ground,
            ground=frame.point(s, line.t),
            s1=s,
            t=line.t,
            y_snap=abs(line.t - t_ground),
            kind=line.kind,
            line=line,
            guide_t=resolver.guide_y(line.t, line.kind),
            tie_t=resolver.tie_y(line.t, line.kind),
        ))
    return supports
