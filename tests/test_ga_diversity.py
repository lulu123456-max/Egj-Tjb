# -*- coding: utf-8 -*-
"""初代多样性与双目标精英保留测试。

使用用户实测的永久墩锚点（x=226.228 / 387.574）复现 4 组 × 3 代小种群
场景，验证初代去重、按列数分层取样与双目标精英保优的效果。
"""
from __future__ import annotations

import os
import sys
import unittest
from collections import Counter
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.CoordinateGeneration.grid_modeling.grid_model import GridModel  # noqa: E402
from src.CoordinateGeneration.grid_modeling.grid_widget import GridTab  # noqa: E402
from src.CoordinateGeneration.optimization.ga import GeneticSolver  # noqa: E402
from src.midas_opt.contracts import SCHEMA_VERSION, STRESS_UNIT  # noqa: E402

ANCHORS = [0.712909, 226.228, 387.574, 400.0]
PERMANENTS = [
    {"x": 226.228, "y": -15.8, "pier_type": "permanent"},
    {"x": 387.574, "y": -15.8, "pier_type": "permanent"},
]

MECHANICS = {
    "guide_beam": {
        "combined_stress_max_abs_mpa": {"value": 180.0},
        "shear_stress_max_abs_mpa": {"value": 120.0},
    },
    "main_girder": {
        "main_arch": {
            "combined_stress_max_abs_mpa": {"value": 200.0},
            "shear_stress_max_abs_mpa": {"value": 90.0},
        },
        "tie_beam": {
            "combined_stress_max_abs_mpa": {"value": 150.0},
            "shear_stress_max_abs_mpa": {"value": 100.0},
        },
    },
}


def _make_solver(pop_size=4, max_gen=3, seed=42, n_max=12, elite=2,
                 spacing_tol=8.0):
    # 注：2 m 容许值下该实测场景仅 2 种可行结构（宽段均布墩、第 3 段
    # 宽 11.9 m 几何上放不下临时墩），无法验证多样性算子；放宽容许值后
    # 混合可行池扩充到 10 种，与界面提示的行为一致。
    grid = GridModel(0.0, -30.0, 400.0, 60.0, grid_size=1.0)
    ga = dict(pop_size=pop_size, max_gen=max_gen, min_spacing=10.0,
              n_min=3, n_max=n_max, spacing_tol=spacing_tol, y_amp=15.8,
              elite=elite, pc=0.9, pm=1.0, seed=seed)
    return GeneticSolver(grid, ga=ga, permanent_piers=PERMANENTS), grid


def _assign_proxy_fitness(solver):
    """代理力学适应度：列数偏离 8 越远越差，且每代略有扰动。"""
    for i, ind in enumerate(solver.pop):
        ind.fitness = 1.0 + 0.25 * abs(len(ind.xs) - 8) + 0.01 * i
        ind.feasible = True


def _build_response(task_id, results):
    """构造符合 Spec 的 AnalysisResponse 信封。"""
    return {
        "schema_version": SCHEMA_VERSION,
        "message_type": "AnalysisResponse",
        "task_id": task_id,
        "project_id": "TEST",
        "sender": "A",
        "receiver": "B",
        "created_at": "2026-12-23T15:00:00",
        "status": "completed",
        "units": {"stress": STRESS_UNIT},
        "results": results,
        "failed_case_ids": [],
        "error": None,
    }


class TestInitialPopulationDiversity(unittest.TestCase):
    def test_init_population_forced_unique_and_multi_column(self):
        """4 组小种群初代不应重复，且不能集中在单一列数。"""
        for seed in (42, 7, 2026):
            solver, _ = _make_solver(pop_size=4, seed=seed)
            sigs = {ind.signature() for ind in solver.pop}
            totals = {len(ind.xs) for ind in solver.pop}
            self.assertEqual(len(sigs), 4, "seed={} 初代出现重复布局".format(seed))
            self.assertGreaterEqual(len(totals), 3,
                                    "seed={} 初代列数过于集中: {}".format(seed, totals))

    def test_init_stratified_covers_all_column_levels(self):
        """种群规模足够时，每个合法列数在初代都有代表。"""
        solver, _ = _make_solver(pop_size=16, seed=42)
        pool_totals = {c["total"] for c in solver.anchor_allocations}
        pop_totals = {len(ind.xs) for ind in solver.pop}
        self.assertEqual(pop_totals, pool_totals)
        pool_counts = {tuple(c["counts"]) for c in solver.anchor_allocations}
        pop_counts = {tuple(solver._counts_of(ind)) for ind in solver.pop}
        self.assertEqual(len(pop_counts), len(pool_counts))

    def test_pool_exhausted_fallback_stays_legal(self):
        """池候选少于种群规模时，补足个体仍必须合法。"""
        solver, grid = _make_solver(pop_size=16, seed=42)
        self.assertEqual(solver.repair_failures, 0)
        for ind in solver.pop:
            self.assertTrue(solver._is_valid_counts(solver._counts_of(ind)))

    def test_global_resample_stratified_without_front_bias(self):
        """全局重采样应覆盖各列数，而非被池前部指数权重垄断。"""
        solver, _ = _make_solver(pop_size=8, seed=42)
        pool = solver.anchor_allocations
        front_counts = {tuple(c["counts"]) for c in pool[:max(1, len(pool) // 5)]}
        counts = []
        for _ in range(200):
            ind = solver.pop[0]
            solver._mutate_global(ind)
            counts.append(tuple(solver._counts_of(ind)))
        totals = {sum(c) - len(ANCHORS) + 1 for c in counts}
        self.assertGreaterEqual(len(totals), 5)
        front_ratio = sum(c in front_counts for c in counts) / float(len(counts))
        self.assertLess(front_ratio, 0.60,
                        "全局重采样仍偏向池前部: {:.2f}".format(front_ratio))


class TestDualObjectiveElites(unittest.TestCase):
    def test_step_keeps_best_mechanics_and_min_pier(self):
        """elite>=2 时力学最优与支墩最少各留 1 个。"""
        solver, _ = _make_solver(pop_size=6, elite=2, seed=11)
        by_count = sorted(solver.pop, key=lambda ind: len(ind.xs))
        fewest = by_count[0]
        most = by_count[-1]
        # 力学最优设为列数最多者；支墩最少设为列数最少者
        for i, ind in enumerate(solver.pop):
            ind.fitness = 10.0 - i * 0.1
            ind.feasible = True
        most.fitness = 0.5
        fewest.fitness = 8.0
        expected = {most.signature(), fewest.signature()}

        solver.step()
        kept = {ind.signature() for ind in solver.pop[:2]}
        self.assertEqual(kept, expected)

    def test_step_single_elite_keeps_best_mechanics(self):
        """elite=1 时仅保留力学最优，保持向后兼容。"""
        solver, _ = _make_solver(pop_size=6, elite=1, seed=11)
        best = max(solver.pop, key=lambda ind: len(ind.xs))
        for i, ind in enumerate(solver.pop):
            ind.fitness = 10.0 - i * 0.1
            ind.feasible = True
        best.fitness = 0.5
        solver.step()
        self.assertEqual(solver.pop[0].signature(), best.signature())

    def test_elite_copies_keep_evaluated_case_identity(self):
        """精英只是已评价个体的副本，不能换成未提交计算的下一代编号。"""
        solver, _ = _make_solver(pop_size=6, elite=2, seed=11)
        solver.gen = 2
        by_count = sorted(solver.pop, key=lambda ind: len(ind.xs))
        fewest = by_count[0]
        most = by_count[-1]
        for i, ind in enumerate(solver.pop):
            ind.case_base = "G0002"
            ind.index = i + 1
            ind.fitness = 10.0 - i * 0.1
            ind.feasible = True
        most.fitness = 0.5
        fewest.fitness = 8.0
        expected = {
            (most.case_base, most.index),
            (fewest.case_base, fewest.index),
        }

        solver.step()

        finite = [ind for ind in solver.pop if isinstance(ind.fitness, float)
                  and ind.fitness < float("inf")]
        self.assertEqual(len(finite), 2)
        self.assertEqual(
            {(ind.case_base, ind.index) for ind in finite}, expected)
        self.assertTrue(all(
            ind.case_base == "G0003"
            for ind in solver.pop
            if ind.fitness == float("inf")
        ))

    def test_small_population_does_not_collapse_to_single_layout(self):
        """4 组 × 3 代下不再塌缩为单一列数/单一布局。"""
        for seed in (42, 7):
            solver, _ = _make_solver(pop_size=4, max_gen=3, seed=seed)
            for _ in range(2):
                _assign_proxy_fitness(solver)
                solver.step()
                sigs = {ind.signature() for ind in solver.pop}
                totals = {len(ind.xs) for ind in solver.pop}
                self.assertGreaterEqual(len(sigs), 2,
                                        "seed={} 出现单布局塌缩".format(seed))
                self.assertGreaterEqual(len(totals), 2,
                                        "seed={} 出现单列数塌缩".format(seed))


class TestNoSimilarLayouts(unittest.TestCase):
    """抑制「类似方案」：轮转补足、导出去重、子代近似替换。"""

    def test_pool_exhausted_rotates_usage_evenly(self):
        """可行池耗尽时，重复应均匀摊到各方案，而不是集中到同一个。"""
        solver, _ = _make_solver(pop_size=12, seed=42)
        solver.anchor_allocations = solver.anchor_allocations[:3]
        solver.init_population()
        counts = Counter(tuple(solver._counts_of(ind)) for ind in solver.pop)
        self.assertEqual(len(counts), 3)
        self.assertLessEqual(max(counts.values()) - min(counts.values()), 1,
                             "池耗尽后重复未均摊: {}".format(dict(counts)))

    def test_init_prefers_structurally_different(self):
        """初代应覆盖尽量多的可行结构，且同一方案不被反复生成。"""
        solver, _ = _make_solver(pop_size=16, seed=42)
        counts = Counter(tuple(solver._counts_of(ind)) for ind in solver.pop)
        pool_size = len(solver.anchor_allocations)
        self.assertGreaterEqual(len(counts), min(16, pool_size),
                                "初代未覆盖全部可行结构")
        self.assertLessEqual(max(counts.values()), 2,
                             "同一方案被重复生成过多: {}".format(
                                 dict(sorted(counts.items()))))

    def test_export_dedups_identical_layouts(self):
        """坐标完全相同的个体只提交一次给 A 侧。"""
        solver, _ = _make_solver(pop_size=8, seed=42)
        solver.pop[1]._set_xs(solver.pop[0].xs)
        req = solver.export_population(generation=0, task_id="T-DUP")
        unique = len({ind.signature() for ind in solver.pop})
        self.assertEqual(len(req["cases"]), unique)
        self.assertEqual(len(solver._duplicate_alias), solver.pop_size - unique)

    def test_alias_individual_reuses_primary_result(self):
        """别名个体回填时复用主 case 结果，适应度完全一致。"""
        solver, _ = _make_solver(pop_size=8, seed=42)
        solver.pop[1]._set_xs(solver.pop[0].xs)
        req = solver.export_population(generation=0, task_id="T-DUP2")
        results = [{"case_id": case["case_id"], "status": "success",
                    "mechanics": MECHANICS} for case in req["cases"]]
        applied = solver.apply_response(_build_response("T-DUP2", results))
        self.assertEqual(applied["applied"], solver.pop_size)
        self.assertEqual(applied["missing"], [])
        alias_case = next(iter(solver._duplicate_alias))
        primary_case = solver._duplicate_alias[alias_case]
        alias_fit = solver.pop[solver._case_to_index[alias_case]].fitness
        primary_fit = solver.pop[solver._case_to_index[primary_case]].fitness
        self.assertAlmostEqual(alias_fit, primary_fit, places=9)

    def test_suppress_similar_replaces_identical_structure(self):
        """子代与已有个体结构完全相同时应换成差异更大的结构。"""
        solver, _ = _make_solver(pop_size=8, seed=42)
        # 真实流程中子代是新个体；用副本避免与参照个体共用同一对象引用
        child = solver._clone(solver.pop[0])
        original = solver._struct_key(child)
        out = solver._suppress_similar(child, [solver.pop[0]])
        self.assertIsNotNone(out)
        self.assertNotEqual(solver._struct_key(out), original)
        self.assertGreaterEqual(
            solver._layout_distance(out, solver.pop[0]),
            solver.similarity_gap - 1e-9)

    def test_step_keeps_structural_diversity(self):
        """连续进化后，同一结构不应在种群中被反复生成。"""
        solver, _ = _make_solver(pop_size=12, max_gen=4, seed=42)
        for _ in range(3):
            _assign_proxy_fitness(solver)
            solver.step()
            counts = Counter(tuple(solver._counts_of(ind))
                             for ind in solver.pop)
            self.assertLessEqual(max(counts.values()), 3,
                                 "子代出现过多相同结构: {}".format(
                                     dict(sorted(counts.items()))))


class TestHybridNoEmptyWideSegments(unittest.TestCase):
    """混合可行池：宽段不空、扫描法主选 + 全枚举补充、重复解不浪费 MIDAS。"""

    def test_hybrid_pool_has_scan_primary_and_enum_supplement(self):
        solver, _ = _make_solver(pop_size=12, spacing_tol=8.0)
        self.assertGreater(solver.scan_count, 0)
        self.assertGreater(solver.enum_only, 0)
        self.assertEqual(solver.structure_count, len(solver.anchor_allocations))
        self.assertIn("可行布墩结构", solver.pool_hint)
        has_alt = solver._segment_has_alt()
        self.assertEqual(has_alt, [True, True, False],
                         "前两段可布墩，第 3 段宽 11.9 m 几何上放不下")
        for cand in solver.anchor_allocations:
            for i, k in enumerate(cand["counts"]):
                if has_alt[i]:
                    self.assertGreaterEqual(k, 2, "可布墩宽段被置空")
            self.assertLessEqual(cand["support_spread"], 8.0 + 1e-4)

    def test_tight_tolerance_never_empties_wide_segment_and_hints(self):
        solver, _ = _make_solver(pop_size=4, spacing_tol=2.0)
        self.assertEqual(solver.structure_count, 2)
        self.assertFalse(solver.wide_empty_relaxed)
        self.assertFalse(solver.spacing_tol_relaxed)
        self.assertTrue(solver.diversity_hint)
        self.assertIn("仅提交一次", solver.diversity_hint)
        for ind in solver.pop:
            counts = tuple(solver._counts_of(ind))
            self.assertEqual(counts[2], 1, "第 3 段几何过窄，自然置空")
            self.assertGreaterEqual(counts[0], 2)
            self.assertGreaterEqual(counts[1], 2)
        # 仅 2 种结构时导出必须去重，避免重复提交 MIDAS
        req = solver.export_population(generation=0, task_id="T-TIGHT")
        self.assertEqual(len(req["cases"]), 2)
        self.assertEqual(len(solver._duplicate_alias), solver.pop_size - 2)

    def test_population_and_steps_cover_every_wide_segment(self):
        solver, _ = _make_solver(pop_size=8, spacing_tol=8.0)
        has_alt = solver._segment_has_alt()

        def _assert_covered(ind):
            for i, k in enumerate(solver._counts_of(ind)):
                if has_alt[i]:
                    self.assertGreaterEqual(k, 2)

        for ind in solver.pop:
            _assert_covered(ind)
        for _ in range(2):
            _assign_proxy_fitness(solver)
            solver.step()
            for ind in solver.pop:
                _assert_covered(ind)

    def test_forced_empty_wide_segment_reports_hint(self):
        """列数上限使任何方案都无法覆盖所有可布墩段时，放宽并明确提示。"""
        grid = GridModel(0.0, -30.0, 100.0, 60.0, grid_size=1.0)
        for x, y in [(30.0, 15.8), (30.0, -15.8),
                     (60.0, 15.8), (60.0, -15.8)]:
            grid.add_permanent_pier(x, y)
        # 三段均可布墩，最少需 3 列；把最大列数压到 2 即被迫出现空段
        solver = GeneticSolver(grid, ga=dict(
            pop_size=4, max_gen=3, min_spacing=10.0, n_min=1, n_max=2,
            spacing_tol=8.0, y_amp=15.8, seed=11))
        self.assertTrue(solver.wide_empty_relaxed)
        self.assertTrue(solver._segment_has_alt())
        self.assertIn("无法布设临时墩", solver.column_hint)
        self.assertTrue(solver.pool_warnings)
        self.assertNotIn("每个可布墩区段均有临时墩", solver.pool_hint)
        self.assertIn("已自动放宽", solver.pool_hint)
        from src.CoordinateGeneration.grid_modeling.grid_model import pool_warnings
        self.assertEqual(
            pool_warnings({
                "wide_empty_relaxed": True,
                "empty_segments": [1],
                "tol_relaxed": True,
                "spacing_tol": 10.0,
                "min_spread": 141.94,
            }),
            ["相邻支承间距极差容许值 10.00 m 无可行解，"
             "已自动放宽（当前最优极差 141.94 m）",
             "第 2 段受段宽、禁区或永久墩避让限制无法布设临时墩，"
             "已放宽为该段不布墩"])

    def test_relaxation_requires_confirmation_in_auto_mode(self):
        """自动优化模式下遇到约束降级必须弹窗确认，选「否」不启动。"""
        import tempfile
        from unittest.mock import patch
        from PyQt5.QtWidgets import QMessageBox
        from src.CoordinateGeneration.grid_modeling import grid_widget
        from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer

        grid = GridModel(0.0, -30.0, 100.0, 60.0, grid_size=1.0)
        grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
        for x, y in [(30.0, 15.8), (30.0, -15.8),
                     (60.0, 15.8), (60.0, -15.8)]:
            grid.add_permanent_pier(x, y)
        tab = GridTab()
        self.addCleanup(tab.close)
        tab.grid = grid
        tab.affine = grid.affine
        tab.auto_optimize_enabled = True
        tab.sp_nmin.setValue(1)
        tab.sp_nmax.setValue(2)
        tab.sp_pop.setValue(4)
        tab.sp_spacing_tol.setValue(8.0)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(grid_widget.QMessageBox, "warning",
                              return_value=QMessageBox.No) as warn, \
                    patch.object(grid_widget.QMessageBox, "question",
                                 return_value=QMessageBox.No), \
                    patch.object(grid_widget, "export_analysis_request") as exp, \
                    patch.object(grid_widget, "default_exchange_dir",
                                 return_value=Path(tmp)):
                tab.generate_initial_population()
            self.assertTrue(warn.called)
            self.assertIn("约束自动放宽", warn.call_args[0][2])
            self.assertIn("已放宽为该段不布墩", warn.call_args[0][2])
            self.assertFalse(exp.called)
            self.assertIsNone(tab.solver)
            self.assertIn("已取消", tab.lbl_info.text())


class TestCandidateButtonHybridPool(unittest.TestCase):
    """「生成候选点位」实现应与遗传算法共用同一套混合可行池与提示。"""

    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def _grid(self):
        return GridModel(0.0, -30.0, 400.0, 60.0, grid_size=1.0)

    def test_combination_points_use_same_hybrid_pool_as_ga(self):
        grid = self._grid()
        for tol in (2.0, 8.0):
            info = {}
            pts = grid.combination_candidate_points(
                y_amp=15.8, min_spacing=10.0, min_x_count=3, max_x_count=12,
                spacing_tol=tol, permanent_piers=PERMANENTS, out=info)
            solver = GeneticSolver(grid, ga=dict(
                pop_size=4, max_gen=3, min_spacing=10.0, n_min=3, n_max=12,
                spacing_tol=tol, y_amp=15.8, seed=42),
                permanent_piers=PERMANENTS)
            self.assertTrue(pts)
            self.assertEqual(info["segment_counts"],
                             solver.anchor_allocations[0]["counts"])
            self.assertAlmostEqual(
                info["support_spread"],
                solver.anchor_allocations[0]["support_spread"], places=6)
            self.assertLessEqual(info["support_spread"], tol + 1e-4)
            self.assertIn("可行布墩结构", info["pool_hint"])
            self.assertEqual(
                info["pool_meta"]["scan_count"],
                sum(1 for c in solver.anchor_allocations if c["scan"]))
            self.assertFalse(info["wide_empty_relaxed"])
            self.assertEqual(info["empty_segments"], [])
            xs = sorted({round(x, 6) for x, _ in pts})
            self.assertGreater(sum(1 for x in xs if x < 226.228), 0)
            self.assertGreater(
                sum(1 for x in xs if 226.228 < x < 387.574), 0)
            self.assertLessEqual(len(xs), 12)

        variants = set()
        for idx in range(8):
            info = {}
            grid.combination_candidate_points(
                y_amp=15.8, min_spacing=10.0, min_x_count=3, max_x_count=12,
                spacing_tol=8.0, permanent_piers=PERMANENTS, out=info,
                variant_index=idx)
            variants.add(info["segment_counts"])
        self.assertGreater(len(variants), 3)

    def test_candidate_points_show_hybrid_pool_hint(self):
        from src.CoordinateGeneration.grid_modeling import grid_widget
        from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer

        grid = self._grid()
        grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
        tab = grid_widget.GridTab()
        tab.grid = grid
        tab.affine = grid.affine
        tab.scene.addItem(tab.hover_item)
        for p in PERMANENTS:
            grid.add_permanent_pier(p["x"], p["y"])
        orig_info = grid_widget.QMessageBox.information
        orig_warning = grid_widget.QMessageBox.warning
        grid_widget.QMessageBox.information = staticmethod(lambda *a, **k: None)
        grid_widget.QMessageBox.warning = staticmethod(lambda *a, **k: None)
        try:
            tab.sp_nmax.setValue(12)
            tab.sp_spacing_tol.setValue(8.0)
            tab.random_points()
            text = tab.lbl_info.text()
            self.assertIn("可行布墩结构", text)
            self.assertIn("分段等距主选", text)
            self.assertIn("全枚举补充", text)
            self.assertIn("全线相邻支承间距极差", text)
        finally:
            grid_widget.QMessageBox.information = orig_info
            grid_widget.QMessageBox.warning = orig_warning
            tab.close()


class TestDefaultsAndLegacy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_ui_default_population_scale(self):
        tab = GridTab()
        self.assertEqual(tab.sp_pop.value(), 16)
        self.assertEqual(tab.sp_elite.value(), 2)
        self.assertIn("双目标", tab.sp_elite.toolTip())

    def test_no_permanent_legacy_init_unique(self):
        grid = GridModel(0.0, -30.0, 120.0, 60.0, grid_size=1.0)
        solver = GeneticSolver(grid, ga=dict(
            pop_size=6, max_gen=3, min_spacing=10.0, n_min=3,
            n_max=8, y_amp=15.8, seed=42))
        self.assertEqual(
            len({ind.signature() for ind in solver.pop}), solver.pop_size)


if __name__ == "__main__":
    unittest.main()
