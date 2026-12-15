# -*- coding: utf-8 -*-
"""墩位映射：把 B 给的连续坐标落到模型的节点/支承组上。

两种模型形态：
- discrete：模型只有若干现成支承组（如 TJB 的 61 组），墩位只能吸附过去；
- continuous：模型允许在任意节点加支承，吸附到最近节点即可。

映射不上就是 UNSUPPORTED_LAYOUT，绝不"凑合放一个"——那会让优化结果不可实施。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from .contracts import Layout

DEFAULT_TOLERANCE_M = 1.0


@dataclass(frozen=True)
class SupportTarget:
    pier_index: int
    x: float
    y: float
    node_id: int | None
    snap_distance: float
    section_id: str | None = None


@dataclass(frozen=True)
class MappingResult:
    targets: tuple[SupportTarget, ...]
    unsupported: tuple[int, ...]
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.unsupported


def _nearest(point: tuple[float, float],
             pool: Iterable[tuple[int, float, float]]) -> tuple[int, float] | None:
    best: tuple[int, float] | None = None
    px, py = point
    for node_id, x, y in pool:
        distance = math.hypot(px - x, py - y)
        if best is None or distance < best[1]:
            best = (node_id, distance)
    return best


def map_layout(
    layout: Layout,
    *,
    coordinates: str,
    node_xy: Mapping[int, tuple[float, float]],
    candidates: Sequence[tuple[float, float]] = (),
    tolerance_m: float = DEFAULT_TOLERANCE_M,
) -> MappingResult:
    """把每根支墩映射到节点。

    discrete 模式下 candidates 是模型自带的候选墩位（索引即"虚拟节点"，
    node_id 记 None，由 fea 侧按候选位对应的支承组处理）。
    """
    if coordinates not in ("continuous", "discrete"):
        raise ValueError(f"coordinates 只能是 continuous/discrete：{coordinates!r}")

    targets: list[SupportTarget] = []
    unsupported: list[int] = []
    warnings: list[str] = []
    used_nodes: dict[int, int] = {}

    if coordinates == "discrete":
        pool = [(index, x, y) for index, (x, y) in enumerate(candidates)]
    else:
        pool = [(node_id, x, y) for node_id, (x, y) in node_xy.items()]

    if not pool:
        return MappingResult((), tuple(range(len(layout.piers))), ("模型没有可用的节点/候选位",))

    for index, pier in enumerate(layout.piers):
        found = _nearest((pier.x, pier.y), pool)
        if found is None or found[1] > tolerance_m:
            unsupported.append(index)
            continue
        node_id, distance = found
        if node_id in used_nodes:
            warnings.append(
                f"支墩 {index} 与 {used_nodes[node_id]} 吸附到同一位置（{node_id}），已判为不可表达"
            )
            unsupported.append(index)
            continue
        used_nodes[node_id] = index
        targets.append(SupportTarget(
            pier_index=index, x=pier.x, y=pier.y,
            node_id=node_id, snap_distance=round(distance, 3), section_id=pier.section_id,
        ))

    return MappingResult(tuple(targets), tuple(unsupported), tuple(warnings))
