# -*- coding: utf-8 -*-
"""A/B 之间的 JSON 收发层：MIDAS_JSON_API_Spec_v1.1。

数据流（字段、单位、错误码以 docs/MIDAS_JSON_API_Spec_v1.1.md 为准）：

    B ── AnalysisRequest（一个 task_id + 多个候选方案 cases）──▶ A
    A ── AnalysisResponse（按 case_id 回填六项应力指标）──▶ B

本模块负责两类报文的构造、校验与文件读写，不跑模型、不做优化。
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from .contracts import (
    DEFAULT_PIER_TYPE,
    ERROR_CODES,
    METRIC_SPEC,
    PIER_TYPES,
    REQUIRED_METRICS,
    SCHEMA_VERSION,
    STATUS_ERROR,
    STRESS_UNIT,
    TASK_STATUSES,
    TASK_STATUS_COMPLETED,
    TASK_STATUS_FAILED,
    TASK_STATUS_PARTIAL,
    EvalResult,
    Layout,
    MetricValue,
    Pier,
    Status,
)

MESSAGE_REQUEST = "AnalysisRequest"
MESSAGE_RESPONSE = "AnalysisResponse"
CASE_STATUSES = ("success", "failed")
PROGRESS_CASE_STATUSES = ("queued", "running", "success", "failed")


class ExchangeError(ValueError):
    """报文不合法（不是评价失败）。code 对应 Spec 第 7 节的错误码。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


# --------------------------------------------------------------------------
# 通用小工具
# --------------------------------------------------------------------------
def now_iso() -> str:
    """带时区偏移的 ISO 8601 时间字符串。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _number(value: Any, where: str, code: str = "INVALID_COORDINATE") -> float:
    if not _is_number(value):
        raise ExchangeError(code, f"{where} 必须是有限数字，收到 {value!r}")
    return float(value)


def _non_empty_str(value: Any, where: str, code: str = "INVALID_JSON") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ExchangeError(code, f"{where} 必须是非空字符串，收到 {value!r}")
    return value.strip()


def _require(mapping: Mapping[str, Any], key: str, where: str) -> Any:
    if not isinstance(mapping, Mapping):
        raise ExchangeError("INVALID_JSON", f"{where} 必须是 JSON 对象")
    if key not in mapping:
        raise ExchangeError("INVALID_JSON", f"{where} 缺少字段 {key!r}")
    return mapping[key]


def _check_envelope(data: Any, expected_message: str) -> None:
    if not isinstance(data, Mapping):
        raise ExchangeError("INVALID_JSON", "报文必须是 JSON 对象")
    version = data.get("schema_version")
    if version != SCHEMA_VERSION:
        raise ExchangeError(
            "INVALID_SCHEMA_VERSION",
            f"协议版本不受支持：收到 {version!r}，期望 {SCHEMA_VERSION!r}",
        )
    if data.get("message_type") != expected_message:
        raise ExchangeError(
            "INVALID_JSON",
            f"message_type 应为 {expected_message}，收到 {data.get('message_type')!r}",
        )


def _normalize_direction(direction: Any) -> dict[str, float]:
    if direction is None:
        return {"x": 1.0, "y": 0.0}
    if isinstance(direction, Mapping):
        if "x" not in direction or "y" not in direction:
            raise ExchangeError("INVALID_JSON", "launch_direction 需要 x 和 y")
        x = _number(direction["x"], "launch_direction.x", "INVALID_JSON")
        y = _number(direction["y"], "launch_direction.y", "INVALID_JSON")
    elif isinstance(direction, (list, tuple)) and len(direction) == 2:
        x = _number(direction[0], "launch_direction[0]", "INVALID_JSON")
        y = _number(direction[1], "launch_direction[1]", "INVALID_JSON")
    else:
        raise ExchangeError("INVALID_JSON", "launch_direction 需要 {x, y} 或 [x, y]")
    norm = math.hypot(x, y)
    if norm <= 1e-12:
        raise ExchangeError("INVALID_JSON", "顶推方向向量不能为零向量")
    return {"x": x / norm, "y": y / norm}


def _validate_error_object(error: Any, where: str) -> dict[str, Any]:
    if not isinstance(error, Mapping):
        raise ExchangeError("INVALID_JSON", f"{where} 必须是对象")
    code = error.get("code")
    if not isinstance(code, str) or not code.strip():
        raise ExchangeError("INVALID_JSON", f"{where}.code 必须是非空字符串")
    message = error.get("message", "")
    if not isinstance(message, str):
        raise ExchangeError("INVALID_JSON", f"{where}.message 必须是字符串")
    recoverable = error.get("recoverable", False)
    if not isinstance(recoverable, bool):
        raise ExchangeError("INVALID_JSON", f"{where}.recoverable 必须是布尔值")
    detail = error.get("detail")
    if detail is not None and not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False, default=str)
    return {"code": code.strip(), "message": message, "detail": detail, "recoverable": recoverable}


# --------------------------------------------------------------------------
# 报文装载与文件读写
# --------------------------------------------------------------------------
def _load(payload: Any) -> Any:
    """接受 dict、JSON 字符串或文件路径（str / Path）。"""
    if isinstance(payload, Mapping):
        return payload
    if isinstance(payload, Path):
        return read_json(payload)
    if isinstance(payload, str):
        text = payload.strip()
        if text.startswith("{"):
            try:
                return json.loads(text)
            except json.JSONDecodeError as exc:
                raise ExchangeError("INVALID_JSON", f"JSON 解析失败：{exc}") from exc
        path = Path(payload)
        if path.is_file():
            return read_json(path)
        raise ExchangeError("INVALID_JSON", f"无法识别的载荷：{payload[:60]!r}")
    raise ExchangeError("INVALID_JSON", f"不支持的载荷类型：{type(payload).__name__}")


def write_json(path: str | Path, payload: Any) -> Path:
    """先写临时文件再替换，避免进程中断留下半截文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    handle = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=str(target.parent),
        prefix=target.name + ".", suffix=".tmp", delete=False,
    )
    try:
        with handle as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(handle.name, target)
    except BaseException:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise
    return target


def read_json(path: str | Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ExchangeError("INVALID_JSON", f"{path} 不是合法 JSON：{exc}") from exc


def request_filename(task_id: str) -> str:
    """Spec 第 12 节的本地文件命名建议。"""
    return f"AnalysisRequest_{task_id}.json"


def response_filename(task_id: str) -> str:
    return f"AnalysisResponse_{task_id}.json"


def progress_filename(task_id: str) -> str:
    """B 侧监控扫描的可选进度边车文件名。"""
    return f"AnalysisResponse_{task_id}.progress.json"


def metric_trace_filename(task_id: str) -> str:
    """MetricTrace v1.0 旁路轨迹文件名（与主响应同目录）。"""
    return f"MetricTrace_{task_id}.jsonl"


def build_progress_payload(
    task_id: str,
    cases: Sequence[Mapping[str, Any]],
    *,
    updated_at: str | None = None,
) -> dict[str, Any]:
    """按 A_SIDE_DATA_WRITE_REQUIREMENTS 构造进度边车载荷。"""
    task_id = _non_empty_str(task_id, "task_id", "INVALID_TASK_ID")
    if not isinstance(cases, Sequence) or isinstance(cases, (str, bytes)):
        raise ExchangeError("INVALID_JSON", "progress cases 必须是数组")

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(cases, start=1):
        if not isinstance(raw, Mapping):
            raise ExchangeError("INVALID_JSON", f"progress cases[{index}] 必须是对象")
        case_id = _non_empty_str(
            raw.get("case_id"), f"progress cases[{index}].case_id"
        )
        if case_id in seen:
            raise ExchangeError("DUPLICATE_CASE_ID", f"进度中重复的 case_id：{case_id}")
        seen.add(case_id)
        status = raw.get("status")
        if status not in PROGRESS_CASE_STATUSES:
            raise ExchangeError(
                "INVALID_JSON",
                f"progress status 只能是 {'/'.join(PROGRESS_CASE_STATUSES)}，收到 {status!r}",
            )
        elapsed = raw.get("elapsed_s", 0.0)
        if not _is_number(elapsed) or float(elapsed) < 0:
            raise ExchangeError(
                "INVALID_JSON",
                f"progress cases[{index}].elapsed_s 必须是非负有限数字",
            )
        items.append({
            "case_id": case_id,
            "status": status,
            "elapsed_s": round(float(elapsed), 3),
        })

    return {
        "task_id": task_id,
        "updated_at": updated_at or now_iso(),
        "cases": items,
    }


# --------------------------------------------------------------------------
# B → A：AnalysisRequest
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class CaseRequest:
    case_id: str
    piers: tuple[Pier, ...]
    generation: int | None = None
    individual_id: int | None = None


@dataclass(frozen=True)
class ParsedRequest:
    task_id: str
    project_id: str
    cases: tuple[CaseRequest, ...]
    midas_model_version: str
    coordinate_system: str
    launch_direction: tuple[float, float]
    created_at: str | None = None

    def layout_of(self, case: CaseRequest) -> Layout:
        return Layout(piers=case.piers)


def _normalize_pier_type(value: Any, where: str) -> str:
    """校验墩位类型：缺省为 temporary，非法取值报 INVALID_PIER_TYPE。"""
    if value is None:
        return DEFAULT_PIER_TYPE
    if not isinstance(value, str) or value not in PIER_TYPES:
        raise ExchangeError(
            "INVALID_PIER_TYPE",
            f"{where} 只能是 {'/'.join(PIER_TYPES)}，收到 {value!r}",
        )
    return value


def _normalize_piers(piers: Any) -> list[dict[str, Any]]:
    if not isinstance(piers, (list, tuple)) or not piers:
        raise ExchangeError("EMPTY_PIERS", "piers 至少包含 1 根支墩")
    out: list[dict[str, Any]] = []
    for index, pier in enumerate(piers, start=1):
        if isinstance(pier, Mapping):
            if "x" not in pier or "y" not in pier:
                raise ExchangeError("INVALID_COORDINATE", f"piers[{index}] 缺少 x 或 y")
            item: dict[str, Any] = {
                "pier_id": str(pier.get("pier_id") or f"P{index:02d}"),
                "x": _number(pier["x"], f"piers[{index}].x"),
                "y": _number(pier["y"], f"piers[{index}].y"),
                # 显式写 pier_type；缺省也落 temporary，保证 v1.1 报文自带类型标记。
                "pier_type": _normalize_pier_type(pier.get("pier_type"), f"piers[{index}].pier_type"),
            }
            for key in ("grid_row", "grid_col"):
                if pier.get(key) is not None:
                    if isinstance(pier[key], bool) or not isinstance(pier[key], int):
                        raise ExchangeError("INVALID_JSON", f"piers[{index}].{key} 必须是整数")
                    item[key] = pier[key]
            if pier.get("section_id") is not None:
                item["section_id"] = str(pier["section_id"])
        elif isinstance(pier, (list, tuple)):
            if len(pier) < 2:
                raise ExchangeError("INVALID_COORDINATE", f"piers[{index}] 至少包含 x, y 两个值")
            item = {
                "pier_id": f"P{index:02d}",
                "x": _number(pier[0], f"piers[{index}][0]"),
                "y": _number(pier[1], f"piers[{index}][1]"),
                "pier_type": DEFAULT_PIER_TYPE,
            }
            if len(pier) >= 3 and pier[2] is not None:
                item["section_id"] = str(pier[2])
            if len(pier) >= 4:
                item["pier_type"] = _normalize_pier_type(pier[3], f"piers[{index}][3]")
        else:
            raise ExchangeError("INVALID_COORDINATE", f"piers[{index}] 格式无法识别")
        out.append(item)
    return out


def build_analysis_request(
    task_id: str,
    project_id: str,
    cases: Any,
    *,
    midas_model_version: str = "MIDAS_V1.0",
    coordinate_system: str = "PROJECT_XY",
    launch_direction: Any = (1.0, 0.0),
    analysis_scope: str = "full_launch_process",
    created_at: str | None = None,
) -> dict[str, Any]:
    """构造 B → A 的 AnalysisRequest。

    cases 的每一项形如 {"case_id": "...", "piers": [{"x":..,"y":..,"section_id":..,
    "pier_type":..}, ...]}，piers 也可写成 (x, y)、(x, y, section_id) 或
    (x, y, section_id, pier_type)；pier_type 缺省 temporary；generation / individual_id 可选。
    """
    task_id = _non_empty_str(task_id, "task_id", "INVALID_TASK_ID")
    project_id = _non_empty_str(project_id, "project_id")
    if not isinstance(cases, (list, tuple)) or not cases:
        raise ExchangeError("INVALID_JSON", "cases 至少包含 1 个方案")

    normalized_cases: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw_case in cases:
        if not isinstance(raw_case, Mapping):
            raise ExchangeError("INVALID_JSON", "cases 的每一项必须是对象")
        case_id = _non_empty_str(raw_case.get("case_id"), "case_id")
        if case_id in seen:
            raise ExchangeError("DUPLICATE_CASE_ID", f"重复的 case_id：{case_id}")
        seen.add(case_id)
        item: dict[str, Any] = {
            "case_id": case_id,
            "piers": _normalize_piers(raw_case.get("piers")),
        }
        for key in ("generation", "individual_id"):
            if raw_case.get(key) is not None:
                if isinstance(raw_case[key], bool) or not isinstance(raw_case[key], int):
                    raise ExchangeError("INVALID_JSON", f"{key} 必须是整数")
                item[key] = raw_case[key]
        normalized_cases.append(item)

    return {
        "schema_version": SCHEMA_VERSION,
        "message_type": MESSAGE_REQUEST,
        "task_id": task_id,
        "project_id": project_id,
        "sender": "B",
        "receiver": "A",
        "created_at": created_at or now_iso(),
        "units": {"coordinate": "m", "stress": STRESS_UNIT},
        "coordinate_system": str(coordinate_system),
        "model_config": {
            "midas_model_version": str(midas_model_version),
            "analysis_scope": str(analysis_scope),
            "launch_direction": _normalize_direction(launch_direction),
        },
        "result_definition": {"stress_value": "max_absolute_over_all_stages"},
        "cases": normalized_cases,
    }


def parse_analysis_request(payload: Any) -> ParsedRequest:
    """校验并解析 B → A 的 AnalysisRequest。"""
    data = _load(payload)
    _check_envelope(data, MESSAGE_REQUEST)

    task_id = _non_empty_str(data.get("task_id"), "task_id", "INVALID_TASK_ID")
    project_id = _non_empty_str(data.get("project_id"), "project_id")
    if data.get("sender") not in (None, "B"):
        raise ExchangeError("INVALID_JSON", f"sender 应为 B，收到 {data.get('sender')!r}")
    if data.get("receiver") not in (None, "A"):
        raise ExchangeError("INVALID_JSON", f"receiver 应为 A，收到 {data.get('receiver')!r}")

    units = _require(data, "units", "请求")
    if not isinstance(units, Mapping):
        raise ExchangeError("INVALID_JSON", "units 必须是对象")
    if units.get("coordinate") not in (None, "m"):
        raise ExchangeError("INVALID_JSON", f"坐标单位只能是 m，收到 {units.get('coordinate')!r}")
    if units.get("stress") not in (None, STRESS_UNIT):
        raise ExchangeError("INVALID_JSON", f"应力单位只能是 {STRESS_UNIT}，收到 {units.get('stress')!r}")

    model_config = _require(data, "model_config", "请求")
    if not isinstance(model_config, Mapping):
        raise ExchangeError("INVALID_JSON", "model_config 必须是对象")
    midas_model_version = _non_empty_str(
        model_config.get("midas_model_version"), "model_config.midas_model_version"
    )
    direction = _normalize_direction(model_config.get("launch_direction"))

    result_definition = data.get("result_definition")
    if result_definition is not None:
        if not isinstance(result_definition, Mapping):
            raise ExchangeError("INVALID_JSON", "result_definition 必须是对象")
        stress_value = result_definition.get("stress_value")
        if stress_value not in (None, "max_absolute_over_all_stages"):
            raise ExchangeError("INVALID_JSON", f"不支持的 result_definition.stress_value：{stress_value!r}")

    raw_cases = _require(data, "cases", "请求")
    if not isinstance(raw_cases, (list, tuple)) or not raw_cases:
        raise ExchangeError("INVALID_JSON", "cases 至少包含 1 个方案")

    cases: list[CaseRequest] = []
    seen: set[str] = set()
    for raw_case in raw_cases:
        if not isinstance(raw_case, Mapping):
            raise ExchangeError("INVALID_JSON", "cases 的每一项必须是对象")
        case_id = _non_empty_str(raw_case.get("case_id"), "case_id")
        if case_id in seen:
            raise ExchangeError("DUPLICATE_CASE_ID", f"重复的 case_id：{case_id}")
        seen.add(case_id)

        raw_piers = raw_case.get("piers")
        if not isinstance(raw_piers, (list, tuple)) or not raw_piers:
            raise ExchangeError("EMPTY_PIERS", f"方案 {case_id} 的 piers 为空")
        piers: list[Pier] = []
        for index, raw_pier in enumerate(raw_piers, start=1):
            if not isinstance(raw_pier, Mapping):
                raise ExchangeError("INVALID_COORDINATE", f"{case_id} 的 piers[{index}] 必须是对象")
            _non_empty_str(raw_pier.get("pier_id"), f"{case_id}.piers[{index}].pier_id")
            x = _number(raw_pier.get("x"), f"{case_id}.piers[{index}].x")
            y = _number(raw_pier.get("y"), f"{case_id}.piers[{index}].y")
            section_id = raw_pier.get("section_id")
            pier_type = _normalize_pier_type(
                raw_pier.get("pier_type"), f"{case_id}.piers[{index}].pier_type"
            )
            pier_id = raw_pier.get("pier_id")
            piers.append(Pier(
                x=x, y=y,
                section_id=None if section_id is None else str(section_id),
                pier_type=pier_type,
                pier_id=None if pier_id is None else str(pier_id),
            ))

        generation = raw_case.get("generation")
        individual_id = raw_case.get("individual_id")
        for name, value in (("generation", generation), ("individual_id", individual_id)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise ExchangeError("INVALID_JSON", f"{case_id}.{name} 必须是整数")
        cases.append(CaseRequest(
            case_id=case_id,
            piers=tuple(piers),
            generation=generation,
            individual_id=individual_id,
        ))

    return ParsedRequest(
        task_id=task_id,
        project_id=project_id,
        cases=tuple(cases),
        midas_model_version=midas_model_version,
        coordinate_system=str(data.get("coordinate_system") or "PROJECT_XY"),
        launch_direction=(direction["x"], direction["y"]),
        created_at=data.get("created_at"),
    )


# --------------------------------------------------------------------------
# A → B：AnalysisResponse
# --------------------------------------------------------------------------
def mechanics_from_metrics(metrics: Mapping[str, MetricValue]) -> dict[str, Any]:
    """把扁平的六项指标转成 Spec 第 4/5 节的嵌套 mechanics 对象。"""
    mechanics: dict[str, Any] = {}
    for key, metric in metrics.items():
        if key not in METRIC_SPEC:
            raise ExchangeError("INVALID_JSON", f"未登记的指标键 {key!r}")
        leaf: dict[str, Any] = {"value": float(metric.value)}
        if metric.critical_stage is not None:
            leaf["critical_stage"] = int(metric.critical_stage)
        if metric.critical_section is not None:
            leaf["critical_section"] = str(metric.critical_section)
        node = mechanics
        parts = key.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = leaf
    return mechanics


def metrics_from_mechanics(mechanics: Mapping[str, Any]) -> dict[str, MetricValue]:
    """按 Spec 的六条路径读出六项指标；任一缺失或非数字直接报错。"""
    if not isinstance(mechanics, Mapping):
        raise ExchangeError("INVALID_JSON", "mechanics 必须是对象")
    metrics: dict[str, MetricValue] = {}
    for key in REQUIRED_METRICS:
        node: Any = mechanics
        parts = key.split(".")
        for part in parts[:-1]:
            node = node.get(part) if isinstance(node, Mapping) else None
            if not isinstance(node, Mapping):
                raise ExchangeError("INVALID_JSON", f"mechanics 缺少指标 {key}")
        leaf = node.get(parts[-1]) if isinstance(node, Mapping) else None
        if not isinstance(leaf, Mapping):
            raise ExchangeError("INVALID_JSON", f"mechanics 缺少指标 {key}")
        value = leaf.get("value")
        if not _is_number(value):
            raise ExchangeError("INVALID_JSON", f"{key}.value 不是有限数字：{value!r}")
        stage = leaf.get("critical_stage")
        if stage is not None and (isinstance(stage, bool) or not isinstance(stage, int)):
            raise ExchangeError("INVALID_JSON", f"{key}.critical_stage 必须是整数")
        section = leaf.get("critical_section")
        metrics[key] = MetricValue(
            value=float(value),
            critical_stage=stage,
            critical_section=None if section is None else str(section),
        )
    return metrics


def _analysis_info(result: EvalResult) -> dict[str, Any]:
    info: dict[str, Any] = {}
    if result.stage_count is not None:
        info["stage_count"] = int(result.stage_count)
    if result.model_rebuild_success is not None:
        info["model_rebuild_success"] = bool(result.model_rebuild_success)
    if result.solver:
        info["solver"] = str(result.solver)
    info["runtime_seconds"] = round(float(result.elapsed_s), 3)
    return info


def _error_from_result(result: EvalResult) -> dict[str, Any]:
    default_code, default_recoverable = STATUS_ERROR.get(result.status, ("UNKNOWN_ERROR", False))
    code = result.error_code or default_code
    message = str(
        result.diagnostics.get("reason")
        or result.diagnostics.get("message")
        or (result.status.value if hasattr(result.status, "value") else result.status)
    )
    extra = {k: v for k, v in result.diagnostics.items() if k not in ("reason", "message", "recoverable")}
    detail = json.dumps(extra, ensure_ascii=False, default=str) if extra else None
    recoverable = result.diagnostics.get("recoverable", default_recoverable)
    return {
        "code": code,
        "message": message,
        "detail": detail,
        "recoverable": bool(recoverable),
    }


def build_analysis_response(
    request: ParsedRequest | Mapping[str, Any],
    results: Mapping[str, EvalResult],
    *,
    created_at: str | None = None,
    error: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """把每个 case 的评价结果回填成 AnalysisResponse。

    results 以 case_id 为键；缺结果的 case 按 UNKNOWN_ERROR 记为失败。
    任务级失败传 error（含 code / message / detail / recoverable）。
    """
    parsed = request if isinstance(request, ParsedRequest) else parse_analysis_request(request)
    if not isinstance(results, Mapping):
        raise ExchangeError("INVALID_JSON", "results 必须是 {case_id: EvalResult} 映射")
    task_error = None if error is None else _validate_error_object(error, "error")

    out_results: list[dict[str, Any]] = []
    failed_ids: list[str] = []
    for case in parsed.cases:
        result = results.get(case.case_id)
        if result is None:
            result = EvalResult.failed(
                parsed.layout_of(case).layout_id(),
                Status.CANCELLED,
                error_code="UNKNOWN_ERROR",
                reason="A 侧没有返回该方案的结果",
                recoverable=True,
            )
        if not isinstance(result, EvalResult):
            raise ExchangeError("INVALID_JSON", f"{case.case_id} 的结果不是 EvalResult")

        item: dict[str, Any] = {
            "case_id": case.case_id,
            "status": "success" if result.ok else "failed",
            "mechanics": mechanics_from_metrics(result.metrics) if result.ok else None,
            "analysis_info": _analysis_info(result),
            "error": None if result.ok else _error_from_result(result),
        }
        if not result.ok:
            failed_ids.append(case.case_id)
        out_results.append(item)

    if task_error is not None or error is not None:
        task_status = TASK_STATUS_FAILED
    elif not failed_ids:
        task_status = TASK_STATUS_COMPLETED
    elif len(failed_ids) < len(out_results):
        task_status = TASK_STATUS_PARTIAL
    else:
        task_status = TASK_STATUS_FAILED

    return {
        "schema_version": SCHEMA_VERSION,
        "message_type": MESSAGE_RESPONSE,
        "task_id": parsed.task_id,
        "project_id": parsed.project_id,
        "sender": "A",
        "receiver": "B",
        "created_at": created_at or now_iso(),
        "status": task_status,
        "units": {"stress": STRESS_UNIT},
        "error": task_error,
        "results": out_results,
        "failed_case_ids": failed_ids,
    }


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    status: str
    metrics: Mapping[str, MetricValue]
    error: Mapping[str, Any] | None = None
    analysis_info: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ParsedResponse:
    task_id: str
    project_id: str
    status: str
    results: tuple[CaseResult, ...]
    failed_case_ids: tuple[str, ...]
    error: Mapping[str, Any] | None = None
    created_at: str | None = None

    def by_case_id(self) -> dict[str, CaseResult]:
        return {item.case_id: item for item in self.results}


def parse_analysis_response(payload: Any) -> ParsedResponse:
    """校验并解析 A → B 的 AnalysisResponse。"""
    data = _load(payload)
    _check_envelope(data, MESSAGE_RESPONSE)

    task_id = _non_empty_str(data.get("task_id"), "task_id")
    project_id = _non_empty_str(data.get("project_id"), "project_id")
    if data.get("sender") not in (None, "A"):
        raise ExchangeError("INVALID_JSON", f"sender 应为 A，收到 {data.get('sender')!r}")
    if data.get("receiver") not in (None, "B"):
        raise ExchangeError("INVALID_JSON", f"receiver 应为 B，收到 {data.get('receiver')!r}")

    status = data.get("status")
    if status not in TASK_STATUSES:
        raise ExchangeError("INVALID_JSON", f"status 只能是 {'/'.join(TASK_STATUSES)}，收到 {status!r}")

    units = _require(data, "units", "响应")
    if not isinstance(units, Mapping) or units.get("stress") != STRESS_UNIT:
        raise ExchangeError("INVALID_JSON", f"units.stress 必须是 {STRESS_UNIT}")

    raw_error = data.get("error")
    task_error = None if raw_error is None else _validate_error_object(raw_error, "error")

    raw_results = _require(data, "results", "响应")
    if not isinstance(raw_results, (list, tuple)):
        raise ExchangeError("INVALID_JSON", "results 必须是数组")

    results: list[CaseResult] = []
    seen: set[str] = set()
    for raw in raw_results:
        if not isinstance(raw, Mapping):
            raise ExchangeError("INVALID_JSON", "results 的每一项必须是对象")
        case_id = _non_empty_str(raw.get("case_id"), "results[].case_id")
        if case_id in seen:
            raise ExchangeError("DUPLICATE_CASE_ID", f"响应里重复的 case_id：{case_id}")
        seen.add(case_id)
        case_status = raw.get("status")
        if case_status not in CASE_STATUSES:
            raise ExchangeError("INVALID_JSON", f"单个方案状态只能是 success/failed，收到 {case_status!r}")
        analysis_info = raw.get("analysis_info")
        if analysis_info is not None and not isinstance(analysis_info, Mapping):
            raise ExchangeError("INVALID_JSON", f"{case_id}.analysis_info 必须是对象")
        if case_status == "success":
            mechanics = raw.get("mechanics")
            if mechanics is None:
                raise ExchangeError("INVALID_JSON", f"{case_id} 状态为 success 但 mechanics 为空")
            metrics = metrics_from_mechanics(mechanics)
            item_error = None
        else:
            if raw.get("mechanics") is not None:
                raise ExchangeError("INVALID_JSON", f"{case_id} 状态为 failed 但 mechanics 非空")
            item_error = _validate_error_object(raw.get("error"), f"{case_id}.error")
            metrics = {}
        results.append(CaseResult(
            case_id=case_id,
            status=case_status,
            metrics=metrics,
            error=item_error,
            analysis_info=dict(analysis_info) if analysis_info is not None else None,
        ))

    raw_failed = _require(data, "failed_case_ids", "响应")
    if not isinstance(raw_failed, (list, tuple)) or any(not isinstance(x, str) for x in raw_failed):
        raise ExchangeError("INVALID_JSON", "failed_case_ids 必须是字符串数组")

    return ParsedResponse(
        task_id=task_id,
        project_id=project_id,
        status=status,
        results=tuple(results),
        failed_case_ids=tuple(raw_failed),
        error=task_error,
        created_at=data.get("created_at"),
    )


def results_by_case_id(payload: Any) -> dict[str, CaseResult]:
    """按 case_id 建索引，B 侧取结果用（Spec 第 9 节：不按数组顺序匹配）。"""
    return parse_analysis_response(payload).by_case_id()
