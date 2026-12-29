# -*- coding: utf-8 -*-
"""逐事件六项指标旁路轨迹（MetricTrace v1.0）。

契约：``docs/MetricTrace_JSON_Contract_v1.0.md``
A 侧对接要求：``docs/A_SIDE_METRIC_TRACE_REQUIREMENTS.md``

本模块只把已经算出的数据整理成轨迹行并追加写文件，不碰网络、不调用
MIDAS。口径要点：

- 事件只有 ``on``（梁体上墩）/ ``off``（梁体脱离），一个墩最多各一条；
- 每根墩的事件取**事件发生完成后**的 after 工况；同距离同时上/脱离时
  只有一个合并 after 工况（``顶推d-上墩+脱离``），同距离各墩事件共用；
- 事件按 ``distance`` 升序、同距离按 ``pier_no`` 升序；``pier_no`` 按请求
  全部墩的 x → y → pier_id 排序后的 1 基序号；
- ``envelope`` 只统计事件 after 工况，与主响应的“全过程最大绝对值”不是
  同一口径，不做相等校验（仅当 envelope > 主响应 + 0.001 时记日志）。
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

TRACE_VERSION = "1.0"
TRACE_UNITS = {"distance": "m", "stress": "MPa"}

#: (B 端 fitness_config 的 key, A 侧内部 metrics 的 key)
TRACE_METRIC_KEYS: tuple[tuple[str, str], ...] = (
    ("guide_combined", "guide_beam.combined_stress_max_abs_mpa"),
    ("guide_shear", "guide_beam.shear_stress_max_abs_mpa"),
    ("arch_combined", "main_girder.main_arch.combined_stress_max_abs_mpa"),
    ("arch_shear", "main_girder.main_arch.shear_stress_max_abs_mpa"),
    ("tie_combined", "main_girder.tie_beam.combined_stress_max_abs_mpa"),
    ("tie_shear", "main_girder.tie_beam.shear_stress_max_abs_mpa"),
)


class MetricTraceError(ValueError):
    """轨迹数据不完整或不符合契约（只影响旁路文件，不影响主响应）。"""


def _round3(value: Any) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise MetricTraceError(f"轨迹数值不是有限数字：{value!r}")
    return round(number, 3)


def _pier_id(pier: Any, index: int) -> str:
    raw = getattr(pier, "pier_id", None)
    if raw is None or not str(raw).strip():
        return f"P{index + 1:02d}"
    return str(raw)


def pier_numbers(case: Any) -> dict[int, int]:
    """按契约 §2 计算每个墩（按请求顺序下标）的 1 基 ``pier_no``。

    排序键：x 升序 → y 升序 → pier_id 升序；完全相同时按请求下标稳定排序。
    """
    piers = tuple(case.piers)
    order = sorted(
        range(len(piers)),
        key=lambda index: (
            float(piers[index].x),
            float(piers[index].y),
            _pier_id(piers[index], index),
            index,
        ),
    )
    return {index: rank for rank, index in enumerate(order, start=1)}


def trace_metadata_from_planning(planning: Any) -> dict[str, Any]:
    """从 M2/M3 的事件规划里提取轨迹所需的元数据（可存入分析标记）。

    返回 ``{"launch_end": float, "events": [{support_index, event, distance,
    stage_name}, ...]}``。``support_index`` 是请求 ``piers`` 数组下标；
    ``event`` 已转成契约的 ``on`` / ``off``；``stage_name`` 是该事件组对应
    的 after 工况名。
    """
    after_by_group: dict[int, str] = {}
    for stage in tuple(getattr(planning, "stages", ())):
        group_index = getattr(stage, "event_group_index", None)
        if group_index is None:
            continue
        if str(getattr(stage, "kind", "")).startswith("after"):
            after_by_group[int(group_index)] = str(stage.name)

    events: list[dict[str, Any]] = []
    for group_index, group in enumerate(tuple(getattr(planning, "events", ()))):
        stage_name = after_by_group.get(group_index)
        if stage_name is None:
            raise MetricTraceError(f"事件组 {group_index} 缺少 after 工况")
        for event in tuple(getattr(group, "events", ())):
            raw_kind = str(getattr(event, "kind", ""))
            if raw_kind == "up":
                kind = "on"
            elif raw_kind == "release":
                kind = "off"
            else:
                raise MetricTraceError(f"未知事件类型：{raw_kind!r}")
            events.append({
                "support_index": int(event.support_index),
                "event": kind,
                "distance": _round3(event.distance),
                "stage_name": stage_name,
            })
    return {
        "launch_end": _round3(getattr(planning, "launch_end")),
        "events": events,
    }


def _metric_number(item: Any) -> float | None:
    if item is None:
        return None
    raw = getattr(item, "value", item)
    if isinstance(raw, bool):
        return None
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, 3)


def _metrics_at_stage(
    stage_metrics: Mapping[str, Mapping[str, Any]],
    stage_name: str,
) -> dict[str, float | None]:
    block = stage_metrics.get(stage_name) or {}
    out: dict[str, float | None] = {}
    for b_key, internal_key in TRACE_METRIC_KEYS:
        out[b_key] = _metric_number(block.get(internal_key))
    return out


def build_trace_line(
    task_id: str,
    case: Any,
    trace_meta: Mapping[str, Any],
    stage_metrics: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any] | None:
    """构造一个成功 case 的 MetricTrace 行；没有关键事件时返回 None。

    ``stage_metrics``: ``{阶段名: {内部指标 key: MetricValue | 数值}}``。
    """
    raw_events = trace_meta.get("events")
    if not isinstance(raw_events, (list, tuple)):
        raise MetricTraceError("轨迹元数据缺少 events")
    if not raw_events:
        # 契约要求成功 case 的 events 非空；没有上下墩事件时不写无效行，
        # 由 B 侧按“无逐事件数据”处理。
        return None
    launch_end = _round3(trace_meta.get("launch_end"))
    numbers = pier_numbers(case)
    piers = tuple(case.piers)

    events: list[dict[str, Any]] = []
    for raw in raw_events:
        if not isinstance(raw, Mapping):
            raise MetricTraceError("事件元数据必须是对象")
        support_index = int(raw.get("support_index"))
        if support_index < 0 or support_index >= len(piers):
            raise MetricTraceError(f"support_index 越界：{support_index}")
        kind = str(raw.get("event") or ("on" if raw.get("kind") == "up" else "off"))
        if kind not in ("on", "off"):
            raise MetricTraceError(f"事件类型只能是 on/off，收到 {kind!r}")
        distance = _round3(raw.get("distance"))
        if distance < 0.0 or distance >= launch_end:
            raise MetricTraceError(
                f"事件距离 {distance} 不在顶推窗口 [0, {launch_end}) 内"
            )
        pier = piers[support_index]
        stage_name = str(raw.get("stage_name") or "")
        if not stage_name:
            raise MetricTraceError("事件缺少 after 工况名")
        events.append({
            "pier_id": _pier_id(pier, support_index),
            "pier_no": numbers[support_index],
            "pier_type": str(getattr(pier, "pier_type", "temporary")),
            "event": kind,
            "distance": distance,
            "stage_name": stage_name,
            "metrics": _metrics_at_stage(stage_metrics, stage_name),
        })

    events.sort(key=lambda item: (
        item["distance"], item["pier_no"], 0 if item["event"] == "on" else 1,
    ))
    seq_events: list[dict[str, Any]] = []
    for seq, item in enumerate(events, start=1):
        seq_events.append({"seq": seq, **item})

    envelope: dict[str, float | None] = {}
    for b_key, _internal_key in TRACE_METRIC_KEYS:
        values = [
            event["metrics"][b_key]
            for event in seq_events
            if event["metrics"][b_key] is not None
        ]
        envelope[b_key] = round(max(values), 3) if values else None

    line: dict[str, Any] = {
        "trace_version": TRACE_VERSION,
        "task_id": str(task_id),
        "case_id": str(getattr(case, "case_id", "")),
        "status": "success",
        "units": dict(TRACE_UNITS),
        "launch": {"launch_end": launch_end},
        "events": seq_events,
        "envelope": envelope,
        "error": None,
    }
    generation = getattr(case, "generation", None)
    if generation is not None:
        line["generation"] = int(generation)
    individual_id = getattr(case, "individual_id", None)
    if individual_id is not None:
        line["individual_id"] = int(individual_id)
    return line


def trace_exceeds_main(
    trace_line: Mapping[str, Any],
    main_metrics: Mapping[str, Any],
) -> list[tuple[str, float, float]]:
    """返回 envelope 超过主响应值 + 0.001 的指标（按契约只记日志）。"""
    envelope = trace_line.get("envelope") or {}
    violations: list[tuple[str, float, float]] = []
    for b_key, internal_key in TRACE_METRIC_KEYS:
        trace_value = envelope.get(b_key)
        if trace_value is None:
            continue
        item = main_metrics.get(internal_key)
        if item is None:
            continue
        main_value = getattr(item, "value", item)
        try:
            main_number = float(main_value)
        except (TypeError, ValueError):
            continue
        if float(trace_value) > main_number + 0.001:
            violations.append((b_key, float(trace_value), main_number))
    return violations


def reset_trace_file(path: str | Path) -> Path:
    """任务开始：新建/清空轨迹文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("", encoding="utf-8")
    return target


def append_trace_line(path: str | Path, line: Mapping[str, Any]) -> Path:
    """每个成功 case 完成后立即追加一行并 flush。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(line, ensure_ascii=False, separators=(",", ":"))
    with open(target, "a", encoding="utf-8") as stream:
        stream.write(text + "\n")
        stream.flush()
    return target


__all__ = [
    "TRACE_VERSION",
    "TRACE_UNITS",
    "TRACE_METRIC_KEYS",
    "MetricTraceError",
    "append_trace_line",
    "build_trace_line",
    "pier_numbers",
    "reset_trace_file",
    "trace_exceeds_main",
    "trace_metadata_from_planning",
]
