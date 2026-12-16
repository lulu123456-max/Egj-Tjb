# -*- coding: utf-8 -*-
"""模型体检：把用户给的 .mcb 归一成一份能力清单。

输入是"任意用户的模型"，输出是 B 侧能依赖的 ModelCapabilities。
本模块不简化模型，只负责看清它有什么（简化交给 simplify.py）。
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .contracts import ModelCapabilities, StageInfo
from .mapi_client import MapiClient

# 阶段名关键词 → 类型
_STAGE_KINDS = (
    ("support_switch", ("落架", "换支", "支承切换", "倒支")),
    ("other", ("拆", "张拉", "落梁", "合龙")),
    ("advance", ("顶推", "推进", "拼装", "CS")),
)

_POSITION_RE = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*m?\s*$")


@dataclass(frozen=True)
class GroupInfo:
    key: str
    name: str
    nodes: tuple[int, ...] = ()
    elems: tuple[int, ...] = ()


@dataclass(frozen=True)
class Inventory:
    model_path: str
    fingerprint: str
    stages: tuple[tuple[str, int], ...] = ()          # (name, NO)
    groups: tuple[GroupInfo, ...] = ()
    node_count: int = 0
    elem_count: int = 0
    support_count: int = 0
    node_xy: dict[int, tuple[float, float]] = field(default_factory=dict)

    def group_names(self) -> tuple[str, ...]:
        return tuple(g.name for g in self.groups)


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _parse_stages(payload: dict) -> tuple[tuple[str, int], ...]:
    raw = payload.get("STAG") or payload.get("Stage") or {}
    items: list[tuple[str, int]] = []
    if isinstance(raw, dict):
        for item in raw.values():
            if isinstance(item, dict) and "NAME" in item:
                items.append((str(item["NAME"]).strip(), int(item.get("NO", 0))))
    items.sort(key=lambda pair: pair[1])
    return tuple(items)


def _parse_groups(payload: dict) -> tuple[GroupInfo, ...]:
    raw = payload.get("GRUP") or {}
    groups: list[GroupInfo] = []
    if isinstance(raw, dict):
        for key, item in raw.items():
            if not isinstance(item, dict):
                continue
            groups.append(GroupInfo(
                key=str(key),
                name=str(item.get("NAME", f"组{key}")).strip(),
                nodes=tuple(int(n) for n in _as_list(item.get("N_LIST"))),
                elems=tuple(int(e) for e in _as_list(item.get("E_LIST"))),
            ))
    return tuple(groups)


def _parse_nodes(payload: dict) -> dict[int, tuple[float, float]]:
    raw = payload.get("NODE") or {}
    result: dict[int, tuple[float, float]] = {}
    if isinstance(raw, dict):
        for key, item in raw.items():
            if isinstance(item, dict) and "X" in item and "Y" in item:
                try:
                    result[int(key)] = (float(item["X"]), float(item["Y"]))
                except (TypeError, ValueError):
                    continue
    return result


def _classify_stage(name: str) -> str:
    for kind, keywords in _STAGE_KINDS:
        if any(word in name for word in keywords):
            return kind
    return "other"


def _fingerprint(path: str) -> str:
    stat = os.stat(path)
    payload = f"{os.path.abspath(path)}|{stat.st_size}|{int(stat.st_mtime)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def intake(client: MapiClient, model_path: str, *, fetch_nodes: bool = True) -> Inventory:
    """打开模型并体检。失败时抛 MapiError（由调用方翻译成 status）。"""
    path = Path(model_path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"模型不存在：{path}")

    client.open_model(str(path))

    stages = _parse_stages(client.get_db("STAG"))
    groups = _parse_groups(client.get_db("GRUP"))

    node_xy: dict[int, tuple[float, float]] = {}
    node_count = 0
    if fetch_nodes:
        try:
            nodes_payload = client.get_db("NODE")
            node_xy = _parse_nodes(nodes_payload)
            node_count = len(node_xy)
        except Exception:  # 节点不是必需，失败就降级
            node_xy = {}

    elem_count = sum(len(g.elems) for g in groups)
    try:
        supports = sum(len(_as_list(v)) for v in (client.get_db("CONS").get("CONS") or {}).values())
    except Exception:
        supports = 0

    return Inventory(
        model_path=str(path),
        fingerprint=_fingerprint(str(path)),
        stages=stages,
        groups=groups,
        node_count=node_count,
        elem_count=elem_count,
        support_count=supports,
        node_xy=node_xy,
    )


def _group_centroid(group: GroupInfo, node_xy: dict[int, tuple[float, float]]) -> tuple[float, float] | None:
    coords = [node_xy[n] for n in group.nodes if n in node_xy]
    if not coords:
        return None
    return (sum(c[0] for c in coords) / len(coords),
            sum(c[1] for c in coords) / len(coords))


def derive_candidates(inventory: Inventory, group_name_keywords: Iterable[str] = ("支撑", "支架", "临时墩", "临时支撑")
                      ) -> tuple[tuple[float, float], ...]:
    """从"临时支撑"类结构组的节点形心推断候选墩位。

    有坐标就用形心；没有就把组名末尾的 "75m" 解析成里程（y 记 0，标记为近似）。
    """
    keywords = tuple(group_name_keywords)
    positions: list[tuple[float, float]] = []
    for group in inventory.groups:
        if not any(word in group.name for word in keywords):
            continue
        centroid = _group_centroid(group, inventory.node_xy)
        if centroid is not None:
            positions.append((round(centroid[0], 2), round(centroid[1], 2)))
            continue
        match = _POSITION_RE.search(group.name)
        if match:
            positions.append((float(match.group(1)), 0.0))
    # 去重并按里程排序
    return tuple(sorted(set(positions)))


def build_capabilities(
    inventory: Inventory,
    *,
    monitored_groups: Iterable[str] = (),
    simplifications: Iterable[str] = (),
    fidelity: dict[str, float] | None = None,
    est_eval_seconds: float | None = None,
    units: tuple[str, str] = ("KN", "M"),
) -> ModelCapabilities:
    candidates = derive_candidates(inventory)
    return ModelCapabilities(
        model_fingerprint=inventory.fingerprint,
        units=units,
        coordinates="discrete" if candidates else "continuous",
        candidate_positions=candidates,
        stages=tuple(
            StageInfo(name=name, index=index, kind=_classify_stage(name))
            for index, (name, _no) in enumerate(inventory.stages)
        ),
        support_groups=tuple(g.name for g in inventory.groups if "支撑" in g.name or "支架" in g.name),
        monitored_groups=tuple(monitored_groups),
        simplifications=tuple(simplifications),
        fidelity=dict(fidelity or {}),
        est_eval_seconds=est_eval_seconds,
    )
