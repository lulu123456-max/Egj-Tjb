# -*- coding: utf-8 -*-
"""A/B 之间唯一契约：MIDAS_JSON_API_Spec_v1.1。

对外 JSON 的字段、单位、六项应力指标与错误码，以
docs/MIDAS_JSON_API_Spec_v1.1.md 为准；本模块只放：

1. 指标表与错误码（与 Spec 一一对应）；
2. A 侧内部对象（Layout / EvalResult 等）；
3. 内部评价状态 Status，以及它到对外 error.code 的翻译表。

原则：只用标准库，不 import 任何业务模块；不写算法、不碰网络。
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Protocol, Sequence

SCHEMA_VERSION = "1.1"
STRESS_UNIT = "MPa"

#: 墩位类型（Spec v1.1，piers[] 可选字段）。缺省 temporary 向后兼容 v1.0 写法。
PIER_TYPES: tuple[str, ...] = ("temporary", "permanent")
DEFAULT_PIER_TYPE = "temporary"

#: 六项力学指标（Spec 第 5 节）。键名 = JSON 路径去掉 mechanics. 与 .value，
#: 对外嵌套对象由 exchange.mechanics_from_metrics 生成。
METRIC_SPEC: dict[str, dict[str, str]] = {
    "guide_beam.combined_stress_max_abs_mpa": {
        "name": "导梁组合应力", "component": "导梁", "kind": "combined",
    },
    "guide_beam.shear_stress_max_abs_mpa": {
        "name": "导梁剪应力", "component": "导梁", "kind": "shear",
    },
    "main_girder.main_arch.combined_stress_max_abs_mpa": {
        "name": "主拱组合应力", "component": "主拱", "kind": "combined",
    },
    "main_girder.main_arch.shear_stress_max_abs_mpa": {
        "name": "主拱剪应力", "component": "主拱", "kind": "shear",
    },
    "main_girder.tie_beam.combined_stress_max_abs_mpa": {
        "name": "系梁组合应力", "component": "系梁", "kind": "combined",
    },
    "main_girder.tie_beam.shear_stress_max_abs_mpa": {
        "name": "系梁剪应力", "component": "系梁", "kind": "shear",
    },
}

REQUIRED_METRICS: tuple[str, ...] = tuple(METRIC_SPEC)

#: 错误码（Spec 第 7 节）。
ERROR_CODES: dict[str, str] = {
    "INVALID_JSON": "JSON 格式错误",
    "INVALID_SCHEMA_VERSION": "协议版本不支持",
    "INVALID_TASK_ID": "任务编号缺失或重复",
    "DUPLICATE_CASE_ID": "同一任务中存在重复 case_id",
    "INVALID_COORDINATE": "坐标字段缺失、非数值或超出合理范围",
    "INVALID_PIER_TYPE": "墩位类型非法（只能是 temporary 或 permanent）",
    "EMPTY_PIERS": "支墩数组为空",
    "MODEL_REBUILD_FAILED": "MIDAS 模型重构失败",
    "LOAD_CASE_MISSING": "顶推分析工况缺失",
    "SOLVER_FAILED": "MIDAS 求解失败",
    "RESULT_EXTRACT_FAILED": "力学结果提取失败",
    "UNKNOWN_ERROR": "其他未分类错误",
}


class ContractError(ValueError):
    """契约被误用（例如指标缺项）。不是评价失败，不该被吞掉。"""


# --------------------------------------------------------------------------
# 内部评价状态（A 侧用）→ 对外 error.code 的翻译表
# --------------------------------------------------------------------------
class Status(str, Enum):
    """A 侧内部的评价结果状态。对外只翻译成 success / failed + error.code。"""

    OK = "ok"
    INVALID_GEOMETRY = "invalid_geometry"        # 落禁区/间距不足/零支墩：B 的责任
    UNSUPPORTED_LAYOUT = "unsupported_layout"    # 离散模型表达不了该坐标：A 的责任
    MODEL_NOT_READY = "model_not_ready"          # 未连接/模型未打开
    FEA_FAILED = "fea_failed"                    # 不收敛/求解报错
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


#: Status → (error.code, recoverable)。结果自带 error_code 时优先用结果里的。
STATUS_ERROR: dict[Status, tuple[str, bool]] = {
    Status.INVALID_GEOMETRY: ("INVALID_COORDINATE", False),
    Status.UNSUPPORTED_LAYOUT: ("INVALID_COORDINATE", False),
    Status.MODEL_NOT_READY: ("MODEL_REBUILD_FAILED", True),
    Status.FEA_FAILED: ("SOLVER_FAILED", False),
    Status.TIMEOUT: ("SOLVER_FAILED", True),
    Status.CANCELLED: ("UNKNOWN_ERROR", True),
}

TASK_STATUS_COMPLETED = "completed"
TASK_STATUS_PARTIAL = "partial_completed"
TASK_STATUS_FAILED = "failed"
TASK_STATUSES = (TASK_STATUS_COMPLETED, TASK_STATUS_PARTIAL, TASK_STATUS_FAILED)


# --------------------------------------------------------------------------
# 输入：一个候选布局
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Pier:
    """一根支墩。x/y 为工程平面坐标（m）；section_id 为截面规格编号，可不传。

    pier_type 为 Spec v1.1 的可选墩位类型：temporary（临时墩，缺省）或
    permanent（永久墩）。缺省值保证 v1.0 写法（不传该字段）语义不变。
    """

    x: float
    y: float
    section_id: str | None = None
    pier_type: str = DEFAULT_PIER_TYPE
    #: MetricTrace 旁路契约要求的原始墩号（请求 piers[].pier_id）。
    #: 只用于轨迹输出，不参与 layout_id（缓存仍按几何 + 类型）。
    pier_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("x", "y"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise ContractError(f"支墩坐标 {name} 必须是有限数字，收到 {value!r}")
        object.__setattr__(self, "x", float(self.x))
        object.__setattr__(self, "y", float(self.y))
        if self.section_id is not None:
            object.__setattr__(self, "section_id", str(self.section_id))
        if self.pier_type not in PIER_TYPES:
            raise ContractError(
                f"墩位类型 pier_type 只能是 {'/'.join(PIER_TYPES)}，收到 {self.pier_type!r}"
            )
        if self.pier_id is not None:
            object.__setattr__(self, "pier_id", str(self.pier_id))


@dataclass(frozen=True)
class Layout:
    """一套完整布置方案。piers 按推进方向有序，可为空（零支墩基线）。"""

    piers: tuple[Pier, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "piers", tuple(self.piers))

    def layout_id(self) -> str:
        """内部缓存键：坐标取整到 mm、按 (x,y,section_id,pier_type) 排序，与录入顺序无关。

        纳入 pier_type 是为了避免同坐标的 temporary/permanent 墩撞缓存、返回错误结果。
        它只用于 A 侧本地缓存，不出现在对外 JSON 里；两侧匹配以 case_id 为准。
        """
        items = sorted(
            (round(p.x, 3), round(p.y, 3), p.section_id or "", p.pier_type)
            for p in self.piers
        )
        payload = json.dumps(items, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------
# 输出：一次评价
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class MetricValue:
    """一个应力指标。value 为全过程最大绝对值（MPa）；阶段/单元可缺省。"""

    value: float
    critical_stage: int | None = None
    critical_section: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
            raise ContractError(f"指标值必须是数字，收到 {type(self.value).__name__}")
        if not math.isfinite(float(self.value)):
            raise ContractError(f"指标值必须是有限数字，收到 {self.value!r}")
        object.__setattr__(self, "value", float(self.value))
        if self.critical_stage is not None and not isinstance(self.critical_stage, int):
            raise ContractError(f"critical_stage 必须是整数，收到 {self.critical_stage!r}")
        if self.critical_section is not None:
            object.__setattr__(self, "critical_section", str(self.critical_section))


@dataclass(frozen=True)
class EvalResult:
    layout_id: str
    status: Status
    metrics: Mapping[str, MetricValue] = field(default_factory=dict)
    elapsed_s: float = 0.0
    cached: bool = False
    diagnostics: Mapping[str, Any] = field(default_factory=dict)
    #: 对外 error.code；为空时按 STATUS_ERROR 翻译。
    error_code: str | None = None
    #: 以下三项写进 AnalysisResponse.results[].analysis_info，可缺省。
    stage_count: int | None = None
    model_rebuild_success: bool | None = None
    solver: str | None = None
    #: 逐事件六项指标轨迹行（MetricTrace v1.0）；仅内存/检查点使用，
    #: 不进入 AnalysisResponse。失败或无法生成时为 None。
    metric_trace: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.status is Status.OK:
            missing = [key for key in REQUIRED_METRICS if key not in self.metrics]
            if missing:
                raise ContractError(f"status=ok 但缺少指标：{missing}")

    @property
    def ok(self) -> bool:
        return self.status is Status.OK

    def to_dict(self) -> dict[str, Any]:
        """内部缓存用（不是对外 JSON 格式）。"""
        return {
            "layout_id": self.layout_id,
            "status": self.status.value,
            "metrics": {
                key: {
                    "value": m.value,
                    "critical_stage": m.critical_stage,
                    "critical_section": m.critical_section,
                }
                for key, m in self.metrics.items()
            },
            "elapsed_s": self.elapsed_s,
            "cached": self.cached,
            "diagnostics": dict(self.diagnostics),
            "error_code": self.error_code,
            "stage_count": self.stage_count,
            "model_rebuild_success": self.model_rebuild_success,
            "solver": self.solver,
            "metric_trace": (
                dict(self.metric_trace) if self.metric_trace is not None else None
            ),
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], *, layout_id: str, cached: bool = True) -> "EvalResult":
        metrics = {
            key: MetricValue(
                value=item["value"],
                critical_stage=item.get("critical_stage"),
                critical_section=item.get("critical_section"),
            )
            for key, item in (raw.get("metrics") or {}).items()
        }
        return cls(
            layout_id=layout_id,
            status=Status(raw["status"]),
            metrics=metrics,
            elapsed_s=float(raw.get("elapsed_s", 0.0)),
            cached=cached,
            diagnostics=dict(raw.get("diagnostics") or {}),
            error_code=raw.get("error_code"),
            stage_count=raw.get("stage_count"),
            model_rebuild_success=raw.get("model_rebuild_success"),
            solver=raw.get("solver"),
            metric_trace=raw.get("metric_trace"),
        )

    @classmethod
    def failed(cls, layout_id: str, status: Status, *, elapsed_s: float = 0.0,
               error_code: str | None = None, **diagnostics: Any) -> "EvalResult":
        return cls(layout_id=layout_id, status=status, metrics={}, elapsed_s=elapsed_s,
                   error_code=error_code, diagnostics=diagnostics)


# --------------------------------------------------------------------------
# 模型能力清单：A 体检后用，B 据此选编码器（内部用，不在 v1.0 JSON 里）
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
# 服务协议（内部用）
# --------------------------------------------------------------------------
class Evaluator(Protocol):
    """A 侧实现、B 侧使用。"""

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
    """A 侧产出结果后自检；不合法直接抛 ContractError（这是 A 的 bug）。"""
    if result.status is Status.OK:
        missing = [key for key in REQUIRED_METRICS if key not in result.metrics]
        if missing:
            raise ContractError(f"status=ok 但缺少指标：{missing}")
        for key, metric in result.metrics.items():
            if key not in METRIC_SPEC:
                raise ContractError(f"未登记的指标键 {key!r}")
            if not isinstance(metric, MetricValue):
                raise ContractError(f"指标 {key} 不是 MetricValue")
