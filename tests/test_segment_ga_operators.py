# -*- coding: utf-8 -*-
"""段级算子单测：段基因 counts、段级可行表、保优 + 探索分级交叉变异。

覆盖：
1. xs 与段基因 counts 无损互推；
2. 段级可行表对最小间距、禁布格、永久墩欧氏距离的分解校验；
3. 临时墩间距差容许值（spacing_tol）过滤、无可行解时自动放宽排序；
4. 段级均匀 / 两点 / 插值交叉子代合法；
5. k±1、段内相位微移、邻段重采样、全局重采样四类变异合法，
   相位微移保持段内等距且不超容许值；
6. 探索概率随代数由 0.20 退火至 0.05；
7. 含禁区场景 step() 后子代 100% 合法（无违规个体、不破坏分段结构）；
8. UI「临时墩间距差容许值」参数与 _collect_ga_params 联动；
9. 无永久墩保持原有等间距路径。
"""
from __future__ import annotations

import math
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.grid_modeling.grid_model import (  # noqa: E402
    GridModel,
    anchor_bounds,
    anchor_candidate_xs,
    anchor_feasible_allocations,
    anchor_scan_allocations,
    anchor_segment_table,
    anchor_x_columns,
    decode_anchor_counts,
    support_spacing_stats,
)
from src.CoordinateGeneration.optimization.ga import (  # noqa: E402
    GeneticSolver,
    Individual,
    check_layout,
)

PERMS = [(30.0, 15.8), (30.0, -15.8), (60.0, 15.8), (60.0, -15.8)]
Y_AMP = 15.8
MS = 10.0


def _grid(forbid=(), perms=PERMS):
    grid = GridModel(0.0, -30.0, 100.0, 60.0, 1.0)
    for x, y in perms:
        grid.add_permanent_pier(x, y)
    for x, y in forbid:
        grid.mark_world_point(x, y, True)
    return grid


def _anchors(grid):
    return anchor_bounds(
        0.5, 99.5, anchor_x_columns(grid.permanent_piers))


def _ga(**overrides):
    param = dict(
        pop_size=8, max_gen=4, elite=2, pc=0.9, pm=1.0, p_count=0.3,
        n_min=2, n_max=8, min_spacing=MS, spacing_tol=2.0,
        y_amp=Y_AMP, sigma_x=4.0, seed=11,
    )
    param.update(overrides)
    return param


class TestSegmentGeneAndFeasiblePool(unittest.TestCase):
    def test_decode_and_rebuild_counts(self):
        grid = _grid()
        anchors = _anchors(grid)
        self.assertEqual(anchors, [0.5, 30.0, 60.0, 99.5])
        xs = anchor_candidate_xs(anchors, (2, 3, 3))
        self.assertEqual(len(xs), 5)
        self.assertEqual(decode_anchor_counts(xs, anchors), (2, 3, 3))
        self.assertEqual(
            anchor_candidate_xs(anchors, decode_anchor_counts(xs, anchors)),
            xs)
        # 段内临时墩数 = k - 1：S1 1 列、S2 2 列、S3 2 列
        self.assertEqual(len([x for x in xs if 0.5 < x < 30.0]), 1)
        self.assertEqual(len([x for x in xs if 30.0 < x < 60.0]), 2)
        self.assertEqual(len([x for x in xs if 60.0 < x < 99.5]), 2)

    def test_segment_table_marks_min_spacing_and_forbidden(self):
        grid = _grid(forbid=[(45.0, 15.8)])
        anchors = _anchors(grid)
        table = anchor_segment_table(
            grid, anchors, Y_AMP, MS, grid.permanent_piers)
        # S1 宽 29.5：floor(29.5/10)=2 -> k ∈ {1,2}
        self.assertEqual(sorted(table[0]), [1, 2])
        # S2 宽 30：k=2 的点为 45（被禁布格拦截），k=3 的点为 40/50 可行
        self.assertFalse(table[1][2])
        self.assertTrue(table[1][3])
        # S3 宽 39.5：floor(39.5/10)=3
        self.assertEqual(sorted(table[2]), [1, 2, 3])

    def test_feasible_allocations_respect_spacing_tolerance(self):
        grid = _grid()
        anchors = _anchors(grid)
        table = anchor_segment_table(
            grid, anchors, Y_AMP, MS, grid.permanent_piers)
        cands, meta = anchor_feasible_allocations(
            anchors, table, 2, 8, spacing_tol=2.0)
        self.assertTrue(cands)
        self.assertFalse(meta["tol_relaxed"])
        self.assertFalse(meta["adjusted"])
        self.assertFalse(meta["wide_empty_relaxed"])
        self.assertIn((2, 2, 3), [c["counts"] for c in cands])
        self.assertNotIn((2, 3, 3), [c["counts"] for c in cands],
                         "极差 4.75 m 超过容许值 2.0 m，应被过滤")
        # 宽段（本可以布墩的段）不得被置空
        self.assertNotIn((2, 2, 1), [c["counts"] for c in cands],
                         "第 3 段宽 39.5 m 可以布墩，不应被置空")
        for c in cands:
            self.assertEqual(c["empty_wide"], ())
            self.assertGreaterEqual(c["total"], 2)
            self.assertLessEqual(c["total"], 8)
            self.assertLessEqual(c["support_spread"], 2.0 + 1e-4)
            xs = anchor_candidate_xs(anchors, c["counts"])
            self.assertTrue(any(30.0 < x < 60.0 for x in xs),
                            "中间段应始终有临时墩：{}".format(c["counts"]))
            genes = [(x, y) for x in xs for y in (-Y_AMP, Y_AMP)]
            self.assertTrue(check_layout(
                genes, grid, MS,
                permanent_piers=grid.permanent_piers)["valid"])
        # 放宽容许值后列数覆盖多个层级，保证个数目标可探索
        wide, _ = anchor_feasible_allocations(
            anchors, table, 2, 8, spacing_tol=8.0)
        self.assertGreaterEqual(len({c["total"] for c in wide}), 2)
        self.assertGreaterEqual(meta["scan_count"], 1)
        self.assertTrue(anchor_scan_allocations(anchors, table, 2, 8),
                        "扫描法应提供工程上更均匀的分配候选")
        for c in wide:
            self.assertEqual(c["empty_wide"], (),
                             "混合池不应置空可布墩段：{}".format(c["counts"]))

    def test_tolerance_relaxed_when_infeasible(self):
        # 禁布 x=40 使 S2 的 k=3 不可行；容许值 0.01 m 下无可行解，自动放宽
        grid = _grid(forbid=[(40.0, 15.8)])
        anchors = _anchors(grid)
        table = anchor_segment_table(
            grid, anchors, Y_AMP, MS, grid.permanent_piers)
        self.assertFalse(table[1][3])
        cands, meta = anchor_feasible_allocations(
            anchors, table, 2, 8, spacing_tol=0.01)
        self.assertTrue(cands)
        self.assertTrue(meta["tol_relaxed"])
        self.assertFalse(meta["wide_empty_relaxed"])
        spreads = [c["support_spread"] for c in cands]
        self.assertEqual(spreads, sorted(spreads))
        # 宽段不空优先：最小极差来自三段都布墩的 (2, 2, 3)，而非缺段 (2, 2, 1)
        self.assertAlmostEqual(cands[0]["support_spread"], 1.8333, places=3)
        self.assertAlmostEqual(meta["min_spread"], 1.8333, places=3)
        for c in cands:
            self.assertEqual(c["empty_wide"], ())


class TestSegmentCrossover(unittest.TestCase):
    def setUp(self):
        self.grid = _grid()
        self.solver = GeneticSolver(self.grid, ga=_ga())
        self.anchors = self.solver.anchor_xs

    def _ind(self, counts):
        return Individual(anchor_candidate_xs(self.anchors, counts), Y_AMP)

    def test_uniform_crossover_combines_parent_segments(self):
        k1, k2 = (2, 2, 3), (1, 2, 2)
        seen = set()
        for _ in range(60):
            cc1, cc2 = self.solver._uniform_segment_crossover(k1, k2)
            for i, (a, b) in enumerate(zip(k1, k2)):
                if a != b and cc1[i] == b:
                    seen.add("from_p2")
                if a != b and cc1[i] == a:
                    seen.add("from_p1")
            # 每一段必来自双亲之一
            for seg in range(3):
                self.assertIn(cc1[seg], (k1[seg], k2[seg]))
                self.assertIn(cc2[seg], (k1[seg], k2[seg]))
        self.assertEqual(seen, {"from_p1", "from_p2"})
        # 出现非父本的组合（段级重组生效）
        combos = {
            tuple(c)
            for _ in range(30)
            for c in self.solver._uniform_segment_crossover(k1, k2)
        }
        self.assertTrue(combos - {k1, k2},
                        "段级均匀交叉应能产生父本之外的组合")

    def test_two_point_keeps_contiguous_block(self):
        k1, k2 = (2, 2, 3), (1, 3, 2)
        for _ in range(30):
            cc1, cc2 = self.solver._two_point_segment_crossover(k1, k2)
            self.assertEqual(len(cc1), 3)
            for seg in range(3):
                self.assertIn(cc1[seg], (k1[seg], k2[seg]))
                self.assertIn(cc2[seg], (k1[seg], k2[seg]))

    def test_blend_is_integer_and_bounded(self):
        k1, k2 = (2, 2, 3), (1, 2, 2)
        for _ in range(30):
            cc1, cc2 = self.solver._blend_segment_crossover(k1, k2)
            for seg in range(3):
                lo, hi = sorted((k1[seg], k2[seg]))
                self.assertIsInstance(cc1[seg], int)
                self.assertIsInstance(cc2[seg], int)
                self.assertGreaterEqual(cc1[seg], lo)
                self.assertLessEqual(cc1[seg], hi)

    def test_crossover_children_feasible(self):
        p1 = self._ind((2, 2, 3))
        p2 = self._ind((1, 2, 2))
        for _ in range(60):
            c1, c2 = self.solver._crossover(p1, p2)
            for child in (c1, c2):
                self.solver._repair(child)
                res = check_layout(
                    child.genes, self.grid, MS,
                    permanent_piers=self.grid.permanent_piers)
                self.assertTrue(res["valid"], res["violations"])
                spread = support_spacing_stats(
                    child.xs, self.anchors)["spread"]
                self.assertLessEqual(spread, 2.0 + 1e-4)


class TestSegmentMutation(unittest.TestCase):
    def setUp(self):
        self.grid = _grid()
        self.solver = GeneticSolver(self.grid, ga=_ga())
        self.anchors = self.solver.anchor_xs

    def _ind(self, counts=(2, 2, 3)):
        return Individual(anchor_candidate_xs(self.anchors, counts), Y_AMP)

    def _assert_layout_ok(self, ind, expect_spread=True):
        res = check_layout(
            ind.genes, self.grid, MS,
            permanent_piers=self.grid.permanent_piers)
        self.assertTrue(res["valid"], res["violations"])
        spread = support_spacing_stats(ind.xs, self.anchors)["spread"]
        if expect_spread:
            self.assertLessEqual(spread, 2.0 + 1e-4)
        return spread

    def test_count_segment_changes_single_segment(self):
        # 容许值 2 m 下仅 (2,2,3) 一种可行结构，单段 k±1 必然被拒；
        # 放宽容许值后验证局部性（只改一段、宽段不空）。
        solver = GeneticSolver(self.grid, ga=_ga(spacing_tol=8.0))
        hamming1 = 0
        for _ in range(40):
            ind = Individual(anchor_candidate_xs(self.anchors, (2, 2, 3)),
                             Y_AMP)
            solver._mutate_count_segment(ind)
            res = check_layout(ind.genes, self.grid, MS,
                               permanent_piers=self.grid.permanent_piers)
            self.assertTrue(res["valid"], res["violations"])
            self.assertLessEqual(
                support_spacing_stats(ind.xs, self.anchors)["spread"],
                8.0 + 1e-4)
            new_counts = decode_anchor_counts(ind.xs, self.anchors)
            ham = sum(1 for a, b in zip((2, 2, 3), new_counts) if a != b)
            if ham == 1:
                hamming1 += 1
            self.assertLessEqual(ham, 1)
            self.assertTrue(all(k >= 2 for k in new_counts),
                            "宽段不应被减到空段：{}".format(new_counts))
        self.assertGreater(hamming1, 0, "k±1 应产生只改一段的变异")

    def test_phase_shift_keeps_uniformity_and_tolerance(self):
        moved = 0
        for _ in range(40):
            ind = self._ind((2, 2, 3))
            before = list(ind.xs)
            self.solver._mutate_phase(ind)
            self._assert_layout_ok(ind)
            counts = decode_anchor_counts(ind.xs, self.anchors)
            self.assertEqual(counts, (2, 2, 3), "相位微移不应改变段基因")
            if list(ind.xs) != before:
                moved += 1
                # 同一段内各点位移相同（整段平移，段内等距不变）
                rebuilt = anchor_candidate_xs(self.anchors, counts)
                for seg_lo, seg_hi in zip(self.anchors, self.anchors[1:]):
                    seg_deltas = {
                        round(ind.xs[i] - rebuilt[i], 6)
                        for i, x in enumerate(rebuilt)
                        if seg_lo + 1e-6 < x < seg_hi - 1e-6
                    }
                    if seg_deltas:
                        self.assertEqual(len(seg_deltas), 1)
        self.assertGreater(moved, 0, "相位微移应至少产生一次实际位移")

    def test_neighbor_resample_and_global_resample_feasible(self):
        for _ in range(30):
            ind = self._ind((2, 2, 3))
            self.solver._mutate_neighbor_segments(ind)
            self._assert_layout_ok(ind)
            ind2 = self._ind((2, 2, 3))
            self.solver._mutate_global(ind2)
            self._assert_layout_ok(ind2)
            self.assertTrue(self.solver._is_valid_counts(
                decode_anchor_counts(ind2.xs, self.anchors)))

    def test_mutate_entry_feasible_many_times(self):
        for seed in range(10):
            solver = GeneticSolver(self.grid, ga=_ga(seed=seed))
            base = Individual(
                anchor_candidate_xs(solver.anchor_xs, (2, 2, 3)), Y_AMP)
            for _ in range(15):
                ind = Individual(base.xs, Y_AMP)
                solver._mutate(ind)
                res = check_layout(
                    ind.genes, self.grid, MS,
                    permanent_piers=self.grid.permanent_piers)
                self.assertTrue(res["valid"], res["violations"])
                spread = support_spacing_stats(
                    ind.xs, solver.anchor_xs)["spread"]
                self.assertLessEqual(spread, 2.0 + 1e-4)

    def test_exploration_probability_anneals(self):
        solver = GeneticSolver(self.grid, ga=_ga(max_gen=10))
        solver.gen = 0
        self.assertAlmostEqual(solver._exploration_prob(), 0.20, places=9)
        solver.gen = 5
        self.assertAlmostEqual(solver._exploration_prob(), 0.125, places=9)
        solver.gen = 10
        self.assertAlmostEqual(solver._exploration_prob(), 0.05, places=9)
        solver.gen = 33
        self.assertAlmostEqual(solver._exploration_prob(), 0.05, places=9)


class TestSegmentStepSafety(unittest.TestCase):
    def _grid_with_forbidden(self):
        # 在 ±Y 两排各禁一个格，制造必须绕开的等分点
        return _grid(forbid=[(45.0, 15.8), (45.0, -15.8)])

    def test_step_children_all_feasible_under_forbidden(self):
        grid = self._grid_with_forbidden()
        solver = GeneticSolver(grid, ga=_ga(pop_size=12, spacing_tol=6.0))
        self.assertFalse(solver.spacing_tol_relaxed)
        self.assertFalse(solver.wide_empty_relaxed)
        for ind in solver.pop:
            res = check_layout(ind.genes, grid, MS,
                               permanent_piers=solver.permanent_piers)
            self.assertTrue(res["valid"], res["violations"])
        for gen in range(4):
            for ind in solver.pop:
                ind.fitness = 10.0 + ind.pier_count + 0.01 * (ind.xs[0] % 5)
                ind.feasible = True
            solver.step()
            for ind in solver.pop:
                res = check_layout(ind.genes, grid, MS,
                                   permanent_piers=solver.permanent_piers)
                self.assertTrue(res["valid"], res["violations"])
                spread = support_spacing_stats(
                    ind.xs, solver.anchor_xs)["spread"]
                self.assertLessEqual(spread, 6.0 + 1e-4)
                counts = decode_anchor_counts(ind.xs, solver.anchor_xs)
                r2 = check_layout(ind.genes, grid, MS,
                                  permanent_piers=solver.permanent_piers)
                self.assertTrue(r2["x_uniform"])

    def test_step_structure_never_broken(self):
        grid = _grid()
        solver = GeneticSolver(grid, ga=_ga(pop_size=10))
        for gen in range(3):
            for ind in solver.pop:
                ind.fitness = 10.0 + ind.pier_count
                ind.feasible = True
            solver.step()
            for ind in solver.pop:
                counts = decode_anchor_counts(ind.xs, solver.anchor_xs)
                self.assertTrue(solver._is_valid_counts(counts),
                                "个体 counts 应始终属于可行池：{}".format(
                                    counts))
                # 每个实际点要么等于标准等分点，要么是整段平移（相位微移）
                for seg_lo, seg_hi, k in zip(
                        solver.anchor_xs, solver.anchor_xs[1:], counts):
                    std = [seg_lo + j * (seg_hi - seg_lo) / k
                           for j in range(1, k)]
                    std = [round(x, 6) for x in std]
                    actual = [round(x, 6) for x in ind.xs
                              if seg_lo + 1e-6 < x < seg_hi - 1e-6]
                    if not std:
                        self.assertEqual(actual, [])
                        continue
                    self.assertEqual(len(actual), len(std))
                    deltas = {round(a - b, 5) for a, b in zip(actual, std)}
                    self.assertEqual(len(deltas), 1,
                                     "同段内应等距（整体平移）")

    def test_step_fallback_parent_when_repair_fails(self):
        grid = _grid()
        solver = GeneticSolver(grid, ga=_ga(pop_size=6, max_gen=2))
        orig_repair = solver._repair

        def always_fail(ind, max_try=200):
            return False

        solver._repair = always_fail
        for ind in solver.pop:
            ind.fitness = 10.0 + ind.pier_count
            ind.feasible = True
        solver.step()
        self.assertEqual(len(solver.pop), 6, "修复失败时仍应填满种群")
        for ind in solver.pop:
            res = check_layout(ind.genes, grid, MS,
                               permanent_piers=grid.permanent_piers)
            self.assertTrue(res["valid"], res["violations"])
        solver._repair = orig_repair

    def test_fallback_parent_layout_kept_after_failed_mutation(self):
        grid = _grid()
        solver = GeneticSolver(grid, ga=_ga(pop_size=6))
        parent_xs = solver.pop[0].xs
        orig = solver._repair

        def fail_first(ind, max_try=200):
            if tuple(ind.xs) != tuple(parent_xs):
                return False
            return orig(ind, max_try=max_try)

        solver._repair = fail_first
        for ind in solver.pop:
            ind.fitness = 1.0
            ind.feasible = True
        solver.step()
        for ind in solver.pop:
            res = check_layout(ind.genes, grid, MS,
                               permanent_piers=grid.permanent_piers)
            self.assertTrue(res["valid"], res["violations"])
        solver._repair = orig


class TestSpacingTolUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PyQt5.QtWidgets import QApplication
            from src.CoordinateGeneration.qt_runtime import (
                configure_qt_environment)
            configure_qt_environment()
            cls.app = QApplication.instance() or QApplication([])
        except ImportError:
            raise unittest.SkipTest("PyQt5 不可用")

    def test_spacing_tol_spinbox_and_params(self):
        from src.CoordinateGeneration.grid_modeling import grid_widget
        from src.CoordinateGeneration.grid_modeling.affine import (
            AffineTransformer)

        grid = _grid()
        grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
        tab = grid_widget.GridTab()
        tab.grid = grid
        tab.affine = grid.affine
        try:
            self.assertAlmostEqual(tab.sp_spacing_tol.value(), 2.0, places=6)
            self.assertEqual(
                grid_widget.GridTab._collect_ga_params(tab)["spacing_tol"],
                2.0)
            tab.sp_spacing_tol.setValue(3.5)
            self.assertAlmostEqual(
                grid_widget.GridTab._collect_ga_params(tab)["spacing_tol"],
                3.5, places=6)
        finally:
            tab.close()

    def test_initial_population_shows_pool_and_diversity_hint(self):
        """生成初始种群时应明确提示可行结构数、构成与多样性限制。"""
        import tempfile
        from unittest.mock import patch
        from pathlib import Path
        from src.CoordinateGeneration.grid_modeling import grid_widget
        from src.CoordinateGeneration.grid_modeling.affine import (
            AffineTransformer)

        grid = _grid()
        grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
        tab = grid_widget.GridTab()
        tab.grid = grid
        tab.affine = grid.affine
        tab.sp_spacing_tol.setValue(2.0)
        tab.sp_pop.setValue(4)
        messages = []
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "GA_InitialPopulation.json")
            with patch.object(grid_widget.QFileDialog, "getSaveFileName",
                              return_value=(out, "")), \
                    patch.object(grid_widget.QMessageBox, "question",
                                 return_value=grid_widget.QMessageBox.No), \
                    patch.object(grid_widget.QMessageBox, "information",
                                 side_effect=lambda *a, **kw:
                                 messages.append(a[2] if len(a) > 2
                                                 else kw.get("text", ""))), \
                    patch.object(grid_widget, "default_exchange_dir",
                                 return_value=Path(tmp)), \
                    patch.object(grid_widget, "export_analysis_request"):
                tab.generate_initial_population()
        text = "\n".join(messages) + "\n" + tab.lbl_info.text()
        self.assertIn("可行布墩结构", text)
        self.assertIn("仅提交一次", text)
        tab.close()


class TestStepButtonBinding(unittest.TestCase):
    def test_step_card_pops_at_canvas_left_edge_and_card_actions(self):
        import tempfile
        from unittest.mock import patch
        from PyQt5.QtGui import QImage
        from PyQt5.QtWidgets import QApplication
        from src.CoordinateGeneration.grid_modeling import grid_widget
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        tab = grid_widget.GridTab()
        try:
            tab.resize(1200, 800)
            tab.show()
            QApplication.processEvents()
            self.assertEqual(len(tab.step_labels), 7)
            card = tab._step_card
            # 功能卡是画布子控件，贴在画布左缘（即紧邻左栏）
            self.assertIs(card.parentWidget(), tab._canvas)
            self.assertLessEqual(card.geometry().left(), 12)
            self.assertLessEqual(card.geometry().top(), 12)
            nav = tab.step_labels[0].parentWidget()
            gap = tab._canvas.geometry().left() - (nav.geometry().right() + 1)
            self.assertLessEqual(gap, 12)
            self.assertLessEqual(card.width(), 270)

            # 点击左栏步骤按钮：只做互斥选中并弹出/切换功能卡，不直接执行动作
            with patch.object(grid_widget.QFileDialog, "getOpenFileName",
                              return_value=("", "")) as dlg:
                for i, button in enumerate(tab.step_labels):
                    button.click()
                    self.assertEqual(
                        [j for j, b in enumerate(tab.step_labels)
                         if b.isChecked()], [i])
                    self.assertEqual(tab._step_stack.currentIndex(), i)
                    self.assertEqual(
                        tab._step_card_title.text(), tab._step_titles[i])
                    self.assertFalse(card.isHidden())
                self.assertEqual(dlg.call_count, 0)
            self.assertEqual(tab.mode, grid_widget.MODE_NONE)

            # 关闭按钮收起功能卡，再点步骤立即重新弹出
            tab._step_card_close.click()
            self.assertTrue(card.isHidden())
            tab.step_labels[3].click()
            self.assertFalse(card.isHidden())
            self.assertEqual(tab._step_stack.currentIndex(), 3)

            # ①②③ 的动作按钮在各自卡片内，可见且可执行
            for i, widget in ((0, tab.b_load), (1, tab.b_region),
                              (2, tab.b_calib)):
                tab.step_labels[i].click()
                self.assertFalse(widget.isHidden())
                self.assertTrue(widget.isEnabled())
            with patch.object(grid_widget.QFileDialog, "getOpenFileName",
                              return_value=("", "")) as dlg:
                tab.step_labels[0].click()
                tab.b_load.click()
                self.assertEqual(dlg.call_count, 1)
            tab.step_labels[1].click()
            tab.b_region.click()
            self.assertEqual(tab.mode, grid_widget.MODE_SELECT)
            tab.step_labels[2].click()
            tab.b_calib.click()
            self.assertEqual(tab.mode, grid_widget.MODE_CALIB)

            pages = [tab._step_stack.widget(i) for i in range(7)]
            for widget, page in ((tab.b_load, 0), (tab.b_region, 1),
                                 (tab.b_calib, 2), (tab.b_grid, 3),
                                 (tab.sp_grid, 3), (tab.b_mark, 4),
                                 (tab.b_mark_permanent, 4), (tab.b_clear, 4),
                                 (tab.b_random, 5)):
                self.assertIn(widget, pages[page].findChildren(type(widget)))

            # 共用参数与主按钮常驻左栏/底部，不随步骤切换消失
            for widget in (tab.sp_nmin, tab.sp_nmax,
                           tab.sp_spacing_tol, tab.sp_fitness_tol,
                           tab.b_ga_init):
                self.assertFalse(widget.isHidden())
                for page in pages:
                    self.assertNotIn(widget, page.findChildren(type(widget)))

            tab.set_mode(grid_widget.MODE_SELECT)
            self.assertTrue(tab.step_labels[1].isChecked())
            self.assertEqual(tab._step_stack.currentIndex(), 1)
            self.assertFalse(card.isHidden())

            # 加载图纸成功后自动推进到②并弹出②的功能卡
            with tempfile.TemporaryDirectory() as tmp:
                img = str(Path(tmp) / "plan.png")
                self.assertTrue(QImage(16, 16, QImage.Format_RGB32).save(img))
                with patch.object(grid_widget.QFileDialog, "getOpenFileName",
                                  return_value=(img, "")):
                    tab.load_image()
            self.assertTrue(tab.step_labels[1].isChecked())
            self.assertEqual(tab._step_stack.currentIndex(), 1)
            self.assertFalse(card.isHidden())
        finally:
            tab.close()

    def test_advanced_params_button_opens_independent_dialog(self):
        from PyQt5.QtWidgets import QApplication
        from src.CoordinateGeneration.grid_modeling import grid_widget
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        tab = grid_widget.GridTab()
        try:
            tab.resize(1200, 800)
            tab.show()
            QApplication.processEvents()
            nav = tab.step_labels[0].parentWidget()
            self.assertIs(tab.b_advanced.parentWidget(), nav)
            self.assertEqual(tab.b_advanced.text(), "高级参数设置…")
            # 按钮位于「优化约束」最下方输入框之下
            tol_bottom = tab.sp_fitness_tol.mapTo(
                nav, tab.sp_fitness_tol.rect().bottomLeft()).y()
            self.assertGreaterEqual(tab.b_advanced.geometry().top(), tol_bottom)

            dialog = tab._advanced_dialog
            self.assertFalse(dialog.isVisible())
            self.assertFalse(dialog.isModal())
            self.assertEqual(dialog.windowTitle(), "高级参数设置")
            adv_labels = [w for w in dialog.findChildren(
                grid_widget.QLabel, "lbl_adv_param")]
            self.assertGreaterEqual(len(adv_labels), 17)
            # 高级参数控件全部收进独立窗口，不占主界面布局
            self.assertIs(tab.sp_pop.window(), dialog)
            for key in tab._fitness_metric_keys:
                self.assertIs(tab._fitness_weight_boxes[key].window(), dialog)
                self.assertIs(tab._fitness_limit_boxes[key].window(), dialog)
            self.assertIs(tab.lbl_weight_sum.window(), dialog)
            self.assertEqual(tab.layout().indexOf(dialog), -1)

            tab.b_advanced.click()
            QApplication.processEvents()
            self.assertTrue(dialog.isVisible())
            self.assertIs(tab._advanced_dialog, dialog)
            tab.b_advanced.click()
            QApplication.processEvents()
            self.assertEqual(
                [w for w in tab.findChildren(
                    grid_widget.QDialog, "advanced_dialog")], [dialog])
            dialog.close()
            QApplication.processEvents()
            self.assertFalse(dialog.isVisible())
        finally:
            tab.close()


class TestNoPermanentLegacy(unittest.TestCase):
    def test_no_permanent_keeps_legacy_path(self):
        grid = GridModel(0.0, -30.0, 100.0, 60.0, 1.0)
        solver = GeneticSolver(grid, ga=_ga())
        self.assertIsNone(solver.anchor_xs)
        ind = Individual([10.0, 20.0, 30.0, 40.0], Y_AMP)
        solver._mutate(ind)
        res = check_layout(ind.genes, grid, MS)
        self.assertTrue(res["valid"], res["violations"])


if __name__ == "__main__":
    unittest.main()
