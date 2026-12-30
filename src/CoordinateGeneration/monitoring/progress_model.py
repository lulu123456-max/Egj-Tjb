# -*- coding: utf-8 -*-
"""数据交换与 MIDAS 计算进度的数据模型（只读，不触发任何分析）。

职责
----
1. 扫描交换目录下的 ``AnalysisRequest_<task>.json`` / ``AnalysisResponse_<task>.json``；
2. 可选读取边车进度文件 ``AnalysisResponse_<task>.progress.json``（A 侧逐 case 写入）；
3. 合并出任务快照：每个 case 的状态（排队/计算中/成功/失败）、六项力学指标、
   适应度分数、失败原因；
4. 导出进度报告（JSON / CSV）。

设计原则：任何文件缺失、损坏、字段不合法都**降级为 warning**，绝不抛异常到界面线程。
"""
from __future__ import annotations

import csv
import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src import runtime_paths

try:
    from ..optimization import exchange_bridge as bridge
    from ..optimization.fitness import (
        calculate_fitness, count_temporary_piers, extract_six_metrics,
    )
except (ImportError, ValueError):  # pragma: no cover - 取决于导入方式
    from src.CoordinateGeneration.optimization import exchange_bridge as bridge
    from src.CoordinateGeneration.optimization.fitness import (
        calculate_fitness, count_temporary_piers, extract_six_metrics,
    )

# case 状态（界面展示用，与 Spec 的 success/failed 区分）
QUEUED = "queued"
RUNNING = "running"
SUCCESS = "success"
FAILED = "failed"

STATUS_LABEL = {
    QUEUED: "排队中",
    RUNNING: "计算中",
    SUCCESS: "完成",
    FAILED: "失败",
}

REQUEST_PREFIX = "AnalysisRequest_"
RESPONSE_PREFIX = "AnalysisResponse_"
SIDECAR_SUFFIX = ".progress.json"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _mtime_iso(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
    except OSError:
        return None


def _safe_read_json(path: Path, warnings: list[str]) -> Any | None:
    """读 JSON，失败时记 warning 并返回 None（不抛）。"""
    try:
        return bridge.read_json(path)
    except Exception as exc:  # ExchangeError / OSError / UnicodeError 统一降级
        warnings.append("读取 {} 失败：{}".format(path.name, exc))
        return None


def default_exchange_dir() -> Path:
    """数据根目录下的 runs/exchange（frozen 下为 exe 同级 data/runs/exchange）。"""
    return runtime_paths.exchange_dir()


@dataclass
class CaseSnapshot:
    case_id: str
    status: str = QUEUED
    generation: int | None = None
    individual_id: int | None = None
    pier_count: int | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    score: float = math.inf
    feasible: bool = False
    error_code: str | None = None
    error_message: str | None = None
    elapsed_s: float | None = None

    @property
    def status_label(self) -> str:
        return STATUS_LABEL.get(self.status, self.status)

    @property
    def display_score(self) -> str:
        if math.isinf(self.score):
            return "INF"
        return "{:.4f}".format(self.score)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "status": self.status,
            "generation": self.generation,
            "individual_id": self.individual_id,
            "pier_count": self.pier_count,
            "metrics": dict(self.metrics),
            "score": None if math.isinf(self.score) else self.score,
            "feasible": self.feasible,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "elapsed_s": self.elapsed_s,
        }


@dataclass
class TaskSnapshot:
    task_id: str
    project_id: str | None = None
    request_path: Path | None = None
    response_path: Path | None = None
    task_status: str | None = None
    found_request: bool = False
    found_response: bool = False
    cases: list[CaseSnapshot] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    scanned_at: str = field(default_factory=_now_iso)

    @property
    def total(self) -> int:
        return len(self.cases)

    @property
    def succeeded(self) -> int:
        return sum(1 for c in self.cases if c.status == SUCCESS)

    @property
    def failed(self) -> int:
        return sum(1 for c in self.cases if c.status == FAILED)

    @property
    def running(self) -> int:
        return sum(1 for c in self.cases if c.status == RUNNING)

    @property
    def queued(self) -> int:
        return sum(1 for c in self.cases if c.status == QUEUED)

    @property
    def progress(self) -> float:
        """已完成（成功+失败）占比 0~1。"""
        if not self.total:
            return 0.0
        return (self.succeeded + self.failed) / self.total

    @property
    def overall_status(self) -> str:
        if not self.found_request:
            return "无请求文件"
        if not self.found_response:
            return "等待回包"
        if self.queued == self.total and self.total:
            return "响应已到（无 case 明细）"
        if self.running:
            return "计算中"
        if self.failed and not self.queued:
            return "完成（含失败）" if self.failed < self.total else "全部失败"
        return "已完成"

    def to_report_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "project_id": self.project_id,
            "task_status": self.task_status,
            "overall_status": self.overall_status,
            "request_file": self.request_path.name if self.request_path else None,
            "response_file": self.response_path.name if self.response_path else None,
            "scanned_at": self.scanned_at,
            "counts": {
                "total": self.total,
                "succeeded": self.succeeded,
                "failed": self.failed,
                "running": self.running,
                "queued": self.queued,
                "progress": round(self.progress, 4),
            },
            "warnings": list(self.warnings),
            "cases": [c.to_dict() for c in self.cases],
        }


def list_tasks(exchange_dir: str | Path | None = None) -> list[str]:
    """列出交换目录里所有已登记任务的 task_id（按请求文件修改时间倒序）。"""
    directory = Path(exchange_dir) if exchange_dir else default_exchange_dir()
    if not directory.is_dir():
        return []
    found: list[tuple[float, str]] = []
    for path in directory.glob(REQUEST_PREFIX + "*.json"):
        task_id = path.stem[len(REQUEST_PREFIX):]
        if not task_id:
            continue
        try:
            found.append((path.stat().st_mtime, task_id))
        except OSError:
            continue
    found.sort(reverse=True)
    return [task_id for _, task_id in found]


_BATCH_GEN_SUFFIX = re.compile(r"-G(\d+)$")


def task_batch_id(task_id: str) -> str:
    """把逐代任务号（如 ``...-G009``）还原为所属批次号；无代号原样返回。"""
    return _BATCH_GEN_SUFFIX.sub("", task_id)


def task_generation(task_id: str) -> int:
    """取逐代任务号的代号（``-G009`` → 9）；无代号（初始任务）返回 -1。"""
    matched = _BATCH_GEN_SUFFIX.search(task_id)
    return int(matched.group(1)) if matched else -1


def group_task_batches(task_ids: list[str]) -> list[tuple[str, str]]:
    """按批次归并逐代任务，返回 ``[(批次号, 最新一代任务号), ...]``。

    保持输入顺序（调用方已按时间倒序）；同批次取代号最大的一代，
    代号相同时取先出现者。无 ``-G###`` 后缀的任务各自成一条。
    """
    order: list[str] = []
    groups: dict[str, list[str]] = {}
    for task_id in task_ids:
        batch = task_batch_id(task_id)
        if batch not in groups:
            groups[batch] = []
            order.append(batch)
        groups[batch].append(task_id)

    return [
        (batch, max(groups[batch], key=task_generation))
        for batch in order
    ]


def list_task_batches(exchange_dir: str | Path | None = None) -> list[tuple[str, str]]:
    """列出交换目录中的任务批次（按最新请求时间倒序）。"""
    return group_task_batches(list_tasks(exchange_dir))


def list_batch_tasks(
    batch_id: str, exchange_dir: str | Path | None = None,
) -> list[str]:
    """列出某批次内存在请求文件的逐代任务号（按代号升序，无代号排最前）。"""
    tasks = [
        task_id for task_id in list_tasks(exchange_dir)
        if task_batch_id(task_id) == batch_id
    ]
    return sorted(tasks, key=task_generation)


def _parse_request(path: Path, snapshot: TaskSnapshot) -> None:
    data = _safe_read_json(path, snapshot.warnings)
    if data is None:
        return
    try:
        parsed = bridge.parse_analysis_request(data)
    except Exception as exc:
        snapshot.warnings.append("解析请求失败：{}".format(exc))
        return
    snapshot.project_id = parsed.project_id
    for case in parsed.cases:
        snapshot.cases.append(CaseSnapshot(
            case_id=case.case_id,
            status=QUEUED,
            generation=case.generation,
            individual_id=case.individual_id,
            pier_count=count_temporary_piers(case.piers),
        ))


def _parse_sidecar(path: Path, snapshot: TaskSnapshot) -> dict[str, dict[str, Any]]:
    """读边车进度文件，返回 {case_id: {status, elapsed_s}}。"""
    data = _safe_read_json(path, snapshot.warnings)
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, (list, tuple)):
        snapshot.warnings.append("边车文件缺少 cases 数组")
        return out
    for raw in raw_cases:
        if not isinstance(raw, dict):
            continue
        case_id = raw.get("case_id")
        if not isinstance(case_id, str) or not case_id:
            continue
        status = raw.get("status")
        if status not in (RUNNING, QUEUED, SUCCESS, FAILED):
            continue
        elapsed = raw.get("elapsed_s")
        try:
            elapsed = float(elapsed) if elapsed is not None else None
        except (TypeError, ValueError):
            elapsed = None
        out[case_id] = {"status": status, "elapsed_s": elapsed}
    return out


def _parse_response(path: Path, snapshot: TaskSnapshot) -> dict[str, dict[str, Any]]:
    """读响应文件，返回 {case_id: fitness_item_dict}。"""
    data = _safe_read_json(path, snapshot.warnings)
    if data is None:
        return {}
    try:
        parsed = bridge.parse_analysis_response(data)
    except Exception as exc:
        snapshot.warnings.append("解析响应失败：{}".format(exc))
        return {}
    snapshot.task_status = parsed.status
    if not snapshot.project_id:
        snapshot.project_id = parsed.project_id
    items = bridge.results_by_case_id(data)
    return items


def build_snapshot(
    task_id: str,
    exchange_dir: str | Path | None = None,
    fitness_config: dict | None = None,
) -> TaskSnapshot:
    """合并请求/响应/边车，构造一个任务快照。文件缺失或损坏均降级。

    fitness_config 为用户在界面输入的适应度配置；传入时用同一份配置计算
    各 case 的 score/feasible，与求解器保持一致。省略时用默认配置（向后兼容）。
    """
    directory = Path(exchange_dir) if exchange_dir else default_exchange_dir()
    snapshot = TaskSnapshot(task_id=task_id)

    request_path = directory / (REQUEST_PREFIX + task_id + ".json")
    response_path = directory / (RESPONSE_PREFIX + task_id + ".json")
    sidecar_path = directory / (RESPONSE_PREFIX + task_id + SIDECAR_SUFFIX)

    by_id: dict[str, CaseSnapshot] = {}
    if request_path.is_file():
        snapshot.found_request = True
        snapshot.request_path = request_path
        _parse_request(request_path, snapshot)
        by_id = {case.case_id: case for case in snapshot.cases}

    sidecar = {}
    if sidecar_path.is_file():
        sidecar = _parse_sidecar(sidecar_path, snapshot)
        for case_id, info in sidecar.items():
            case = by_id.get(case_id)
            if case is None:
                case = CaseSnapshot(case_id=case_id)
                by_id[case_id] = case
                snapshot.cases.append(case)
            # 边车只提升状态，不覆盖已完成的最终态
            if case.status in (QUEUED, RUNNING):
                case.status = info["status"]
            case.elapsed_s = info["elapsed_s"]

    if response_path.is_file():
        snapshot.found_response = True
        snapshot.response_path = response_path
        results = _parse_response(response_path, snapshot)
        for case_id, item in results.items():
            case = by_id.get(case_id)
            if case is None:
                case = CaseSnapshot(case_id=case_id)
                by_id[case_id] = case
                snapshot.cases.append(case)
            case.status = SUCCESS if item.get("status") == SUCCESS else FAILED
            case.metrics = extract_six_metrics(item)
            fitness = calculate_fitness(
                item, fitness_config, pier_count=case.pier_count
            )
            case.score = fitness.get("score", math.inf)
            case.feasible = bool(fitness.get("feasible", False))
            error = item.get("error") or {}
            case.error_code = error.get("code")
            case.error_message = error.get("message")
            if fitness.get("error"):
                case.error_message = case.error_message or str(fitness["error"])
    else:
        snapshot.warnings.append("等待 A 侧回填 AnalysisResponse_{}.json".format(task_id))

    # 响应里未出现但请求里有的 case，保持排队态（不被误判为成功）
    return snapshot


def export_report(snapshot: TaskSnapshot, path: str | Path, fmt: str = "json") -> Path:
    """导出进度报告。fmt 为 'json' 或 'csv'。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if fmt.lower() == "csv":
        base = [
            "case_id", "status", "generation", "individual_id", "pier_count",
            "score", "feasible", "error_code", "error_message", "elapsed_s",
        ]
        metric_keys = list(snapshot.cases[0].metrics.keys()) if snapshot.cases else []
        with target.open("w", encoding="utf-8-sig", newline="") as fp:
            writer = csv.writer(fp)
            writer.writerow(base + metric_keys)
            for case in snapshot.cases:
                writer.writerow([
                    case.case_id, case.status_label, case.generation,
                    case.individual_id, case.pier_count, case.display_score,
                    case.feasible, case.error_code or "", case.error_message or "",
                    case.elapsed_s,
                ] + [case.metrics.get(k, "") for k in metric_keys])
    else:
        target.write_text(
            json.dumps(snapshot.to_report_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return target
