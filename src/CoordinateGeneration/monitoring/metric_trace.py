# -*- coding: utf-8 -*-
"""MetricTrace v1.0 逐事件六项指标旁路轨迹解析与导出（纯函数，不依赖 Qt）。

契约：``docs/MetricTrace_JSON_Contract_v1.0.md``。
A 侧文件与主响应同目录，命名为 ``MetricTrace_<task_id>.jsonl``，一个 case 一行。
本模块只做按需读取和展示用数据加工，不参与 GA 适应度与方案成败判定。
"""
from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from src import runtime_paths

TRACE_VERSION = "1.0"
TRACE_PREFIX = "MetricTrace_"
TRACE_SUFFIX = ".jsonl"
ENVELOPE_TOL = 0.001

METRIC_KEYS = (
    "guide_combined", "guide_shear",
    "arch_combined", "arch_shear",
    "tie_combined", "tie_shear",
)
#: 六项指标的正式名称，与契约 §4.3、``fitness_config.metrics[].name`` 一致。
#: 键名（key）是与 A 侧对接的数据字段，不可改名；此处只约束界面显示名称。
#: 「组合」= 组合应力，「剪」= 剪应力；不使用「导梁组合 / 主梁剪切」这类简称。
METRIC_NAMES = {
    "guide_combined": "导梁组合应力",
    "guide_shear": "导梁剪应力",
    "arch_combined": "主拱组合应力",
    "arch_shear": "主拱剪应力",
    "tie_combined": "系梁组合应力",
    "tie_shear": "系梁剪应力",
}

_CASE_GEN_RE = re.compile(r"^G(\d{4})_I\d{3}$")


@dataclass
class TraceEvent:
    seq: int
    pier_id: str
    pier_no: int
    pier_type: str
    event: str
    distance: float
    stage_name: str
    metrics: dict[str, float | None]


@dataclass
class MetricTrace:
    trace_version: str
    task_id: str
    case_id: str
    status: str
    launch_end: float
    events: list[TraceEvent] = field(default_factory=list)
    envelope: dict[str, float | None] = field(default_factory=dict)
    error: dict | None = None
    generation: int | None = None
    individual_id: int | None = None
    source_path: Path | None = None

    def curve_points(self, metric_key: str) -> list[tuple[float, float]]:
        """按 distance 去重取首条事件的指标值（同距离共用一个合并 after 工况）。"""
        seen: set[float] = set()
        points: list[tuple[float, float]] = []
        for event in self.events:
            if event.distance in seen:
                continue
            seen.add(event.distance)
            value = event.metrics.get(metric_key)
            if value is not None:
                points.append((event.distance, value))
        return points


def trace_filename(task_id: str) -> str:
    return "{}{}{}".format(TRACE_PREFIX, task_id, TRACE_SUFFIX)


def generation_from_case_id(case_id: str) -> int | None:
    """由 ``G0012_I003`` 解析出代数 12；不符合编码返回 None。"""
    matched = _CASE_GEN_RE.match(str(case_id or ""))
    return int(matched.group(1)) if matched else None


def trace_path_for_case(exchange_dir: str | Path | None, batch_id: str,
                        case_id: str) -> Path | None:
    """按 case_id 定位所属代的 MetricTrace 文件。

    ``case_base = G{:04d}(gen)`` 与 ``task_id_for_gen(gen) = batch-G{:03d}`` 严格对应；
    gen=0 对应 INIT 代（任务号无 -G000 后缀），同时兼容 ``-G000`` 写法。
    """
    directory = Path(exchange_dir) if exchange_dir else runtime_paths.exchange_dir()
    gen = generation_from_case_id(case_id)
    if gen is None or not batch_id:
        return None
    if gen == 0:
        candidates = [
            directory / trace_filename(batch_id),
            directory / trace_filename("{}-G000".format(batch_id)),
        ]
    else:
        candidates = [
            directory / trace_filename("{}-G{:03d}".format(batch_id, gen)),
        ]
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


def _finite_number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("数值不是 JSON number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("数值不是有限数")
    return number


def _validate_trace(data: dict, *, path: Path | None = None,
                    valid_case_ids=None, request_piers=None) -> MetricTrace:
    """按契约 §6 校验单行 JSON；不合格抛 ValueError，由调用方整行丢弃。"""
    if not isinstance(data, dict):
        raise ValueError("轨迹行不是 JSON 对象")
    if data.get("trace_version") != TRACE_VERSION:
        raise ValueError("不支持的 trace_version：{!r}".format(data.get("trace_version")))
    case_id = data.get("case_id")
    if not isinstance(case_id, str) or not case_id:
        raise ValueError("缺少 case_id")
    if valid_case_ids is not None and case_id not in valid_case_ids:
        raise ValueError("case_id 不在同批请求中：{}".format(case_id))
    if data.get("status") != "success":
        raise ValueError("非成功轨迹行（status={!r}）".format(data.get("status")))

    units = data.get("units")
    if not isinstance(units, dict) or units.get("stress") != "MPa":
        raise ValueError("units 不是 MPa")
    launch = data.get("launch")
    if not isinstance(launch, dict):
        raise ValueError("缺少 launch")
    launch_end = _finite_number(launch.get("launch_end"))
    if launch_end is None or launch_end <= 0:
        raise ValueError("launch_end 必须为正数")

    raw_events = data.get("events")
    if not isinstance(raw_events, list) or not raw_events:
        raise ValueError("成功轨迹的 events 不能为空")
    events: list[TraceEvent] = []
    seen_pier_event: set[tuple[str, str]] = set()
    pier_on_distance: dict[str, float] = {}
    prev_distance = -1.0
    prev_pier_no = 0
    for index, item in enumerate(raw_events, start=1):
        if not isinstance(item, dict):
            raise ValueError("事件不是对象")
        if item.get("seq") != index:
            raise ValueError("seq 不等于下标 + 1")
        pier_id = item.get("pier_id")
        stage_name = item.get("stage_name")
        if not isinstance(pier_id, str) or not pier_id:
            raise ValueError("事件缺少 pier_id")
        if not isinstance(stage_name, str) or not stage_name:
            raise ValueError("事件缺少 stage_name")
        if request_piers is not None and pier_id not in request_piers:
            raise ValueError("pier_id 不在请求墩列表中：{}".format(pier_id))
        pier_no = item.get("pier_no")
        if isinstance(pier_no, bool) or not isinstance(pier_no, int) or pier_no < 1:
            raise ValueError("pier_no 非法")
        kind = item.get("event")
        if kind not in ("on", "off"):
            raise ValueError("未知事件类型：{!r}".format(kind))
        distance = _finite_number(item.get("distance"))
        if distance < 0 or distance >= launch_end:
            raise ValueError("distance 超出 [0, launch_end)")
        if distance < prev_distance:
            raise ValueError("distance 未按升序排列")
        if distance == prev_distance and pier_no <= prev_pier_no:
            raise ValueError("同距离 pier_no 未递增")
        prev_distance, prev_pier_no = distance, pier_no
        key = (pier_id, kind)
        if key in seen_pier_event:
            raise ValueError("同一 (pier_id, event) 重复：{}".format(key))
        seen_pier_event.add(key)
        if kind == "on":
            pier_on_distance[pier_id] = distance
        elif pier_id in pier_on_distance and distance < pier_on_distance[pier_id]:
            raise ValueError("同一墩的 off 早于 on：{}".format(pier_id))

        raw_metrics = item.get("metrics")
        if not isinstance(raw_metrics, dict):
            raise ValueError("metrics 不是对象")
        metrics: dict[str, float | None] = {}
        for metric_key in METRIC_KEYS:
            if metric_key not in raw_metrics:
                raise ValueError("metrics 缺少键：{}".format(metric_key))
            value = raw_metrics[metric_key]
            if value is None:
                metrics[metric_key] = None
            else:
                number = _finite_number(value)
                if number < 0:
                    raise ValueError("指标为负数：{}".format(metric_key))
                metrics[metric_key] = number
        events.append(TraceEvent(
            seq=index, pier_id=pier_id, pier_no=pier_no,
            pier_type=str(item.get("pier_type") or ""),
            event=kind, distance=distance, stage_name=stage_name,
            metrics=metrics,
        ))

    raw_env = data.get("envelope")
    if not isinstance(raw_env, dict):
        raise ValueError("envelope 不是对象")
    envelope: dict[str, float | None] = {}
    for metric_key in METRIC_KEYS:
        expected = max(
            (e.metrics[metric_key] for e in events
             if e.metrics[metric_key] is not None),
            default=None,
        )
        given = raw_env.get(metric_key)
        if given is None:
            if expected is not None:
                raise ValueError("envelope 缺失 {} 的最大值".format(metric_key))
            envelope[metric_key] = None
            continue
        number = _finite_number(given)
        if expected is None or abs(number - expected) > ENVELOPE_TOL:
            raise ValueError("envelope 与事件最大值不符：{}".format(metric_key))
        envelope[metric_key] = number

    generation = data.get("generation")
    individual_id = data.get("individual_id")
    return MetricTrace(
        trace_version=TRACE_VERSION,
        task_id=str(data.get("task_id") or ""),
        case_id=case_id,
        status="success",
        launch_end=launch_end,
        events=events,
        envelope=envelope,
        error=None,
        generation=generation if isinstance(generation, int) and not isinstance(generation, bool) else None,
        individual_id=individual_id if isinstance(individual_id, int) and not isinstance(individual_id, bool) else None,
        source_path=path,
    )


def parse_trace_file(path: str | Path, *, valid_case_ids=None,
                     request_piers=None) -> tuple[dict[str, MetricTrace], list[str]]:
    """解析一个 JSONL 文件，返回 ({case_id: MetricTrace}, 警告列表)。

    任何坏行都整行丢弃并记警告，不抛错；版本不符则整文件忽略。
    """
    file_path = Path(path)
    traces: dict[str, MetricTrace] = {}
    warnings: list[str] = []
    try:
        lines = file_path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        return traces, ["无法读取轨迹文件 {}: {}".format(file_path.name, exc)]
    for line_no, line in enumerate(lines, start=1):
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            warnings.append("{} 第 {} 行无法解析（可能未写完），已忽略".format(
                file_path.name, line_no))
            continue
        if isinstance(data, dict) and data.get("trace_version") != TRACE_VERSION:
            warnings.append("{} 版本不受支持（trace_version={!r}），整文件忽略".format(
                file_path.name, data.get("trace_version")))
            return {}, warnings
        try:
            trace = _validate_trace(
                data, path=file_path, valid_case_ids=valid_case_ids,
                request_piers=request_piers)
        except (ValueError, TypeError) as exc:
            warnings.append("{} 第 {} 行校验失败（{}），已整行忽略".format(
                file_path.name, line_no, exc))
            continue
        if trace.case_id in traces:
            warnings.append("{} 第 {} 行 case_id 重复（{}），已忽略".format(
                file_path.name, line_no, trace.case_id))
            continue
        traces[trace.case_id] = trace
    return traces, warnings


def load_trace_for_scheme(exchange_dir: str | Path | None, batch_id: str,
                          case_id: str) -> tuple[MetricTrace | None, list[str]]:
    """按推荐方案的 case_id 定点读取该方案的逐事件轨迹。"""
    path = trace_path_for_case(exchange_dir, batch_id, case_id)
    if path is None:
        return None, []
    # 同代文件包含该代全部 case，按单 case 白名单校验会误报其他合法行；
    # 这里只做整文件契约校验，再定点取出目标 case。
    traces, warnings = parse_trace_file(path)
    return traces.get(case_id), warnings


def trace_exceeds_main(trace: MetricTrace, indicators: dict | None) -> list[str]:
    """契约 §7.2 单向核查：轨迹 envelope 不应超过主响应全过程最大值。"""
    warnings: list[str] = []
    if not trace or not indicators:
        return warnings
    for key in METRIC_KEYS:
        env = trace.envelope.get(key)
        main = indicators.get(key)
        if env is None or main is None:
            continue
        try:
            main_value = float(main)
        except (TypeError, ValueError):
            continue
        if math.isfinite(main_value) and env > main_value + ENVELOPE_TOL:
            warnings.append(
                "{}：{} 事件包络 {:.3f} MPa 超过主响应 {:.3f} MPa，请核查".format(
                    trace.case_id, METRIC_NAMES.get(key, key), env, main_value))
    return warnings


def export_trace_csv(path: str | Path, items: list[tuple[str, MetricTrace]],
                     metric_keys: list[str]) -> int:
    """导出所选方案与指标的逐事件明细（UTF-8 BOM），返回数据行数。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    header = [
        "方案", "事件序号", "顶推距离(m)", "墩号", "墩序", "事件类型", "工况名",
    ] + ["{}(MPa)".format(METRIC_NAMES.get(key, key)) for key in metric_keys]
    count = 0
    with target.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(header)
        for label, trace in items:
            for event in trace.events:
                row = [
                    label, event.seq, "{:.3f}".format(event.distance),
                    event.pier_id, event.pier_no, event.event, event.stage_name,
                ] + [
                    "" if event.metrics.get(key) is None
                    else "{:.3f}".format(event.metrics[key])
                    for key in metric_keys
                ]
                writer.writerow(row)
                count += 1
    return count
