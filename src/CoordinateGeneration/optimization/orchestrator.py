# -*- coding: utf-8 -*-
"""一键自动优化编排器：按代闭环「导出 → A 侧计算 → 回填 → 进化 → 早停 → 推荐方案」。

设计要点
--------
- 只依赖 ``GeneticSolver`` 与交换目录；A 侧计算通过 ``submit`` 回调注入，
  便于在测试中替换为 ``scripts/mock_a_side.py``，无需 MIDAS。
- 生产模式由 ``on_snapshot`` 信号驱动（不阻塞 Qt 事件循环）；离线模式由
  ``run_sync`` 同步驱动，两者共用同一套状态转移与终止判定。
- 每一代使用唯一 task_id（``<batch_id>-G<gen:03d>``），避免回包串代。
- 每代回填后原子写检查点，支持断点续跑。
"""
from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime
from pathlib import Path

from src import runtime_paths

from PyQt5.QtCore import QObject, pyqtSignal

from ..monitoring.progress_model import (
    build_snapshot, default_exchange_dir, export_report,
)
from .exchange_bridge import export_analysis_request, request_filename
from .ga import GeneticSolver

STATE_IDLE = "IDLE"
STATE_EXPORTING = "EXPORTING"
STATE_WAIT_A = "WAIT_A"
STATE_APPLYING = "APPLYING"
STATE_EVOLVING = "EVOLVING"
STATE_FINISHED = "FINISHED"
STATE_PAUSED = "PAUSED"
STATE_FAILED = "FAILED"


def early_stop_reason(best_history, patience=5, rel_tol=0.005):
    """连续 ``patience`` 代最优适应度相对改善小于 ``rel_tol`` 时返回原因。

    ``best_history`` 为各代记录的力学最优得分（越小越优），忽略 inf/nan。
    返回 None 表示尚未触发早停。
    """
    hist = [float(v) for v in (best_history or [])
            if isinstance(v, (int, float)) and math.isfinite(v)]
    patience = max(1, int(patience))
    if len(hist) < patience + 1:
        return None
    recent = hist[-(patience + 1):]
    for prev, cur in zip(recent, recent[1:]):
        if prev > 0:
            if (prev - cur) / abs(prev) >= rel_tol:
                return None
        elif cur < prev:
            return None
    return "连续 {} 代最优改善 < {:.2%}".format(patience, rel_tol)


DEFAULT_FITNESS_REL_TOL = 0.01


def select_preferred_candidate(candidates, rel_tol=DEFAULT_FITNESS_REL_TOL):
    """按「力学指标好 → 墩数最少」选出主推荐方案。

    判定口径：
    1. 力学门槛：六项指标均不超限（``ind.feasible``），且适应度与全局最优
       的相对差 ≤ ``rel_tol``（默认 1%）；
    2. 在达标集合内取 ``pier_count`` 最少，同墩数取 ``fitness`` 更优者。

    若没有任何不超限的个体，则退化为「已评价个体中接近最优且墩数最少」，
    并在返回的理由中明确说明。返回 ``(个体, 理由)``，无已评价个体时为
    ``(None, 理由)``。
    """
    finite = [ind for ind in (candidates or [])
              if ind is not None and math.isfinite(ind.fitness)]
    if not finite:
        return None, "无已评价个体，无法给出推荐方案"
    safe = [ind for ind in finite if ind.feasible]
    fallback = False
    pool = safe if safe else finite
    if not safe:
        fallback = True
    best_fit = min(ind.fitness for ind in pool)
    tol = max(0.0, float(rel_tol))
    limit = best_fit * (1.0 + tol) if best_fit > 0 else best_fit + tol
    near = [ind for ind in pool if ind.fitness <= limit + 1e-12]
    chosen = min(near, key=lambda ind: (ind.pier_count, ind.fitness))
    prefix = "无六项均不超限的方案，已退化为" if fallback else ""
    reason = (
        "{prefix}六项不超限且适应度与最优相差 ≤ {tol:.2%}"
        "（最优 {best:.4f}，容许上限 {limit:.4f}）中墩数最少，"
        "同墩数取适应度更优者"
    ).format(prefix=prefix, tol=tol, best=best_fit, limit=limit)
    return chosen, reason


def choose_recommendations(front, best=None, min_pier=None, *, candidates=None,
                           fitness_rel_tol=DEFAULT_FITNESS_REL_TOL):
    """选出「推荐方案 / 力学最优 / 支墩最少」三视角。

    主推荐不再取双目标折中拐点，而是 :func:`select_preferred_candidate`
    的「力学好且墩数最少」；另两条保留作对照。若与前面方案同布局，标注
    「与…相同」便于阅读。
    """
    items = []
    signatures = {}

    def add(label, ind, reason):
        if ind is None:
            return
        sig = ind.signature()
        if sig in signatures:
            reason = "{}；与「{}」相同".format(reason, signatures[sig])
        else:
            signatures[sig] = label
        items.append((label, ind, reason))

    chosen, reason = select_preferred_candidate(
        candidates if candidates is not None else front, fitness_rel_tol)
    add("推荐方案", chosen, reason)
    add("力学最优", best, "六项应力综合适应度最低")
    add("支墩最少", min_pier, "临时支墩数量最少（同墩数取适应度更优者）")
    return items


def scheme_dict(label, ind, reason, permanent_piers=(), anchor_xs=None):
    """把单个推荐个体转成 JSON 友好的方案字典（含坐标与间距统计）。

    非等间距方案额外带 ``ratios``（段内间距比例）与 ``spacing_min`` /
    ``spacing_max`` / ``spacing_ratio``，便于 A 侧与监控页留痕复核。
    """
    from ..grid_modeling.grid_model import gap_stats

    piers = [
        {"x": round(x, 6), "y": round(y, 6), "pier_type": "temporary"}
        for x, y in ind.genes
    ]
    for perm_index, perm in enumerate(permanent_piers, start=1):
        piers.append(dict(perm, pier_id="F{:02d}".format(perm_index)))
    if anchor_xs:
        stat = gap_stats(ind.xs, anchor_xs)
    else:
        gaps = [b - a for a, b in zip(ind.xs, ind.xs[1:])]
        stat = {"min": min(gaps) if gaps else 0.0,
                "max": max(gaps) if gaps else 0.0,
                "ratio": (max(gaps) / min(gaps)
                          if gaps and min(gaps) > 0 else 1.0)}
        stat["spread"] = stat["max"] - stat["min"]
    ratios = getattr(ind, "ratios", None)
    case_base = getattr(ind, "case_base", None) or "G0000"
    index = getattr(ind, "index", None) or 1
    return {
        "label": label,
        "reason": reason,
        "case_id": "{}_I{:03d}".format(case_base, index),
        "xs": [round(x, 6) for x in ind.xs],
        "a": round(ind.a, 6),
        "ratios": ([list(seg) for seg in ratios]
                   if ratios is not None else None),
        "piers": piers,
        "pier_count": ind.pier_count,
        "fitness": round(ind.fitness, 6),
        "indicators": dict(ind.indicators),
        "spacing_spread": round(stat["spread"], 6),
        "spacing_min": round(stat["min"], 6),
        "spacing_max": round(stat["max"], 6),
        "spacing_ratio": round(stat["ratio"], 6),
    }


def _atomic_write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, path)


class OptimizationController(QObject):
    """按代自动推进的 GA 优化状态机。

    信号
    ----
    state_changed(str, str)：状态名与说明，供界面显示进度。
    generation_done(object)：每代回填并进化后的摘要 dict。
    finished(object)：终止后的三方案推荐 payload。
    failed(str)：不可恢复的错误说明。
    """

    state_changed = pyqtSignal(str, str)
    generation_done = pyqtSignal(object)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, solver: GeneticSolver, *, exchange_dir=None,
                 fitness_config=None, permanent_piers=None, output_dir=None,
                 submit=None, early_stop_patience=5, early_stop_rel=0.005,
                 fitness_rel_tol=DEFAULT_FITNESS_REL_TOL,
                 response_timeout_s=None, batch_id=None, parent=None):
        super().__init__(parent)
        self.solver = solver
        self.exchange_dir = (Path(exchange_dir) if exchange_dir
                             else default_exchange_dir())
        self.fitness_config = dict(fitness_config or {})
        self.permanent_piers = list(permanent_piers or [])
        self.output_dir = Path(output_dir) if output_dir else runtime_paths.exports_dir()
        self.submit = submit
        self.early_stop_patience = max(1, int(early_stop_patience))
        self.early_stop_rel = max(0.0, float(early_stop_rel))
        self.fitness_rel_tol = max(0.0, float(fitness_rel_tol))
        self.response_timeout_s = response_timeout_s
        self.batch_id = batch_id or (
            "TASK-GA-" + datetime.now().strftime("%Y%m%d-%H%M%S"))

        self.state = STATE_IDLE
        self.current_task_id = None
        self.stop_reason = ""
        self._started_at = None
        self._paused = False
        self._resumable = False
        self._sync = False
        self._limit_gen = None
        self.result = None

    # ---------------- 状态与路径 ----------------
    def _set_state(self, state, message=""):
        self.state = state
        self.state_changed.emit(state, message)

    def task_id_for_gen(self, gen):
        return "{}-G{:03d}".format(self.batch_id, int(gen))

    @property
    def checkpoint_path(self):
        return self.output_dir / "checkpoints" / (
            "OptCheckpoint_{}.json".format(self.batch_id))

    @property
    def recommendation_path(self):
        return self.output_dir / "Recommended_{}.json".format(self.batch_id)

    def save_checkpoint(self):
        _atomic_write_json(self.checkpoint_path, self.solver.checkpoint())

    def load_checkpoint(self):
        if not self.checkpoint_path.is_file():
            return False
        ck = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        self.solver.restore(ck)
        return True

    def is_running(self):
        return self.state in (STATE_EXPORTING, STATE_WAIT_A,
                              STATE_APPLYING, STATE_EVOLVING)

    @property
    def can_resume(self):
        """失败但仍有请求/检查点时，可从当前代继续而不重算已完成部分。"""

        return bool(
            self.state == STATE_FAILED
            and self._resumable
            and self.current_task_id
        )

    # ---------------- 导出与提交 ----------------
    def export_generation(self, gen=None, save_copy=True):
        """导出指定代请求到交换目录，返回 (task_id, request)。"""
        gen = self.solver.gen if gen is None else int(gen)
        task_id = self.task_id_for_gen(gen)
        self.exchange_dir.mkdir(parents=True, exist_ok=True)
        exchange_path = self.exchange_dir / request_filename(task_id)
        try:
            request = self.solver.export_population(
                generation=gen, task_id=task_id,
                permanent_piers=self.permanent_piers,
                path=str(exchange_path),
            )
        except Exception:
            # export_population 写盘失败时仍可能留下半截文件，清掉避免误读
            if exchange_path.exists():
                exchange_path.unlink()
            raise
        if save_copy:
            copy_path = self.output_dir / "GA_{}_G{:03d}.json".format(
                self.batch_id, gen)
            if copy_path.resolve() != exchange_path.resolve():
                _atomic_write_json(copy_path, request)
        return task_id, request

    def _submit(self, task_id, request):
        if self.submit is None:
            raise RuntimeError("未配置 A 侧提交回调 submit")
        self.current_task_id = task_id
        self._started_at = time.monotonic()
        self._set_state(STATE_WAIT_A, "第 {} 代已导出，等待 A 侧 M4 计算".format(
            self.solver.gen))
        self.submit(task_id, request, self.exchange_dir)

    def _export_and_submit(self):
        self._set_state(STATE_EXPORTING, "导出第 {} 代请求".format(self.solver.gen))
        try:
            task_id, request = self.export_generation()
        except Exception as exc:  # noqa: BLE001 - 导出校验失败需上报界面
            self._fail("第 {} 代导出失败：{}".format(self.solver.gen, exc))
            return
        try:
            self._submit(task_id, request)
        except Exception as exc:  # noqa: BLE001
            self._fail("第 {} 代提交 A 侧计算失败：{}".format(
                self.solver.gen, exc))

    # ---------------- 启动 / 控制 ----------------
    def start_from_generation(self, task_id=None):
        """从已导出的第 0 代开始接管（生产模式）。

        若 ``task_id`` 给定，则等待该代响应；否则立即导出并提交第 0 代。
        """
        self._paused = False
        self.result = None
        self.stop_reason = ""
        if task_id:
            self.current_task_id = task_id
            self._started_at = time.monotonic()
            self._set_state(STATE_WAIT_A, "第 0 代已导出，等待 A 侧 M4 计算")
        else:
            self._export_and_submit()

    def run_sync(self, max_generations=None):
        """离线同步模式：导出 → submit（须同步写回响应）→ 回填 → 进化。

        用于测试或本地 mock 验证；``submit`` 返回后本方法直接扫描交换目录。
        """
        self._sync = True
        self._paused = False
        self.result = None
        self.stop_reason = ""
        start_gen = self.solver.gen
        self._limit_gen = (start_gen + int(max_generations)
                           if max_generations is not None else None)
        try:
            if self.state == STATE_IDLE:
                self._export_and_submit()
            while self.is_running():
                if self.response_timeout_s is not None and self._started_at:
                    if time.monotonic() - self._started_at > self.response_timeout_s:
                        self._fail(
                            "第 {} 代等待 A 侧响应超时".format(self.solver.gen),
                            resumable=True,
                        )
                        break
                snapshot = build_snapshot(
                    self.current_task_id, self.exchange_dir, self.fitness_config)
                self._handle_snapshot(snapshot)
        finally:
            self._limit_gen = None
        return self.result

    def pause(self):
        if self.is_running():
            self._paused = True
            self._set_state(STATE_PAUSED, "已暂停，当前代结果到达后不再继续")

    def resume(self):
        if self.state == STATE_PAUSED:
            self._paused = False
            self._set_state(STATE_WAIT_A, "已恢复，继续等待当前代结果")
            if self._sync:
                self.run_sync()
        elif self.can_resume:
            self._paused = False
            self._resumable = False
            self.stop_reason = ""
            self._started_at = time.monotonic()
            self._set_state(
                STATE_WAIT_A,
                "已恢复，继续等待第 {} 代结果".format(self.solver.gen),
            )
            if self._sync:
                self.run_sync()

    def stop(self):
        if self.is_running() or self.state == STATE_PAUSED:
            self._paused = False
            self._set_state(STATE_IDLE, "已停止自动优化")

    def check_timeout(self):
        """供生产模式 QTimer 周期性调用，避免无限等待 A 侧回包。"""
        if (self.state == STATE_WAIT_A and self.response_timeout_s is not None
                and self._started_at
                and time.monotonic() - self._started_at > self.response_timeout_s):
            self._fail("第 {} 代等待 A 侧响应超时（{} s）".format(
                self.solver.gen, self.response_timeout_s), resumable=True)

    def abort(self, message, *, resumable=False):
        """由外部计算通道调用：当前代等待失败时终止（可保留继续运行资格）。"""

        if self.is_running():
            self._fail(str(message), resumable=resumable)

    # ---------------- 响应处理 ----------------
    def on_snapshot(self, snapshot):
        """生产模式入口：监控页每次扫描到快照时回调。"""
        if self._sync:
            return
        if snapshot.task_id != self.current_task_id:
            return
        if (
            self.can_resume
            and snapshot.found_response
            and snapshot.progress >= 1.0
        ):
            # 超时或连接失败后 A 侧仍可能把本代结果算完。监控未停时，
            # 发现完整终态回包就自动恢复当前代，复用现有结果继续进化。
            self._paused = False
            self._resumable = False
            self.stop_reason = ""
            self._started_at = time.monotonic()
            self._set_state(
                STATE_WAIT_A,
                "检测到第 {} 代已完成回包，继续处理".format(self.solver.gen),
            )
        if not self.is_running():
            return
        self.check_timeout()
        if self.state == STATE_WAIT_A:
            self._handle_snapshot(snapshot)

    def _handle_snapshot(self, snapshot):
        if self.state != STATE_WAIT_A or snapshot.task_id != self.current_task_id:
            return
        if not snapshot.found_response or snapshot.progress < 1.0:
            return
        if snapshot.total == 0:
            self._fail("第 {} 代响应无 case 明细".format(self.solver.gen))
            return
        try:
            response = json.loads(
                Path(snapshot.response_path).read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self._fail("第 {} 代响应 JSON 解析失败：{}".format(
                self.solver.gen, exc))
            return

        self._set_state(STATE_APPLYING, "回填第 {} 代响应".format(self.solver.gen))
        applied = self.solver.apply_response(response)
        if applied["applied"] == 0:
            self._fail("第 {} 代全部计算失败，无法继续进化".format(self.solver.gen))
            return

        summary = {
            "gen": self.solver.gen,
            "task_id": snapshot.task_id,
            "applied": applied["applied"],
            "failed": applied["failed"],
            "best": (self.solver.best_individual().fitness
                     if self.solver.best_individual() else float("inf")),
            "front_size": len(self.solver.pareto_front()),
        }
        self.generation_done.emit(summary)

        reason = self._stop_reason()
        if reason:
            self.finish(reason)
            return
        if self._paused:
            self._set_state(STATE_PAUSED, "已暂停，当前代结果已回填")
            return

        self._set_state(STATE_EVOLVING, "第 {} 代进化".format(self.solver.gen))
        try:
            self.solver.step()
        except Exception as exc:  # noqa: BLE001
            self._fail("第 {} 代进化失败：{}".format(self.solver.gen, exc))
            return
        try:
            self.save_checkpoint()
        except Exception:  # noqa: BLE001 - 检查点失败不应中断优化
            pass
        reason = self._stop_reason()
        if reason:
            self.finish(reason)
            return
        self._export_and_submit()

    def _stop_reason(self):
        if self._limit_gen is not None and self.solver.gen >= self._limit_gen:
            return "达到指定代数 {}".format(self._limit_gen)
        if self.solver.gen >= self.solver.max_gen:
            return "达到最大代数 {}".format(self.solver.max_gen)
        return early_stop_reason(self.solver.best_history,
                                 self.early_stop_patience,
                                 self.early_stop_rel)

    def _fail(self, message, *, resumable=False):
        self._resumable = bool(resumable)
        self.stop_reason = message
        self._set_state(STATE_FAILED, message)
        self.failed.emit(message)

    # ---------------- 推荐方案 ----------------
    def finish(self, reason=None):
        """终止并产出「推荐方案（力学好且墩最少）/ 力学最优 / 支墩最少」三方案。"""
        reason = reason or self._stop_reason() or "自动优化结束"
        front = self.solver.pareto_front()
        if not front:
            self._fail("没有可用适应度的 Pareto 解，无法给出推荐方案")
            return None
        candidates = self.solver.evaluated_individuals()
        finite = [ind for ind in candidates if math.isfinite(ind.fitness)]
        if not finite:
            self._fail("没有已评价的可行个体，无法给出推荐方案")
            return None
        best = min(finite, key=lambda ind: (ind.fitness, ind.pier_count))
        min_pier = min(finite, key=lambda ind: (ind.pier_count, ind.fitness))
        items = choose_recommendations(
            front, best, min_pier,
            candidates=candidates,
            fitness_rel_tol=self.fitness_rel_tol,
        )
        payload = {
            "batch_id": self.batch_id,
            "finished_at": datetime.now().isoformat(timespec="seconds"),
            "generations": self.solver.gen,
            "stop_reason": reason,
            "fitness_rel_tol": self.fitness_rel_tol,
            "spacing_tol": getattr(self.solver, "spacing_tol", None),
            # 近似结构抑制阈值（两种布置模式共用）
            "similarity_gap": getattr(self.solver, "similarity_gap", None),
            # 布置方式留痕：等分模式保持 uniform，非等分模式记录四项安全阀 / 算子参数
            "layout_mode": getattr(self.solver, "layout_mode", "uniform"),
            "gap_ratio_max": (getattr(self.solver, "gap_ratio_max", None)
                              if getattr(self.solver, "variable_spacing", False)
                              else None),
            "max_gap": (getattr(self.solver, "max_gap", None)
                        if getattr(self.solver, "variable_spacing", False)
                        else None),
            "dirichlet_alpha": (getattr(self.solver, "dirichlet_alpha", None)
                                if getattr(self.solver, "variable_spacing", False)
                                else None),
            "skew_sigma": (getattr(self.solver, "skew_sigma", None)
                           if getattr(self.solver, "variable_spacing", False)
                           else None),
            "pool_warnings": list(getattr(self.solver, "pool_warnings", [])),
            "relaxation": {
                "n_min_adjusted": bool(
                    getattr(self.solver, "n_min_adjusted", False)),
                "wide_empty_relaxed": bool(
                    getattr(self.solver, "wide_empty_relaxed", False)),
                "tol_relaxed": bool(
                    getattr(self.solver, "spacing_tol_relaxed", False)),
                "empty_segments": list(
                    (getattr(self.solver, "_pool_meta", None) or {})
                    .get("empty_segments", [])),
            },
            "fitness_config": self.fitness_config,
            "permanent_piers": self.permanent_piers,
            "schemes": [
                scheme_dict(label, ind, why, self.permanent_piers,
                            getattr(self.solver, "anchor_xs", None))
                for label, ind, why in items
            ],
            "front_summary": [
                {"pier_count": ind.pier_count, "fitness": round(ind.fitness, 6)}
                for ind in front
            ],
            "best_history": [round(v, 6) if math.isfinite(v) else None
                             for v in self.solver.best_history],
        }
        try:
            _atomic_write_json(self.recommendation_path, payload)
        except Exception as exc:  # noqa: BLE001
            self._fail("推荐方案写盘失败：{}".format(exc))
            return None
        self.result = payload
        self.stop_reason = reason
        self._set_state(STATE_FINISHED, reason)
        self.finished.emit(payload)
        return payload

    def export_report(self, path, fmt="json"):
        if not self.current_task_id:
            raise ValueError("尚无已提交的代任务")
        snapshot = build_snapshot(
            self.current_task_id, self.exchange_dir, self.fitness_config)
        return export_report(snapshot, str(path), fmt)


__all__ = [
    "STATE_IDLE", "STATE_EXPORTING", "STATE_WAIT_A", "STATE_APPLYING",
    "STATE_EVOLVING", "STATE_FINISHED", "STATE_PAUSED", "STATE_FAILED",
    "DEFAULT_FITNESS_REL_TOL", "early_stop_reason",
    "select_preferred_candidate", "choose_recommendations", "scheme_dict",
    "OptimizationController",
]
