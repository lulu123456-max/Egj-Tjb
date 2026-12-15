# -*- coding: utf-8 -*-
"""A/B 两侧唯一契约。

原则：
1. 只用标准库，不 import 任何业务模块（避免循环依赖）。
2. 这里只放"数据结构 + 语义约定"，不放算法、不放 HTTP。
3. 改动规则见 docs/接口契约.md：加字段升 minor，改语义升 major，两侧同 PR 改完。

术语：
- A 侧：MIDAS 仿真链路（config / mapi_client / model_intake / simplify / stage_plan / support_mapper / fea）
- B 侧：生成与优化链路（grid / fitness / ga / cli / ui）
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Protocol, Sequence

CONTRACT_VERSION = "1.1.0"


# --------------------------------------------------------------------------
# 状态与指标
# --------------------------------------------------------------------------
class Status(str, Enum):
    """评价结果状态。B 侧只认这些取值，不做字符串比较之外的推断。"""

    OK = "ok"
    INVALID_GEOMETRY = "invalid_geometry"        # 落禁区/间距不足：B 的责任
    UNSUPPORTED_LAYOUT = "unsupported_layout"    # 离散模型表达不了该坐标：A 的责任
    MODEL_NOT_READY = "model_not_ready"          # 未连接/模型未打开
    FEA_FAILED = "fea_failed"                    # 不收敛/求解报错
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


#: 指标准入表。键名、单位、方向在此固定，两侧不得各写各的。
#: direction="min" 表示越小越好（全部指标如此）。
METRIC_SPEC: dict[str, dict[str, str]] = {
    "max_pos_stress":     {"unit": "MPa", "name": "主梁最大拉应力", "group": "主梁/拱肋"},
    "max_neg_stress":     {"unit": "MPa", "name": "主梁最大压应力", "group": "主梁/拱肋"},
    "defl_z":             {"unit": "mm",  "name": "竖向挠度极值",   "group": "主梁"},
    "defl_y":             {"unit": "mm",  "name": "横向偏移极值",   "group": "主梁"},
    "guide_defl":         {"unit": "mm",  "name": "导梁端部挠度",   "group": "导梁"},
    "guide_root_stress":  {"unit": "MPa", "name": "导梁根部应力",   "group": "导梁"},
    "pier_reaction":      {"unit": "kN",  "name": "临时墩最大反力", "group": "临时支撑"},
    "pier_tilt":          {"unit": "mm",  "name": "墩身倾斜/沉降",  "group": "临时支撑"},
}

REQUIRED_METRICS: tuple[str, ...] = tuple(METRIC_SPEC)

#: 应力明细分组。请求里 `need.details` 用这些键；每个分组对应汇总表里的哪几项指标。
STRESS_GROUPS: dict[str, dict[str, object]] = {
    "main_stress": {
        "name": "主梁应力",
        "metrics": ("max_pos_stress", "max_neg_stress"),
    },
    "guide_stress": {
        "name": "导梁应力",
        "metrics": ("guide_root_stress",),
    },
}


class ContractError(ValueError):
    """契约被误用（例如指标缺项、规格未知）。不是评价失败，不该被吞掉。"""


# --------------------------------------------------------------------------
# 输入：一个候选布局
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Pier:
    """一根临时支墩。坐标用工程大地坐标，单位 m。"""

    x: float
    y: float
    spec: str = "Q235"

    def __post_init__(self) -> None:
        if self.spec not in SPEC_REGISTRY:
            raise ContractError(f"未知规格 {self.spec!r}，可选：{sorted(SPEC_REGISTRY)}")


@dataclass(frozen=True)
class Layout:
    """一套完整布置方案。piers 按推进方向有序，可为空（零支墩基线）。"""

    piers: tuple[Pier, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "piers", tuple(self.piers))

    def layout_id(self) -> str:
        """规范哈希：坐标取整到 mm、按 (x,y,spec) 排序，与录入顺序无关。

        两侧必须用同一个函数生成缓存键，否则缓存永远不命中。
        """
        items = sorted((round(p.x, 3), round(p.y, 3), p.spec) for p in self.piers)
        payload = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        return {"piers": [{"x": p.x, "y": p.y, "spec": p.spec} for p in self.piers]}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Layout":
        return cls(piers=tuple(
            Pier(x=float(item["x"]), y=float(item["y"]), spec=str(item.get("spec", "Q235")))
            for item in raw.get("piers", [])
        ))


#: 钢材规格登记表：编码 -> 单位造价（元/墩）。造价口径由 B 侧维护，A 侧只读。
SPEC_REGISTRY: dict[str, float] = {"Q235": 5000.0, "Q345": 7000.0}


# --------------------------------------------------------------------------
# 输出：一次评价
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class MetricValue:
    value: float
    unit: str
    stage: str | None = None
    entity: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.value, (int, float)):
            raise ContractError(f"指标值必须是数字，收到 {type(self.value).__name__}")


@dataclass(frozen=True)
class EvalResult:
    layout_id: str
    status: Status
    metrics: Mapping[str, MetricValue] = field(default_factory=dict)
    cost: float | None = None
    elapsed_s: float = 0.0
    cached: bool = False
    diagnostics: Mapping[str, Any] = field(default_factory=dict)
    contract_version: str = CONTRACT_VERSION
    #: 可选明细：只有请求里点名要了才填（见 docs/json交互方案.md 第 6 节）。
    #: 结构固定为 {"<分组>": {"component","unit","series","top"}}，避免 B 侧解析自由格式。
    details: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status is Status.OK:
            missing = [key for key in REQUIRED_METRICS if key not in self.metrics]
            if missing:
                raise ContractError(f"status=ok 但缺少指标：{missing}")

    @property
    def ok(self) -> bool:
        return self.status is Status.OK

    def to_dict(self) -> dict[str, Any]:
        return {
            "layout_id": self.layout_id,
            "status": self.status.value,
            "metrics": {
                key: {"value": m.value, "unit": m.unit, "stage": m.stage, "entity": m.entity}
                for key, m in self.metrics.items()
            },
            "details": dict(self.details),
            "cost": self.cost,
            "elapsed_s": self.elapsed_s,
            "cached": self.cached,
            "diagnostics": dict(self.diagnostics),
            "contract_version": self.contract_version,
        }

    @classmethod
    def failed(cls, layout_id: str, status: Status, *, elapsed_s: float = 0.0,
               **diagnostics: Any) -> "EvalResult":
        return cls(layout_id=layout_id, status=status, metrics={}, cost=None,
                   elapsed_s=elapsed_s, diagnostics=diagnostics)


# --------------------------------------------------------------------------
# 模型能力清单：A 体检后交给 B，B 据此选编码器
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class StageInfo:
    name: str
    index: int
    kind: str = "advance"  # advance / support_switch / other


@dataclass(frozen=True)
class ModelCapabilities:
    model_fingerprint: str
    units: tuple[str, str] = ("KN", "M")
    coordinates: str = "discrete"                        # "continuous" | "discrete"
    candidate_positions: tuple[tuple[float, float], ...] = ()
    stages: tuple[StageInfo, ...] = ()
    support_groups: tuple[str, ...] = ()
    monitored_groups: tuple[str, ...] = ()
    simplifications: tuple[str, ...] = ()
    fidelity: Mapping[str, float] = field(default_factory=dict)
    est_eval_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.coordinates not in ("continuous", "discrete"):
            raise ContractError(f"coordinates 只能是 continuous/discrete，收到 {self.coordinates!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_fingerprint": self.model_fingerprint,
            "units": list(self.units),
            "coordinates": self.coordinates,
            "candidate_positions": [list(p) for p in self.candidate_positions],
            "stages": [{"name": s.name, "index": s.index, "kind": s.kind} for s in self.stages],
            "support_groups": list(self.support_groups),
            "monitored_groups": list(self.monitored_groups),
            "simplifications": list(self.simplifications),
            "fidelity": dict(self.fidelity),
            "est_eval_seconds": self.est_eval_seconds,
        }


# --------------------------------------------------------------------------
# 服务协议
# --------------------------------------------------------------------------
class Evaluator(Protocol):
    """A 侧实现、B 侧使用。语义约定见 docs/接口契约.md 第 4 节。"""

    def capabilities(self) -> ModelCapabilities: ...

    def evaluate(self, layout: Layout, *, timeout_s: float = 900.0) -> EvalResult: ...

    def evaluate_many(
        self,
        layouts: Sequence[Layout],
        *,
        timeout_s: float = 900.0,
        on_progress: Callable[[int, int, EvalResult], None] | None = None,
    ) -> list[EvalResult]: ...

    def close(self) -> None: ...


# --------------------------------------------------------------------------
# 便捷校验
# --------------------------------------------------------------------------
def validate_result(result: EvalResult) -> None:
    """B 侧收到结果后自检；不合法直接抛 ContractError（这是 A 的 bug）。

    版本只比主号：minor 新增字段向后兼容，历史结果文件仍可解析。
    """
    if str(result.contract_version).split(".")[0] != CONTRACT_VERSION.split(".")[0]:
        raise ContractError(
            f"契约主版本不一致：收到 {result.contract_version}，期望 {CONTRACT_VERSION}"
        )
    if result.status is Status.OK:
        for key, metric in result.metrics.items():
            if key not in METRIC_SPEC:
                raise ContractError(f"未登记的指标键 {key!r}")
            if metric.unit != METRIC_SPEC[key]["unit"]:
                raise ContractError(
                    f"{key} 单位错：收到 {metric.unit}，期望 {METRIC_SPEC[key]['unit']}"
                )
