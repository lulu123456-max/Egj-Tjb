# -*- coding: utf-8 -*-
"""模型简化：把"用户的复杂模型"收敛成"够算、且不失真"的分析模型。

设计原则：
1. 只做**可回退**的简化，每一步都留痕，原模型文件只读。
2. 先给方案（Plan），再谈执行（apply）——执行需要写模型，属 P0 未验证能力。
3. 保真度用"简化前后同一批墩位的指标偏差"衡量，超阈值就回退该规则。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping

from .contracts import EvalResult
from .model_intake import Inventory

# 默认保留的结构组关键词（顶推受力主体）
DEFAULT_KEEP_KEYWORDS = (
    "主梁", "拱肋", "拱脚", "系梁", "横撑", "横梁", "导梁", "临时支撑", "支撑", "支架",
)

DEFAULT_FIDELITY_TOLERANCE = 0.05  # 5%


@dataclass(frozen=True)
class Rule:
    id: str
    name: str
    risk: str
    threshold: str


RULES: tuple[Rule, ...] = (
    Rule("S1", "结构裁剪：只保留受力主体组，其余钝化", "误删受力构件", "组数 > 30"),
    Rule("S2", "板壳简化：非关键区域改等效梁/壳", "局部应力失真", "PLATE 占比 > 30%"),
    Rule("S3", "连接简化：非关键弹性连接改刚性/桁架", "刚度分布变化", "ELASTICLINK > 800"),
    Rule("S4", "阶段抽样：只算关键阶段，结果取包络", "漏瞬时极值", "阶段数 > 40"),
    Rule("S5", "分析选项：关温度/收缩徐变/移动荷载", "与目标指标无关", "恒适用"),
)


@dataclass(frozen=True)
class Action:
    rule_id: str
    detail: str
    payload: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class SimplificationPlan:
    needed: bool
    actions: tuple[Action, ...]
    keep_groups: tuple[str, ...]
    drop_groups: tuple[str, ...]
    reason: str

    def to_dict(self) -> dict:
        return {
            "needed": self.needed,
            "reason": self.reason,
            "keep_groups": list(self.keep_groups),
            "drop_groups": list(self.drop_groups),
            "actions": [
                {"rule": a.rule_id, "detail": a.detail, "payload": dict(a.payload)}
                for a in self.actions
            ],
        }


def _classify_groups(inventory: Inventory, keep_keywords: Iterable[str]
                     ) -> tuple[tuple[str, ...], tuple[str, ...]]:
    keywords = tuple(keep_keywords)
    keep: list[str] = []
    drop: list[str] = []
    for group in inventory.groups:
        (keep if any(word in group.name for word in keywords) else drop).append(group.name)
    return tuple(keep), tuple(drop)


def plan_simplification(
    inventory: Inventory,
    *,
    keep_keywords: Iterable[str] = DEFAULT_KEEP_KEYWORDS,
    max_groups: int = 30,
    max_stages: int = 40,
) -> SimplificationPlan:
    """根据体检结果判断"要不要简化、怎么简化"。不执行任何写操作。"""
    keep, drop = _classify_groups(inventory, keep_keywords)
    actions: list[Action] = []
    reasons: list[str] = []

    if len(inventory.groups) > max_groups and drop:
        actions.append(Action("S1", f"钝化 {len(drop)} 个非受力组",
                              {"drop_groups": list(drop)}))
        reasons.append(f"结构组 {len(inventory.groups)} > {max_groups}")

    if len(inventory.stages) > max_stages:
        actions.append(Action("S4", f"阶段 {len(inventory.stages)} 个，按关键阶段抽样",
                              {"max_stages": max_stages}))
        reasons.append(f"施工阶段 {len(inventory.stages)} > {max_stages}")

    actions.append(Action("S5", "关闭温度/收缩徐变/移动荷载，仅保留恒载+施工阶段"))
    reasons.append("分析选项与目标指标无关")

    return SimplificationPlan(
        needed=len(actions) > 1,
        actions=tuple(actions),
        keep_groups=keep,
        drop_groups=drop,
        reason="；".join(reasons),
    )


def fidelity_report(
    original: EvalResult,
    simplified: EvalResult,
    *,
    tolerance: float = DEFAULT_FIDELITY_TOLERANCE,
) -> dict[str, object]:
    """对比同一布局在"原模型"与"简化模型"上的指标偏差。

    返回 {metric: 相对偏差, ...} 与 passed 标记；非 ok 结果直接判失败。
    相对偏差以原模型值为基准；原值为 0 时退化为绝对差。
    """
    if not original.ok or not simplified.ok:
        return {"passed": False, "reason": "存在非 ok 结果",
                "original": original.status.value, "simplified": simplified.status.value}

    deviations: dict[str, float] = {}
    for key, base in original.metrics.items():
        other = simplified.metrics.get(key)
        if other is None:
            deviations[key] = float("inf")
            continue
        denominator = abs(base.value) if abs(base.value) > 1e-9 else 1.0
        deviations[key] = abs(other.value - base.value) / denominator

    worst = max(deviations.values()) if deviations else float("inf")
    return {
        "passed": worst <= tolerance,
        "tolerance": tolerance,
        "worst": round(worst, 4),
        "deviations": {k: round(v, 4) for k, v in deviations.items()},
    }
