# -*- coding: utf-8 -*-
"""A 侧评价核心：跑施工阶段分析、导表、聚合成 8 项指标。

拆成两层：
1. 纯函数聚合层（可离线单测，不碰网络）；
2. MapiEvaluator 编排层（负责缓存、超时、错误翻译）。

已知假设（P0 待实测确认）：
- `/POST/TABLE` 的响应里直接带 `DATA`，同时可用 `EXPORT_PATH` 落盘；
- 行是 dict，键名与 COMPONENTS 一致；
- 支承写入走 `/db/CONS` 的 Assign 结构。
只要其中一条不成立，改动集中在 `_rows_from_table` / `_apply_supports`。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .contracts import (
    METRIC_SPEC,
    SPEC_REGISTRY,
    EvalResult,
    Layout,
    MetricValue,
    ModelCapabilities,
    Status,
)
from .mapi_client import ClientAbsent, MapiClient, MapiError
from .model_intake import Inventory, build_capabilities, intake
from .stage_plan import select_stages
from .support_mapper import map_layout

logger = logging.getLogger(__name__)

TABLE_DISP = "Displacements(Global)"
TABLE_STRESS = "BeamStress"
TABLE_REACTION = "Reactions(Global)"
TABLE_REACTION_ALT = "Reactions"


# --------------------------------------------------------------------------
# 纯函数：聚合
# --------------------------------------------------------------------------
def _to_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None  # 过滤 NaN


def _stage_of(row: Mapping[str, Any]) -> str | None:
    for key in ("Stage", "Stage Name", "STAGE"):
        if key in row and row[key] not in (None, ""):
            return str(row[key])
    return None


def aggregate_extreme(rows: Iterable[Mapping[str, Any]], component: str, *,
                      want_max: bool = True, absolute: bool = False,
                      entity_key: str = "Node", unit: str = "") -> MetricValue | None:
    """在行集里取某分量的极值（可带符号比较，也可按绝对值）。"""
    best: tuple[float, float, str | None, str | None] | None = None
    for row in rows:
        raw = _to_float(row.get(component))
        if raw is None:
            continue
        score = abs(raw) if absolute else raw
        if best is None or (score > best[0] if want_max else score < best[0]):
            best = (score, raw, _stage_of(row), str(row.get(entity_key, "")) or None)
    if best is None:
        return None
    return MetricValue(value=best[1], unit=unit, stage=best[2], entity=best[3])


def aggregate_stress(rows: Iterable[Mapping[str, Any]], *,
                     entity_key: str = "Elem") -> tuple[MetricValue | None, MetricValue | None]:
    """从 BEAMSTRESS 行里取最大拉、最大压。优先用组合应力列。"""
    rows = list(rows)
    candidates = ["Cb(max)", "Cb(max/min)", "Combined(max)", "Bend(+z)", "Bend(-z)",
                  "Bend(+y)", "Bend(-y)", "Axial"]
    positive = None
    negative = None
    for component in candidates:
        if not any(component in row for row in rows):
            continue
        positive = aggregate_extreme(rows, component, want_max=True, entity_key=entity_key,
                                     unit=METRIC_SPEC["max_pos_stress"]["unit"])
        negative = aggregate_extreme(rows, component, want_max=False, entity_key=entity_key,
                                     unit=METRIC_SPEC["max_neg_stress"]["unit"])
        if positive is not None and negative is not None:
            break
    return positive, negative


def aggregate_reaction(rows: Iterable[Mapping[str, Any]]) -> MetricValue | None:
    """临时墩最大竖向反力（FZ 绝对值的最大值）。"""
    best: tuple[float, float, str | None, str | None] | None = None
    for row in rows:
        value = _to_float(row.get("FZ"))
        if value is None:
            continue
        if best is None or abs(value) > best[0]:
            best = (abs(value), value, _stage_of(row), str(row.get("Node", "")) or None)
    if best is None:
        return None
    return MetricValue(best[1], METRIC_SPEC["pier_reaction"]["unit"], best[2], best[3])


_STRESS_COMPONENTS = ("Cb(max)", "Cb(min)", "Combined(max)", "Bend(+z)", "Bend(-z)",
                      "Bend(+y)", "Bend(-y)", "Axial")


def _pick_stress_component(rows: Sequence[Mapping[str, Any]]) -> str | None:
    for component in _STRESS_COMPONENTS:
        if any(component in row for row in rows):
            return component
    return None


def build_stress_detail(rows: Iterable[Mapping[str, Any]], *, unit: str = "MPa",
                        top_n: int = 3) -> dict[str, Any]:
    """把应力行整理成"每阶段极值序列 + 最不利的 N 个单元"。

    B 侧优化只用标量；这份明细是给人复核、写报告用的，所以按阶段排好、
    并带上单元号与部位（I/J 端），方便回模型里定位。
    """
    rows = list(rows)
    component = _pick_stress_component(rows)
    if component is None:
        return {"component": None, "unit": unit, "series": [], "top": []}

    order: list[str] = []
    buckets: dict[str, list[float]] = {}
    for row in rows:
        value = _to_float(row.get(component))
        if value is None:
            continue
        stage = _stage_of(row) or "-"
        if stage not in buckets:
            buckets[stage] = []
            order.append(stage)
        buckets[stage].append(value)

    series = [
        {"stage": stage,
         "max": round(max(buckets[stage]), 3),
         "min": round(min(buckets[stage]), 3)}
        for stage in order
    ]

    ranked: list[tuple[float, float, str, str, str]] = []
    for row in rows:
        value = _to_float(row.get(component))
        if value is None:
            continue
        ranked.append((
            abs(value), value,
            str(row.get("Elem", "")),
            str(row.get("Part", "")) or "I",
            _stage_of(row) or "-",
        ))
    ranked.sort(key=lambda item: item[0], reverse=True)

    top = [
        {"element": element, "part": part, "value": round(value, 3),
         "stage": stage, "sign": "tension" if value >= 0 else "compression"}
        for _abs, value, element, part, stage in ranked[:max(1, top_n)]
    ]
    return {"component": component, "unit": unit, "series": series, "top": top}


# --------------------------------------------------------------------------
# 编排层
# --------------------------------------------------------------------------
@dataclass
class MonitorPlan:
    """哪些组参与哪项指标。名称匹配，大小写/空格不敏感。"""

    main_groups: tuple[str, ...] = ("主梁", "系梁", "拱肋")
    guide_groups: tuple[str, ...] = ("导梁",)
    pier_groups: tuple[str, ...] = ("临时支撑", "支撑", "支架")


def _match_group(name: str, keywords: Sequence[str]) -> bool:
    compact = name.replace(" ", "")
    return any(word.replace(" ", "") in compact for word in keywords)


class MapiEvaluator:
    """实现 contracts.Evaluator。一个实例对应一个已打开的模型。"""

    def __init__(
        self,
        client: MapiClient,
        model_path: str,
        *,
        run_dir: str | Path = "runs",
        stage_mode: str = "key",
        max_stages: int = 20,
        tolerance_m: float = 1.0,
        apply_supports: bool = False,
        monitor: MonitorPlan | None = None,
        detail_groups: Sequence[str] = ("main_stress", "guide_stress"),
    ) -> None:
        self.client = client
        self.model_path = str(Path(model_path).resolve())
        self.run_dir = Path(run_dir)
        self.stage_mode = stage_mode
        self.max_stages = max_stages
        self.tolerance_m = tolerance_m
        self.apply_supports = apply_supports
        self.monitor = monitor or MonitorPlan()
        # 应力明细分组：只在需要复核/报告时才开，默认两项都开（不额外调接口）
        self.detail_groups = tuple(detail_groups)

        self._inventory: Inventory | None = None
        self._capabilities: ModelCapabilities | None = None
        self._closed = False

    # ---------------- 初始化与能力 ----------------
    def _ensure_inventory(self) -> Inventory:
        if self._inventory is None:
            self._inventory = intake(self.client, self.model_path)
        return self._inventory

    def capabilities(self) -> ModelCapabilities:
        if self._capabilities is None:
            inventory = self._ensure_inventory()
            self._capabilities = build_capabilities(
                inventory,
                monitored_groups=self.monitor.main_groups + self.monitor.guide_groups,
                simplifications=(),
                est_eval_seconds=None,
            )
        return self._capabilities

    # ---------------- 缓存 ----------------
    def _cache_path(self, layout_id: str) -> Path:
        fingerprint = self.capabilities().model_fingerprint
        return self.run_dir / "cache" / fingerprint / f"{layout_id}.json"

    def _read_cache(self, layout_id: str) -> EvalResult | None:
        path = self._cache_path(layout_id)
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if raw.get("status") != Status.OK.value:
            return None
        metrics = {
            key: MetricValue(value=float(item["value"]), unit=item["unit"],
                             stage=item.get("stage"), entity=item.get("entity"))
            for key, item in raw["metrics"].items()
        }
        return EvalResult(layout_id=layout_id, status=Status.OK, metrics=metrics,
                          cost=raw.get("cost"), elapsed_s=0.0, cached=True,
                          details=raw.get("details") or {},
                          diagnostics={"source": "cache"})

    def _write_cache(self, result: EvalResult) -> None:
        if not result.ok:
            return
        path = self._cache_path(result.layout_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
                        encoding="utf-8")

    # ---------------- 核心评价 ----------------
    def evaluate(self, layout: Layout, *, timeout_s: float = 900.0) -> EvalResult:
        if self._closed:
            return EvalResult.failed(layout.layout_id(), Status.CANCELLED, reason="closed")

        started = time.perf_counter()
        layout_id = layout.layout_id()

        if not layout.piers:
            return EvalResult.failed(layout_id, Status.INVALID_GEOMETRY, reason="零支墩")

        cached = self._read_cache(layout_id)
        if cached is not None:
            return cached

        try:
            capabilities = self.capabilities()
        except ClientAbsent as exc:
            return EvalResult.failed(layout_id, Status.MODEL_NOT_READY, reason=str(exc))
        except (MapiError, FileNotFoundError) as exc:
            return EvalResult.failed(layout_id, Status.MODEL_NOT_READY, reason=str(exc))

        inventory = self._ensure_inventory()
        mapping = map_layout(
            layout,
            coordinates=capabilities.coordinates,
            node_xy=inventory.node_xy,
            candidates=capabilities.candidate_positions,
            tolerance_m=self.tolerance_m,
        )
        if not mapping.ok:
            return EvalResult.failed(
                layout_id, Status.UNSUPPORTED_LAYOUT,
                unsupported_indices=list(mapping.unsupported),
                warnings=list(mapping.warnings),
                coordinates=capabilities.coordinates,
            )

        if self.apply_supports:
            try:
                self._apply_supports(mapping.targets)
            except MapiError as exc:
                return EvalResult.failed(layout_id, Status.FEA_FAILED,
                                         reason=f"支承写入失败：{exc}",
                                         status_code=exc.status)

        remaining = max(5.0, timeout_s - (time.perf_counter() - started))
        try:
            self.client.analyse(timeout=remaining)
        except MapiError as exc:
            return EvalResult.failed(layout_id, Status.FEA_FAILED, reason=str(exc))

        try:
            metrics, details = self._collect_metrics(inventory, capabilities, timeout_s)
        except MapiError as exc:
            return EvalResult.failed(layout_id, Status.FEA_FAILED, reason=str(exc))

        missing = [key for key in METRIC_SPEC if key not in metrics]
        if missing:
            return EvalResult.failed(
                layout_id, Status.FEA_FAILED,
                reason=f"指标缺失：{missing}",
                hint="检查监控组名是否与模型一致，或导表组件名是否变化",
            )

        result = EvalResult(
            layout_id=layout_id,
            status=Status.OK,
            metrics=metrics,
            details=details,
            cost=sum(SPEC_REGISTRY.get(p.spec, 0.0) for p in layout.piers),
            elapsed_s=round(time.perf_counter() - started, 3),
            cached=False,
            diagnostics={"coordinates": capabilities.coordinates,
                         "mapped": len(mapping.targets)},
        )
        self._write_cache(result)
        return result

    def evaluate_many(
        self,
        layouts: Sequence[Layout],
        *,
        timeout_s: float = 900.0,
        on_progress: Callable[[int, int, EvalResult], None] | None = None,
    ) -> list[EvalResult]:
        results: list[EvalResult] = []
        total = len(layouts)
        for index, layout in enumerate(layouts, start=1):
            result = self.evaluate(layout, timeout_s=timeout_s)
            results.append(result)
            if on_progress is not None:
                on_progress(index, total, result)
        return results

    def close(self) -> None:
        self._closed = True

    # ---------------- 与模型交互（P0 待实测） ----------------
    def _apply_supports(self, targets) -> None:
        """把映射到的节点写成支座约束。结构按 MAPI 通用 Assign 形态。"""
        assign: dict[str, Any] = {}
        for order, target in enumerate(targets, start=1):
            if target.node_id is None:
                raise MapiError(
                    f"离散模式下的候选墩位（{target.x},{target.y}）没有对应节点，需按支承组处理",
                    status=-1,
                )
            assign[str(order)] = {
                "ITEMS": [{"ID": target.node_id, "CONSTRAINT": "111000"}],
                "NAME": f"自动支墩{order}",
            }
        self.client.call("Post", "/db/CONS", {"Assign": assign})

    def _table_argument(self, table_name: str, table_type: str, keys: Sequence[int],
                        stages: Sequence[str]) -> dict[str, Any]:
        return {
            "TABLE_NAME": table_name,
            "TABLE_TYPE": table_type,
            "COMPONENTS": [],
            "NODE_ELEMS": {"KEYS": list(keys)},
            "LOAD_CASE_NAMES": ["合计(CS)"],
            "OPT_CS": True,
            "STAGE_STEP": list(stages),
        }

    @staticmethod
    def _rows_from_table(payload: Any, table_name: str) -> list[dict]:
        if isinstance(payload, dict):
            block = payload.get(table_name)
            if isinstance(block, dict) and isinstance(block.get("DATA"), list):
                return [row for row in block["DATA"] if isinstance(row, dict)]
        return []

    def _collect_metrics(self, inventory: Inventory, capabilities: ModelCapabilities,
                         timeout_s: float) -> tuple[dict[str, MetricValue], dict[str, Any]]:
        selection = select_stages(
            [s for s in capabilities.stages], mode=self.stage_mode, max_stages=self.max_stages
        )
        stages = list(selection.names)

        def nodes_of(keywords: Sequence[str]) -> list[int]:
            return [n for g in inventory.groups
                    if _match_group(g.name, keywords) for n in g.nodes]

        def elems_of(keywords: Sequence[str]) -> list[int]:
            return [e for g in inventory.groups
                    if _match_group(g.name, keywords) for e in g.elems]

        main_nodes = nodes_of(self.monitor.main_groups)
        guide_nodes = nodes_of(self.monitor.guide_groups)
        pier_nodes = nodes_of(self.monitor.pier_groups)
        main_elems = elems_of(self.monitor.main_groups)
        guide_elems = elems_of(self.monitor.guide_groups)

        metrics: dict[str, MetricValue] = {}
        details: dict[str, Any] = {}
        stress_unit = METRIC_SPEC["max_pos_stress"]["unit"]

        disp_main = self._rows_from_table(
            self.client.post_table(self._table_argument(TABLE_DISP, "DISPLACEMENTG", main_nodes, stages)),
            TABLE_DISP,
        )
        for key, component in (("defl_z", "DZ"), ("defl_y", "DY")):
            value = aggregate_extreme(disp_main, component, absolute=True)
            if value is not None:
                metrics[key] = MetricValue(value.value, METRIC_SPEC[key]["unit"],
                                           value.stage, value.entity)

        disp_guide = self._rows_from_table(
            self.client.post_table(self._table_argument(TABLE_DISP, "DISPLACEMENTG", guide_nodes, stages)),
            TABLE_DISP,
        )
        guide_defl = aggregate_extreme(disp_guide, "DZ", absolute=True)
        if guide_defl is not None:
            metrics["guide_defl"] = MetricValue(guide_defl.value, METRIC_SPEC["guide_defl"]["unit"],
                                                guide_defl.stage, guide_defl.entity)

        stress_main = self._rows_from_table(
            self.client.post_table(self._table_argument(TABLE_STRESS, "BEAMSTRESS", main_elems, stages)),
            TABLE_STRESS,
        )
        pos, neg = aggregate_stress(stress_main)
        if pos is not None:
            metrics["max_pos_stress"] = pos
        if neg is not None:
            metrics["max_neg_stress"] = neg
        if "main_stress" in self.detail_groups and stress_main:
            details["main_stress"] = build_stress_detail(stress_main, unit=stress_unit)

        stress_guide = self._rows_from_table(
            self.client.post_table(self._table_argument(TABLE_STRESS, "BEAMSTRESS", guide_elems, stages)),
            TABLE_STRESS,
        )
        gpos, _ = aggregate_stress(stress_guide)
        if gpos is not None:
            metrics["guide_root_stress"] = MetricValue(
                gpos.value, METRIC_SPEC["guide_root_stress"]["unit"], gpos.stage, gpos.entity)
        if "guide_stress" in self.detail_groups and stress_guide:
            details["guide_stress"] = build_stress_detail(stress_guide, unit=stress_unit)

        reaction_rows: list[dict] = []
        for name, table_type in ((TABLE_REACTION, "REACTIONG"), (TABLE_REACTION_ALT, "REACTIONG")):
            reaction_rows = self._rows_from_table(
                self.client.post_table(self._table_argument(name, table_type, pier_nodes, stages)), name
            )
            if reaction_rows:
                break
        reaction = aggregate_reaction(reaction_rows)
        if reaction is not None:
            metrics["pier_reaction"] = reaction

        return metrics, details
