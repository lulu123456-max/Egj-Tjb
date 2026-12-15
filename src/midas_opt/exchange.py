# -*- coding: utf-8 -*-
"""A/B 之间的 JSON 交互层。

形式选择：
- 单条：一个 .json 文件，人能读懂、能直接 diff；
- 批量：一个 .jsonl 文件，一行一条，追加写、断了能续、能 grep 重放。

设计约束（为什么长这样）：
1. 每条记录自带版本与类型，混放一个文件也不会认错；
2. 请求带 model 指纹，防止 B 拿旧结果对错模型；
3. layout_id 由坐标算出并回填，接收方必须重算比对，防手改；
4. 单位挂在每个指标上，避免悄悄换口径；
5. 写文件先写临时文件再原子替换，进程被杀不会留半行。
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

from .contracts import (
    CONTRACT_VERSION,
    METRIC_SPEC,
    REQUIRED_METRICS,
    STRESS_GROUPS,
    ContractError,
    EvalResult,
    Layout,
    MetricValue,
    Pier,
    Status,
    validate_result,
)

EXCHANGE_VERSION = "1.1.0"
KIND_REQUEST = "request"
KIND_RESULT = "result"
KIND_BATCH = "batch"

DEFAULT_EXCHANGE_DIR = Path("runs/exchange")


class ExchangeError(ValueError):
    """JSON 交互层的数据不合法（不是评价失败）。"""


# --------------------------------------------------------------------------
# 原子写 / JSONL
# --------------------------------------------------------------------------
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
    return json.loads(Path(path).read_text(encoding="utf-8"))


def append_jsonl(path: str | Path, payload: Any) -> Path:
    """追加一行。flush + fsync 保证对方读到的是完整行。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    with open(target, "a", encoding="utf-8") as stream:
        stream.write(line + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    return target


def read_jsonl(path: str | Path) -> Iterator[dict]:
    """逐行解析；坏行报行号，不静默跳过。"""
    with open(path, "r", encoding="utf-8") as stream:
        for number, line in enumerate(stream, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise ExchangeError(f"{path} 第 {number} 行不是合法 JSON：{exc}") from exc


# --------------------------------------------------------------------------
# 请求：B → A
# --------------------------------------------------------------------------
def build_request(
    layout: Layout,
    *,
    model_fingerprint: str,
    request_id: str | None = None,
    coordinates: str = "continuous",
    stage_mode: str = "key",
    timeout_s: float = 900.0,
    need_details: Sequence[str] = ("main_stress", "guide_stress"),
) -> dict:
    """把一套墩位封装成请求记录。

    need_details 指定要哪些应力明细分组（见 contracts.STRESS_GROUPS）；
    传空元组则只要 8 项汇总指标，回包更小。
    """
    if coordinates not in ("continuous", "discrete"):
        raise ExchangeError(f"coordinates 只能是 continuous/discrete：{coordinates!r}")
    if stage_mode not in ("all", "key", "sampled"):
        raise ExchangeError(f"stage_mode 只能是 all/key/sampled：{stage_mode!r}")
    unknown = [group for group in need_details if group not in STRESS_GROUPS]
    if unknown:
        raise ExchangeError(f"未知的明细分组 {unknown}，可选 {sorted(STRESS_GROUPS)}")

    layout_id = layout.layout_id()
    return {
        "v": EXCHANGE_VERSION,
        "kind": KIND_REQUEST,
        "request_id": request_id or layout_id,
        "layout_id": layout_id,
        "model": {"fingerprint": model_fingerprint, "coordinates": coordinates},
        "layout": layout.to_dict(),
        "options": {"stage_mode": stage_mode, "timeout_s": float(timeout_s)},
        "need": {"metrics": list(METRIC_SPEC), "details": list(need_details)},
    }


@dataclass(frozen=True)
class ParsedRequest:
    request_id: str
    layout: Layout
    model_fingerprint: str
    coordinates: str
    stage_mode: str
    timeout_s: float
    details: tuple[str, ...] = ()


def _require(mapping: Mapping[str, Any], key: str, where: str) -> Any:
    if key not in mapping:
        raise ExchangeError(f"{where} 缺少字段 {key!r}")
    return mapping[key]


def _check_envelope(record: Mapping[str, Any], expected_kind: str) -> None:
    if not isinstance(record, Mapping):
        raise ExchangeError("记录必须是 JSON 对象")
    version = _require(record, "v", "记录")
    if not str(version).split(".")[0] == EXCHANGE_VERSION.split(".")[0]:
        raise ExchangeError(f"版本不兼容：记录 {version}，当前 {EXCHANGE_VERSION}")
    kind = _require(record, "kind", "记录")
    if kind != expected_kind:
        raise ExchangeError(f"记录类型错：期望 {expected_kind}，收到 {kind}")


def parse_request(record: Mapping[str, Any]) -> ParsedRequest:
    _check_envelope(record, KIND_REQUEST)

    raw_layout = _require(record, "layout", "请求")
    try:
        layout = Layout.from_dict(raw_layout)
    except (ContractError, KeyError, TypeError) as exc:
        raise ExchangeError(f"layout 字段不合法：{exc}") from exc

    expected = _require(record, "layout_id", "请求")
    actual = layout.layout_id()
    if expected != actual:
        raise ExchangeError(
            f"layout_id 与坐标不一致：记录 {expected}，重算 {actual}。"
            "要么被手改过，要么两侧哈希算法不同步。"
        )

    model = _require(record, "model", "请求")
    options = record.get("options") or {}
    need = record.get("need") or {}
    details = tuple(need.get("details") or ())
    unknown = [group for group in details if group not in STRESS_GROUPS]
    if unknown:
        raise ExchangeError(f"未知的明细分组 {unknown}，可选 {sorted(STRESS_GROUPS)}")

    return ParsedRequest(
        request_id=str(record.get("request_id") or actual),
        layout=layout,
        model_fingerprint=str(_require(model, "fingerprint", "model")),
        coordinates=str(model.get("coordinates", "continuous")),
        stage_mode=str(options.get("stage_mode", "key")),
        timeout_s=float(options.get("timeout_s", 900.0)),
        details=details,
    )


# --------------------------------------------------------------------------
# 结果：A → B
# --------------------------------------------------------------------------
def build_result(result: EvalResult, *, request_id: str | None = None,
                 model_fingerprint: str | None = None) -> dict:
    """把 EvalResult 封装成结果记录。失败结果也照写，reason 放 error。"""
    payload: dict[str, Any] = {
        "v": EXCHANGE_VERSION,
        "kind": KIND_RESULT,
        "request_id": request_id or result.layout_id,
        "layout_id": result.layout_id,
        "status": result.status.value,
        "metrics": {
            key: {"value": metric.value, "unit": metric.unit,
                  "stage": metric.stage, "entity": metric.entity}
            for key, metric in result.metrics.items()
        },
        "details": dict(result.details),
        "cost": result.cost,
        "elapsed_s": result.elapsed_s,
        "cached": result.cached,
        "diagnostics": dict(result.diagnostics),
        "contract_version": result.contract_version,
    }
    if model_fingerprint is not None:
        payload["model"] = {"fingerprint": model_fingerprint}
    if result.status is not Status.OK:
        diagnostics = result.diagnostics or {}
        payload["error"] = {
            "code": result.status.value,
            "message": str(diagnostics.get("reason") or diagnostics.get("message") or ""),
            "detail": diagnostics,
        }
    return payload


def parse_result(record: Mapping[str, Any]) -> EvalResult:
    _check_envelope(record, KIND_RESULT)

    status_text = _require(record, "status", "结果")
    try:
        status = Status(status_text)
    except ValueError as exc:
        raise ExchangeError(f"未知状态 {status_text!r}") from exc

    raw_metrics = record.get("metrics") or {}
    metrics: dict[str, MetricValue] = {}
    for key, item in raw_metrics.items():
        if key not in METRIC_SPEC:
            raise ExchangeError(f"未登记的指标键 {key!r}")
        value = _require(item, "value", f"指标 {key}")
        if not isinstance(value, (int, float)):
            raise ExchangeError(f"指标 {key} 的值不是数字：{value!r}")
        metrics[key] = MetricValue(
            value=float(value),
            unit=str(item.get("unit", METRIC_SPEC[key]["unit"])),
            stage=item.get("stage"),
            entity=item.get("entity"),
        )

    diagnostics = dict(record.get("diagnostics") or {})
    if isinstance(record.get("error"), Mapping):
        diagnostics.setdefault("error", dict(record["error"]))

    details = dict(record.get("details") or {})
    for group, block in details.items():
        if group not in STRESS_GROUPS:
            raise ExchangeError(f"未登记的明细分组 {group!r}，可选 {sorted(STRESS_GROUPS)}")
        if not isinstance(block, Mapping):
            raise ExchangeError(f"明细 {group} 必须是对象")
        for field_name in ("series", "top"):
            if field_name in block and not isinstance(block[field_name], list):
                raise ExchangeError(f"明细 {group}.{field_name} 必须是数组")

    try:
        result = EvalResult(
            layout_id=str(_require(record, "layout_id", "结果")),
            status=status,
            metrics=metrics,
            details=details,
            cost=record.get("cost"),
            elapsed_s=float(record.get("elapsed_s", 0.0)),
            cached=bool(record.get("cached", False)),
            diagnostics=diagnostics,
            contract_version=str(record.get("contract_version", CONTRACT_VERSION)),
        )
        validate_result(result)
    except ContractError as exc:
        raise ExchangeError(f"结果不满足契约：{exc}") from exc
    return result


# --------------------------------------------------------------------------
# 目录约定：一次交换 = 一对文件
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class ExchangePaths:
    root: Path = DEFAULT_EXCHANGE_DIR

    @property
    def requests(self) -> Path:
        return self.root / "requests.jsonl"

    @property
    def results(self) -> Path:
        return self.root / "results.jsonl"

    def single_request(self, request_id: str) -> Path:
        return self.root / "single" / f"{request_id}.request.json"

    def single_result(self, request_id: str) -> Path:
        return self.root / "single" / f"{request_id}.result.json"


def submit(record: dict, paths: ExchangePaths = ExchangePaths()) -> Path:
    """把请求追加进队列（批量模式）。"""
    if record.get("kind") != KIND_REQUEST:
        raise ExchangeError("只能提交 kind=request 的记录")
    return append_jsonl(paths.requests, record)


def pending(paths: ExchangePaths = ExchangePaths()) -> list[dict]:
    """请求里还没出结果的 id 列表。"""
    asked = [r["request_id"] for r in read_jsonl(paths.requests)]
    done = {r.get("request_id") for r in read_jsonl(paths.results)} if paths.results.is_file() else set()
    return [rid for rid in asked if rid not in done]


def collect(results: Iterable[dict]) -> dict[str, dict]:
    """按 request_id 建索引，方便 B 侧取用。"""
    return {str(record.get("request_id")): record for record in results}
