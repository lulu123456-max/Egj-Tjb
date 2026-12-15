# -*- coding: utf-8 -*-
"""施工阶段筛选：把 73 个阶段压到"够用且不漏极值"的一组。

纯函数，不碰网络。规则：
- 支撑切换、张拉、落梁这类"事件阶段"一律保留（极值常出在这里）。
- 顶推推进阶段按等间隔抽样，首尾必留。
- 全量模式直接返回全部，供基准比对用。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .contracts import StageInfo

MODES = ("all", "key", "sampled")


@dataclass(frozen=True)
class StageSelection:
    mode: str
    names: tuple[str, ...]
    total: int

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"未知模式 {self.mode!r}，可选 {MODES}")

    @property
    def ratio(self) -> float:
        return len(self.names) / self.total if self.total else 0.0


def _evenly(items: Sequence[str], keep: int) -> list[str]:
    if keep >= len(items):
        return list(items)
    if keep <= 1:
        return list(items[-1:])
    step = (len(items) - 1) / (keep - 1)
    picked = [items[round(i * step)] for i in range(keep)]
    # 去重保序
    return list(dict.fromkeys(picked))


def select_stages(stages: Sequence[StageInfo], *, mode: str = "key",
                  max_stages: int = 20) -> StageSelection:
    """按模式挑阶段名。

    mode="all"      全量（基准比对用，慢）
    mode="key"      事件阶段全留 + 推进阶段等间隔抽样（默认）
    mode="sampled"  一律等间隔抽样，不看事件
    """
    if mode not in MODES:
        raise ValueError(f"未知模式 {mode!r}，可选 {MODES}")

    total = len(stages)
    if total == 0:
        return StageSelection(mode=mode, names=(), total=0)

    names = [s.name for s in stages]
    if mode == "all" or total <= max_stages:
        return StageSelection(mode=mode, names=tuple(names), total=total)

    if mode == "sampled":
        picked = _evenly(names, max_stages)
        return StageSelection(mode=mode, names=tuple(picked), total=total)

    # key 模式
    event_names = [s.name for s in stages if s.kind != "advance"]
    advance_names = [s.name for s in stages if s.kind == "advance"]
    budget = max(2, max_stages - len(event_names))
    picked_advance = _evenly(advance_names, budget) if advance_names else []

    # 保持原始顺序
    keep = set(event_names) | set(picked_advance)
    ordered = [name for name in names if name in keep]
    if not ordered:
        ordered = _evenly(names, max_stages)
    return StageSelection(mode="key", names=tuple(ordered), total=total)
