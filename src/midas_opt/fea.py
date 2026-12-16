# -*- coding: utf-8 -*-
"""A 侧评价核心：跑施工阶段分析、导表、聚合成六项应力指标（Spec v1.0）。

拆成两层：
1. 纯函数聚合层（可离线单测，不碰网络）；
2. MapiEvaluator 编排层（负责缓存、超时、错误翻译）。

六项指标口径（docs/MIDAS_API使用笔记.md 第 4 节）：
- 导梁、主拱、系梁分别在各自结构组内遍历所有单元、所有施工阶段；
- 组合应力取 Cb(min/max) 与 Cb1~Cb4 的最大绝对值；
- 剪应力取 Shear-y、Shear-z 的最大绝对值；
- value 均为全过程最大绝对值（MPa），并记录 critical_stage / critical_section。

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
    ContractError,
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

TABLE_STRESS = "BeamStress"

#: 组合应力候选列；实际取所有出现列中的最大绝对值（Cb(min/max) 或 Cb1~Cb4 优先）。
COMBINED_STRESS_COMPONENTS = (
    "Cb(min/max)", "Cb(max/min)", "Cb(max)", "Cb(min)", "Combined(max)",
    "Cb1(-y+z)", "Cb2(+y+z)", "Cb3(+y-z)", "Cb4(-y-z)",
    "Bend(+z)", "Bend(-z)", "Bend(+y)", "Bend(-y)", "Axial",
)
SHEAR_STRESS_COMPONENTS = ("Shear-y", "Shear-z")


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


def aggregate_max_abs(
    rows: Iterable[Mapping[str, Any]],
    components: Sequence[str],
    *,
    entity_key: str = "Elem",
    stage_index: Mapping[str, int] | None = None,
) -> MetricValue | None:
    """在行集里取指定应力分量的全过程最大绝对值。

    - components 里出现过的列都会参与比较（如组合应力同时看 Cb(min/max) 与 Cb1~Cb4）；
    - value 为最大绝对值（MPa）；能对上阶段编号时写 critical_stage，单元号写 critical_section。
    """
    rows = list(rows)
    present = [name for name in components if any(name in row for row in rows)]
    if not present:
        return None
    best: tuple[float, str | None, str | None] | None = None
    for row in rows:
        stage = _stage_of(row)
        element = row.get(entity_key)
        for component in present:
            raw = _to_float(row.get(component))
            if raw is None:
                continue
            score = abs(raw)
            if best is None or score > best[0]:
                best = (score, stage, str(element) if element is not None else None)
    if best is None:
        return None
    stage_no = None
    if stage_index and best[1] in stage_index:
        stage_no = int(stage_index[best[1]])
    return MetricValue(value=round(best[0], 3), critical_stage=stage_no, critical_section=best[2])


# --------------------------------------------------------------------------
# 编排层
# --------------------------------------------------------------------------
@dataclass
class MonitorPlan:
    """六项应力指标分别从哪些结构组取。名称匹配，大小写/空格不敏感。"""

    guide_groups: tuple[str, ...] = ("导梁",)
    arch_groups: tuple[str, ...] = ("主拱", "拱肋")
    tie_groups: tuple[str, ...] = ("系梁",)

    def branches(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """(指标路径前缀, 结构组关键词)。"""
        return (
            ("guide_beam", self.guide_groups),
            ("main_girder.main_arch", self.arch_groups),
            ("main_girder.tie_beam", self.tie_groups),
        )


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
    ) -> None:
        self.client = client
        self.model_path = str(Path(model_path).resolve())
        self.run_dir = Path(run_dir)
        self.stage_mode = stage_mode
        self.max_stages = max_stages
        self.tolerance_m = tolerance_m
        self.apply_supports = apply_supports
        self.monitor = monitor or MonitorPlan()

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
                monitored_groups=(
                    self.monitor.guide_groups + self.monitor.arch_groups + self.monitor.tie_groups
                ),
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
            if raw.get("status") != Status.OK.value:
                return None
            return EvalResult.from_dict(raw, layout_id=layout_id, cached=True)
        except (OSError, ValueError, KeyError, TypeError, ContractError):
            return None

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
            return EvalResult.failed(layout.layout_id(), Status.CANCELLED,
                                     error_code="UNKNOWN_ERROR", reason="closed", recoverable=True)

        started = time.perf_counter()
        layout_id = layout.layout_id()

        if not layout.piers:
            return EvalResult.failed(layout_id, Status.INVALID_GEOMETRY,
                                     error_code="EMPTY_PIERS", reason="零支墩")

        cached = self._read_cache(layout_id)
        if cached is not None:
            return cached

        try:
            capabilities = self.capabilities()
        except ClientAbsent as exc:
            return EvalResult.failed(layout_id, Status.MODEL_NOT_READY,
                                     error_code="MODEL_REBUILD_FAILED", reason=str(exc),
                                     recoverable=True)
        except (MapiError, FileNotFoundError) as exc:
            return EvalResult.failed(layout_id, Status.MODEL_NOT_READY,
                                     error_code="MODEL_REBUILD_FAILED", reason=str(exc),
                                     recoverable=True)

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
                error_code="INVALID_COORDINATE",
                unsupported_indices=list(mapping.unsupported),
                warnings=list(mapping.warnings),
                coordinates=capabilities.coordinates,
            )

        if self.apply_supports:
            try:
                self._apply_supports(mapping.targets)
            except MapiError as exc:
                return EvalResult.failed(layout_id, Status.FEA_FAILED,
                                         error_code="MODEL_REBUILD_FAILED",
                                         reason=f"支承写入失败：{exc}",
                                         status_code=exc.status)

        remaining = max(5.0, timeout_s - (time.perf_counter() - started))
        try:
            self.client.analyse(timeout=remaining)
        except MapiError as exc:
            return EvalResult.failed(layout_id, Status.FEA_FAILED,
                                     error_code="SOLVER_FAILED", reason=str(exc))

        try:
            metrics, info = self._collect_metrics(inventory, capabilities, timeout_s)
        except MapiError as exc:
            return EvalResult.failed(layout_id, Status.FEA_FAILED,
                                     error_code="RESULT_EXTRACT_FAILED", reason=str(exc))

        missing = [key for key in METRIC_SPEC if key not in metrics]
        if missing:
            return EvalResult.failed(
                layout_id, Status.FEA_FAILED,
                error_code="RESULT_EXTRACT_FAILED",
                reason=f"指标缺失：{missing}",
                hint="检查监控组名是否与模型一致，或导表组件名是否变化",
            )

        result = EvalResult(
            layout_id=layout_id,
            status=Status.OK,
            metrics=metrics,
            elapsed_s=round(time.perf_counter() - started, 3),
            cached=False,
            diagnostics={"coordinates": capabilities.coordinates,
                         "mapped": len(mapping.targets)},
            stage_count=int(info.get("stage_count", 0)) or None,
            model_rebuild_success=True,
            solver="MIDAS/Civil",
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
        stage_index = {stage.name: stage.index for stage in capabilities.stages}

        def elems_of(keywords: Sequence[str]) -> list[int]:
            return [e for g in inventory.groups
                    if _match_group(g.name, keywords) for e in g.elems]

        metrics: dict[str, MetricValue] = {}
        for branch, keywords in self.monitor.branches():
            elements = elems_of(keywords)
            rows: list[dict] = []
            if elements:
                rows = self._rows_from_table(
                    self.client.post_table(
                        self._table_argument(TABLE_STRESS, "BEAMSTRESS", elements, stages)
                    ),
                    TABLE_STRESS,
                )
            combined = aggregate_max_abs(rows, COMBINED_STRESS_COMPONENTS, stage_index=stage_index)
            shear = aggregate_max_abs(rows, SHEAR_STRESS_COMPONENTS, stage_index=stage_index)
            if combined is not None:
                metrics[f"{branch}.combined_stress_max_abs_mpa"] = combined
            if shear is not None:
                metrics[f"{branch}.shear_stress_max_abs_mpa"] = shear

        return metrics, {"stage_count": len(stages)}
