# -*- coding: utf-8 -*-
"""FP-B-05-02 单测：临时墩避让永久墩最小间距与永久墩合法性校验（轻量版）。

覆盖验收标准：
1. 临时墩落在任一永久墩 min_spacing 范围内时 check_layout 判不可行；
2. 边界：距离恰好等于 min_spacing 判可行，重叠 / 小于 min_spacing 判不可行；
3. _repair 能把与永久墩冲突的个体修复为合规布局；
4. 永久墩越界 / 落禁区时 permanent_pier_violations 给出明确违规描述，
   求解器标记整批不可行（不因个体而异）；
5. 导出校验：每个 case 中临时墩与永久墩无重复 / 过近支承，pier_type 不变；
6. 候选点位生成避让永久墩。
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
    anchor_allocations,
    anchor_bounds,
    anchor_candidate_xs,
    anchor_x_columns,
    available_x_intervals,
    drop_conflicting_end_columns,
    permanent_forbidden_x_bands,
)
from src.CoordinateGeneration.optimization.ga import (  # noqa: E402
    GeneticSolver,
    Individual,
    check_layout,
    permanent_pier_violations,
)


def _grid():
    """研究区域 0..100 × -30..30，栅格 1 m。"""
    return GridModel(0.0, -30.0, 100.0, 60.0, grid_size=1.0)


def _symmetric_genes(xs, a=15.8):
    return [(x, -a) for x in xs] + [(x, a) for x in xs]


GA = {
    "pop_size": 6, "max_gen": 3, "elite": 1,
    "pc": 0.9, "pm": 1.0, "p_count": 0.3,
    "n_min": 2, "n_max": 4, "min_spacing": 10.0,
    "y_amp": 15.8, "sigma_x": 4.0, "seed": 7,
}


class TestCheckLayoutPermanentClearance(unittest.TestCase):
    def test_no_permanent_keeps_old_behaviour(self):
        grid = _grid()
        genes = _symmetric_genes([10.0, 40.0, 70.0])
        res = check_layout(genes, grid, min_spacing=10.0)
        self.assertTrue(res["valid"])
        self.assertTrue(res["no_permanent_conflict"])
        self.assertEqual(res["violations"], [])

    def test_overlap_with_permanent_is_invalid(self):
        grid = _grid()
        genes = _symmetric_genes([10.0, 40.0, 70.0])
        # 永久墩与临时墩 (40, 15.8) 重叠（距离 0）
        res = check_layout(genes, grid, min_spacing=10.0,
                           permanent_piers=[(40.0, 15.8)])
        self.assertFalse(res["valid"])
        self.assertFalse(res["no_permanent_conflict"])
        self.assertTrue(any("永久墩" in v for v in res["violations"]))

    def test_less_than_min_spacing_is_invalid(self):
        grid = _grid()
        genes = _symmetric_genes([10.0, 40.0, 70.0])
        # 永久墩 (49.9, 15.8) 距临时墩 (40, 15.8) = 9.9 < 10
        res = check_layout(genes, grid, min_spacing=10.0,
                           permanent_piers=[(49.9, 15.8)])
        self.assertFalse(res["valid"])
        self.assertFalse(res["no_permanent_conflict"])

    def test_exact_min_spacing_boundary_is_valid(self):
        grid = _grid()
        genes = _symmetric_genes([10.0, 40.0, 70.0])
        # 永久墩 (50.0, 15.8) 距临时墩 (40, 15.8) 恰为 10 —— 边界判可行
        res = check_layout(genes, grid, min_spacing=10.0,
                           permanent_piers=[(50.0, 15.8)])
        self.assertTrue(res["valid"])
        self.assertTrue(res["no_permanent_conflict"])
        self.assertEqual(res["violations"], [])

    def test_dict_permanent_piers_accepted(self):
        grid = _grid()
        genes = _symmetric_genes([10.0, 40.0, 70.0])
        permanents = [{"x": 40.0, "y": 15.8, "pier_type": "permanent"}]
        res = check_layout(genes, grid, min_spacing=10.0,
                           permanent_piers=permanents)
        self.assertFalse(res["valid"])


class TestPermanentPierValidation(unittest.TestCase):
    def test_valid_permanent_no_violation(self):
        grid = _grid()
        self.assertEqual(permanent_pier_violations(grid, [(10.0, 20.0)]), [])

    def test_out_of_bounds_reported(self):
        grid = _grid()
        violations = permanent_pier_violations(grid, [(120.0, 0.0)])
        self.assertEqual(len(violations), 1)
        self.assertIn("越出场地", violations[0])

    def test_forbidden_cell_reported(self):
        grid = _grid()
        grid.set_cell(50, 50, True)   # 覆盖世界坐标约 x∈[50,51), y∈[20,21)
        violations = permanent_pier_violations(grid, [(50.5, 20.5)])
        self.assertEqual(len(violations), 1)
        self.assertIn("禁布栅格", violations[0])


class TestSolverClearance(unittest.TestCase):
    def test_solver_picks_up_grid_permanent_piers(self):
        grid = _grid()
        grid.add_permanent_pier(50.0, 15.8)
        solver = GeneticSolver(grid, ga=GA)
        self.assertEqual(solver.permanent_piers, [(50.0, 15.8)])
        self.assertTrue(solver.permanent_piers_valid)

    def test_initial_population_all_clear_of_permanents(self):
        grid = _grid()
        permanents = [(50.0, 15.8), (20.0, -15.8)]
        solver = GeneticSolver(grid, ga=GA, permanent_piers=permanents)
        for ind in solver.pop:
            res = check_layout(ind.genes, grid, min_spacing=10.0,
                               permanent_piers=permanents)
            self.assertTrue(res["valid"], res["violations"])
            self.assertTrue(res["no_permanent_conflict"])

    def test_repair_fixes_conflicting_individual(self):
        grid = _grid()
        permanents = [(50.0, 15.8)]
        solver = GeneticSolver(grid, ga=GA, permanent_piers=permanents)
        ind = Individual([50.0, 75.0], 15.8)   # (50, 15.8) 与永久墩重叠
        self.assertFalse(check_layout(
            ind.genes, grid, min_spacing=10.0,
            permanent_piers=permanents)["valid"])
        solver._repair(ind)
        res = check_layout(ind.genes, grid, min_spacing=10.0,
                           permanent_piers=permanents)
        self.assertTrue(res["valid"], res["violations"])

    def test_invalid_permanent_marks_batch_invalid(self):
        grid = _grid()
        grid.set_cell(10, 50, True)   # 世界坐标约 x∈[10,11), y∈[20,21)
        grid.add_permanent_pier(10.5, 20.5)  # 落在禁布栅格
        solver = GeneticSolver(grid, ga=GA)
        self.assertFalse(solver.permanent_piers_valid)
        self.assertTrue(solver.permanent_violations)
        self.assertIn("禁布栅格", solver.permanent_violations[0])

    def test_step_children_still_clear_of_permanents(self):
        grid = _grid()
        permanents = [(50.0, 15.8)]
        solver = GeneticSolver(grid, ga=GA, permanent_piers=permanents)
        # 直接绕过外部分析，给当前种群一个可用的哑适应度以驱动 step()
        for ind in solver.pop:
            ind.fitness = 1.0
            ind.feasible = True
        solver.step()
        for ind in solver.pop:
            res = check_layout(ind.genes, grid, min_spacing=10.0,
                               permanent_piers=permanents)
            self.assertTrue(res["valid"], res["violations"])


class TestExportGuard(unittest.TestCase):
    def test_export_valid_layout_passes_and_keeps_pier_types(self):
        grid = _grid()
        grid.add_permanent_pier(50.0, 15.8)
        solver = GeneticSolver(grid, ga=GA)
        perm = grid.permanent_piers_dict()
        request = solver.export_population(generation=0, permanent_piers=perm)
        # 坐标完全相同的个体只提交一次（A 侧不重复计算）
        unique = len({ind.signature() for ind in solver.pop})
        self.assertEqual(len(request["cases"]), unique)
        self.assertLessEqual(len(request["cases"]), GA["pop_size"])
        for case in request["cases"]:
            permanents = [p for p in case["piers"]
                          if p.get("pier_type") == "permanent"]
            temporaries = [p for p in case["piers"]
                           if p.get("pier_type") == "temporary"]
            self.assertEqual(len(permanents), 1)
            self.assertTrue(temporaries)
            for t in temporaries:
                for p in permanents:
                    self.assertGreaterEqual(
                        math.hypot(t["x"] - p["x"], t["y"] - p["y"]) + 1e-4,
                        10.0)

    def test_export_rejects_temp_pier_too_close_to_permanent(self):
        grid = _grid()
        solver = GeneticSolver(grid, ga=GA)
        x0, y0 = solver.pop[0].genes[0]   # 取第一个临时墩位置作为冲突永久墩
        with self.assertRaises(ValueError) as ctx:
            solver.export_population(
                permanent_piers=[{"x": x0, "y": y0, "pier_type": "permanent"}])
        self.assertIn("导出校验失败", str(ctx.exception))

    def test_export_rejects_invalid_permanent(self):
        grid = _grid()
        solver = GeneticSolver(grid, ga=GA)
        with self.assertRaises(ValueError) as ctx:
            solver.export_population(
                permanent_piers=[{"x": 999.0, "y": 0.0,
                                  "pier_type": "permanent"}])
        self.assertIn("永久墩不合法", str(ctx.exception))


class TestCandidatePointsAvoidPermanents(unittest.TestCase):
    def test_candidate_points_avoid_permanent_near_endpoint(self):
        grid = _grid()
        x_min = grid.x0 + grid.grid_size * 0.5
        # 边缘同排永久墩：x 可用区间收缩，不再因端点冲突整段作废
        info = {}
        pts = grid.combination_candidate_points(
            y_amp=15.8, min_spacing=10.0,
            permanent_piers=[(x_min, 15.8)], max_try=20, out=info)
        self.assertTrue(pts)
        self.assertIn("available_intervals", info)
        self.assertGreaterEqual(info["available_intervals"][0][0], x_min + 9.0)
        for x, y in pts:
            self.assertGreaterEqual(
                math.hypot(x - x_min, y - 15.8) + 1e-4, 10.0)

    def test_candidate_points_clear_of_far_permanent(self):
        grid = _grid()
        pts = grid.combination_candidate_points(
            y_amp=15.8, min_spacing=10.0,
            permanent_piers=[(50.0, 0.0)], max_try=50)
        self.assertTrue(pts)
        for x, y in pts:
            self.assertGreaterEqual(
                math.hypot(x - 50.0, y - 0.0) + 1e-4, 10.0)


class TestEdgePermanentAvailableX(unittest.TestCase):
    """边缘永久墩：收缩可用 x 区间为主、剔除冲突端列为兜底、自动降列。"""

    def test_forbidden_x_bands_projection(self):
        bands = permanent_forbidden_x_bands(
            (-15.8, 15.8), 10.0, [(199.0, 15.8)])
        self.assertEqual(len(bands), 1)
        self.assertAlmostEqual(bands[0][0], 189.0, delta=2e-3)
        self.assertAlmostEqual(bands[0][1], 209.0, delta=2e-3)
        # 永久墩在中轴，距 ±15.8 两排均 >= min_spacing → 无禁用区间
        self.assertEqual(
            permanent_forbidden_x_bands(
                (-15.8, 15.8), 10.0, [(199.0, 0.0)]), [])

    def test_available_x_intervals_trims_edge(self):
        bands = permanent_forbidden_x_bands(
            (-15.8, 15.8), 10.0, [(199.0, 15.8)])
        avail = available_x_intervals(0.5, 199.5, bands)
        self.assertEqual(len(avail), 1)
        self.assertAlmostEqual(avail[0][0], 0.5)
        self.assertAlmostEqual(avail[0][1], 189.0, delta=2e-3)

    def test_drop_conflicting_end_columns(self):
        grid = GridModel(0.0, -30.0, 100.0, 60.0, 1.0)
        trimmed = drop_conflicting_end_columns(
            [0.5, 25.0, 50.0, 75.0], (-15.8, 15.8), grid,
            [(0.5, 15.8)], 10.0)
        self.assertEqual(trimmed, [25.0, 50.0, 75.0])
        self.assertAlmostEqual(trimmed[1] - trimmed[0], 25.0)

    def test_solver_edge_permanent_all_valid(self):
        grid = GridModel(0.0, -30.0, 200.0, 60.0, 1.0)
        grid.add_permanent_pier(199.0, 15.8)
        ga = dict(
            pop_size=20, max_gen=5, n_min=3, n_max=8,
            min_spacing=10.0, y_amp=15.8, seed=7)
        solver = GeneticSolver(grid, ga=ga)
        self.assertEqual(solver.repair_failures, 0)
        self.assertFalse(solver.n_min_adjusted)
        self.assertGreater(max(ind.n_x for ind in solver.pop), 3)
        for ind in solver.pop:
            res = check_layout(
                ind.genes, grid, min_spacing=10.0,
                permanent_piers=solver.permanent_piers)
            self.assertTrue(res["valid"], res["violations"])
        req = solver.export_population(
            permanent_piers=grid.permanent_piers_dict())
        # 坐标完全相同的个体只提交一次（A 侧不重复计算），别名个体回填复用
        unique = len({ind.signature() for ind in solver.pop})
        self.assertEqual(len(req["cases"]), unique)
        self.assertLessEqual(len(req["cases"]), ga["pop_size"])

    def test_solver_auto_reduce_n_min_with_hint(self):
        grid = GridModel(0.0, -30.0, 28.0, 60.0, 1.0)
        grid.add_permanent_pier(27.0, 15.8)
        solver = GeneticSolver(
            grid, ga=dict(pop_size=8, n_min=3, n_max=6,
                          min_spacing=10.0, y_amp=15.8, seed=7))
        self.assertTrue(solver.n_min_adjusted)
        self.assertIn("有效区域不足", solver.column_hint)
        self.assertLess(solver.effective_n_min, 3)
        for ind in solver.pop:
            res = check_layout(
                ind.genes, grid, min_spacing=10.0,
                permanent_piers=solver.permanent_piers)
            self.assertTrue(res["valid"], res["violations"])

    def test_candidate_points_out_reports_adjustment(self):
        grid = GridModel(0.0, -30.0, 28.0, 60.0, 1.0)
        grid.add_permanent_pier(27.0, 15.8)
        info = {}
        pts = grid.combination_candidate_points(
            y_amp=15.8, min_spacing=10.0, min_x_count=3, max_x_count=6,
            permanent_piers=grid.permanent_piers, max_try=20, out=info)
        self.assertTrue(pts)
        self.assertTrue(info.get("column_adjusted"))
        self.assertLess(info["actual_min_count"], 3)
        for x, y in pts:
            self.assertGreaterEqual(
                math.hypot(x - 27.0, y - 15.8) + 1e-4, 10.0)


class TestAnchorExtensionMultiPermanent(unittest.TestCase):
    """多列永久墩：以永久墩 x 列为锚点向两侧等分延拓，间距均匀且中间段必有点。"""

    def setUp(self):
        self.perms = [(30.0, 15.8), (30.0, -15.8),
                      (60.0, 15.8), (60.0, -15.8)]

    def test_anchor_columns_and_bounds(self):
        cols = anchor_x_columns(self.perms)
        self.assertEqual(cols, [30.0, 60.0])
        self.assertEqual(anchor_bounds(0.5, 99.5, cols),
                         [0.5, 30.0, 60.0, 99.5])

    def test_allocations_balance_spacing(self):
        anchors = anchor_bounds(0.5, 99.5, anchor_x_columns(self.perms))
        cands, adjusted = anchor_allocations(anchors, 10.0, 2, 8)
        self.assertFalse(adjusted)
        self.assertTrue(cands)
        best = cands[0]
        self.assertGreaterEqual(best["total"], 2)
        self.assertLessEqual(best["total"], 8)
        self.assertLessEqual(best["spread"], 3.0)
        self.assertLessEqual(best["max_gap"], 16.0)
        xs = anchor_candidate_xs(anchors, best["counts"])
        self.assertEqual(len(xs), best["total"])
        self.assertTrue(any(30.0 < x < 60.0 for x in xs),
                        "两列永久墩之间必须有临时墩")
        self.assertTrue(any(x < 30.0 for x in xs))
        self.assertTrue(any(x > 60.0 for x in xs))

    def test_candidate_points_cover_between_columns(self):
        grid = _grid()
        info = {}
        pts = grid.combination_candidate_points(
            y_amp=15.8, min_spacing=10.0, min_x_count=2, max_x_count=8,
            permanent_piers=self.perms, out=info)
        xs = sorted({round(x, 6) for x, _ in pts})
        self.assertTrue(any(30.0 < x < 60.0 for x in xs))
        self.assertTrue(any(x < 30.0 for x in xs))
        self.assertTrue(any(x > 60.0 for x in xs))
        self.assertEqual(info["anchor_xs"], [0.5, 30.0, 60.0, 99.5])
        self.assertLessEqual(info["spacing_spread"], 3.0)
        for x, y in pts:
            for px, py in self.perms:
                self.assertGreaterEqual(
                    math.hypot(x - px, y - py) + 1e-4, 10.0)

    def test_solver_anchor_population_and_step(self):
        grid = _grid()
        for x, y in self.perms:
            grid.add_permanent_pier(x, y)
        ga = dict(pop_size=8, max_gen=3, elite=2, pc=0.9, pm=1.0,
                  p_count=0.3, n_min=2, n_max=8, min_spacing=10.0,
                  y_amp=15.8, seed=13)
        solver = GeneticSolver(grid, ga=ga)
        self.assertEqual(solver.repair_failures, 0)
        self.assertFalse(solver.n_min_adjusted)
        for ind in solver.pop:
            res = check_layout(ind.genes, grid, min_spacing=10.0,
                               permanent_piers=solver.permanent_piers)
            self.assertTrue(res["valid"], res["violations"])
            self.assertTrue(any(30.0 < x < 60.0 for x in ind.xs))
        for ind in solver.pop:
            ind.fitness = 10.0 + ind.pier_count
            ind.feasible = True
        self.assertTrue(solver.step())
        for ind in solver.pop:
            res = check_layout(ind.genes, grid, min_spacing=10.0,
                               permanent_piers=solver.permanent_piers)
            self.assertTrue(res["valid"], res["violations"])
        req = solver.export_population(
            permanent_piers=grid.permanent_piers_dict())
        # 坐标完全相同的个体只提交一次（A 侧不重复计算），别名个体回填复用
        unique = len({ind.signature() for ind in solver.pop})
        self.assertEqual(len(req["cases"]), unique)
        self.assertLessEqual(len(req["cases"]), ga["pop_size"])
        for case in req["cases"]:
            perm = [p for p in case["piers"]
                    if p["pier_type"] == "permanent"]
            temp = [p for p in case["piers"]
                    if p["pier_type"] == "temporary"]
            self.assertEqual(len(perm), 4)
            self.assertLessEqual(len(temp), 16)

    def test_check_layout_segment_uniform(self):
        grid = _grid()
        # 段内等间距：左 [5,15]、中 [45]、右 [75,85]
        res = check_layout(
            _symmetric_genes([5.0, 15.0, 45.0, 75.0, 85.0]),
            grid, min_spacing=10.0, permanent_piers=self.perms)
        self.assertTrue(res["valid"], res["violations"])
        self.assertTrue(res["x_uniform"])
        # 单列永久墩：左段内间距不等 -> 判不可行
        res = check_layout(
            _symmetric_genes([0.5, 10.5, 25.0, 60.0, 75.0]),
            grid, min_spacing=10.0, permanent_piers=[(50.0, 15.8)])
        self.assertFalse(res["valid"])
        self.assertFalse(res["x_uniform"])

    def test_candidate_points_variant_rotation(self):
        """重复点击候选点位时可按 variant_index 轮换其他可行分配。"""
        grid = _grid()
        infos, variants = [], []
        for idx in range(3):
            info = {}
            pts = grid.combination_candidate_points(
                y_amp=15.8, min_spacing=10.0, min_x_count=2, max_x_count=8,
                permanent_piers=self.perms, out=info, variant_index=idx)
            infos.append(info)
            variants.append(sorted({round(x, 6) for x, _ in pts}))
        self.assertGreater(infos[0]["variant_count"], 1)
        self.assertEqual(infos[0]["variant_index"], 0)
        self.assertEqual(infos[1]["variant_index"], 1)
        self.assertEqual(infos[2]["variant_index"], 2)
        self.assertEqual(len({tuple(v) for v in variants}), 3)
        for info, xs in zip(infos, variants):
            self.assertTrue(any(30.0 < x < 60.0 for x in xs))
            for x in xs:
                for y in (-15.8, 15.8):
                    for px, py in self.perms:
                        self.assertGreaterEqual(
                            math.hypot(x - px, y - py) + 1e-4, 10.0)


class TestAffineDegenerateGuard(unittest.TestCase):
    """仿射标定退化时应在标定/生成栅格阶段给出提示，而不是抛未捕获异常。"""

    def test_from_control_points_rejects_zero_scale(self):
        from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer
        with self.assertRaises(ValueError):
            AffineTransformer.from_control_points(
                [(0.0, 0.0), (10.0, 10.0)], [(0.0, 0.0), (0.0, 10.0)])
        with self.assertRaises(ValueError):
            AffineTransformer.from_control_points(
                [(0.0, 0.0), (10.0, 10.0)], [(0.0, 0.0), (10.0, 0.0)])

    def test_build_grid_guards_invalid_affine(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt5.QtCore import QRectF
        from PyQt5.QtWidgets import QApplication
        from src.CoordinateGeneration.qt_runtime import configure_qt_environment
        configure_qt_environment()
        app = QApplication.instance() or QApplication([])

        from src.CoordinateGeneration.grid_modeling import grid_widget
        from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer

        tab = grid_widget.GridTab()
        tab.pixmap_item = object()
        tab.region_img = QRectF(0, 0, 100, 100)
        tab.affine = AffineTransformer(sx=0.0, sy=1.0, dx=0.0, dy=0.0)
        warnings = []
        orig_warning = grid_widget.QMessageBox.warning
        grid_widget.QMessageBox.warning = staticmethod(
            lambda *a, **k: warnings.append(
                "{} | {}".format(a[1], a[2]) if len(a) > 2 else ""))
        try:
            tab.build_grid()
        finally:
            grid_widget.QMessageBox.warning = orig_warning
            tab.close()
        self.assertTrue(any("标定无效" in msg for msg in warnings))
        self.assertIsNone(tab.grid)


class TestGridTabCandidateRotation(unittest.TestCase):
    """UI 冒烟：重复点击候选点位轮换方案，且无关 y 行禁区不影响布点。"""

    @classmethod
    def setUpClass(cls):
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PyQt5.QtWidgets import QApplication
            from src.CoordinateGeneration.qt_runtime import configure_qt_environment
            configure_qt_environment()
            cls.app = QApplication.instance() or QApplication([])
        except ImportError:
            raise unittest.SkipTest("PyQt5 不可用")

    def test_button_rotation_and_unrelated_forbidden_row(self):
        from src.CoordinateGeneration.grid_modeling import grid_widget
        from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer

        grid = GridModel(0.0, -30.0, 100.0, 60.0, grid_size=1.0)
        grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
        tab = grid_widget.GridTab()
        tab.grid = grid
        tab.affine = grid.affine
        tab.scene.addItem(tab.hover_item)
        perms = [(30.0, 15.8), (30.0, -15.8),
                 (60.0, 15.8), (60.0, -15.8)]
        for x, y in perms:
            grid.add_permanent_pier(x, y)

        orig_warning = grid_widget.QMessageBox.warning
        orig_info = grid_widget.QMessageBox.information
        grid_widget.QMessageBox.warning = staticmethod(lambda *a, **k: None)
        grid_widget.QMessageBox.information = staticmethod(lambda *a, **k: None)
        try:
            # 容许值放宽后有多种可行结构，用于验证重复点击轮换
            tab.sp_spacing_tol.setValue(8.0)
            # 界面「最多 x 列数」应同时约束候选点位按钮
            tab.sp_nmax.setValue(3)
            tab.b_random.click()
            xs_limited = sorted({round(x, 6) for x, _ in tab.candidate_points})
            self.assertLessEqual(len(xs_limited), 3)
            self.assertTrue(any(30.0 < x < 60.0 for x in xs_limited))
            tab.sp_nmax.setValue(8)

            variants = []
            for _ in range(3):
                tab.b_random.click()
                xs = tuple(sorted({round(x, 6) for x, _ in tab.candidate_points}))
                variants.append(xs)
            self.assertEqual(len(set(variants)), 3)
            for xs in variants:
                self.assertTrue(any(30.0 < x < 60.0 for x in xs))
            key_before = tab._candidate_config_key()

            # y=0 处的禁布不在 ±y_amp 两排，不应影响点位，也不应重置轮换游标
            grid.mark_world_point(15.25, 0.0, True)
            self.assertEqual(tab._candidate_config_key(), key_before)
            expected_idx = tab._candidate_variant_index
            dbg = {}
            expected_pts = grid.combination_candidate_points(
                y_amp=tab.sp_y_amp.value(),
                min_spacing=tab.sp_min_spacing.value(),
                permanent_piers=grid.permanent_piers,
                spacing_tol=tab.sp_spacing_tol.value(),
                out=dbg,
                variant_index=expected_idx)
            tab.b_random.click()
            xs_after = tuple(sorted({round(x, 6) for x, _ in tab.candidate_points}))
            self.assertTrue(
                bool(expected_pts),
                "idx={} dbg={} y_amp={} spacing={}".format(
                    expected_idx, dbg, tab.sp_y_amp.value(),
                    tab.sp_min_spacing.value()))
            self.assertEqual(
                xs_after,
                tuple(sorted({round(x, 6) for x, _ in expected_pts})))
            self.assertTrue(any(30.0 < x < 60.0 for x in xs_after))

            # ±y_amp 排上的禁布会改变指纹并参与候选点校验
            grid.mark_world_point(15.25, 15.8, True)
            self.assertNotEqual(tab._candidate_config_key(), key_before)
            warnings = []
            grid_widget.QMessageBox.warning = staticmethod(
                lambda *a, **k: warnings.append(a))
            tab.b_random.click()
            new_info = {}
            new_pts = grid.combination_candidate_points(
                y_amp=tab.sp_y_amp.value(),
                min_spacing=tab.sp_min_spacing.value(),
                permanent_piers=grid.permanent_piers,
                spacing_tol=tab.sp_spacing_tol.value(),
                out=new_info, variant_index=0)
            if new_pts:
                self.assertEqual(
                    tuple(sorted({round(x, 6) for x, _ in tab.candidate_points})),
                    tuple(sorted({round(x, 6) for x, _ in new_pts})))
            else:
                self.assertTrue(warnings, "相关 y 排禁区导致无解时应弹窗提示")
        finally:
            grid_widget.QMessageBox.warning = orig_warning
            grid_widget.QMessageBox.information = orig_info
            tab.close()


class TestPermanentPierPairModel(unittest.TestCase):
    """永久墩双排成对录入 / 按 X 列删除（模型层）。"""

    def test_add_pair_and_remove_column(self):
        grid = GridModel(0.0, -30.0, 100.0, 60.0, grid_size=1.0)
        self.assertEqual(grid.add_permanent_pier_pair(30.37, 15.8), 2)
        self.assertEqual(
            sorted(grid.permanent_piers),
            [(30.37, -15.8), (30.37, 15.8)])
        # 同一 X 列重复录入不新增（mm 精度去重）
        self.assertEqual(grid.add_permanent_pier_pair(30.37, 15.8), 0)

        self.assertEqual(grid.add_permanent_pier_pair(60.0, 15.8), 2)
        self.assertEqual(grid.remove_permanent_pier_column(30.37), 2)
        self.assertEqual(
            sorted(grid.permanent_piers),
            [(60.0, -15.8), (60.0, 15.8)])
        self.assertEqual(grid.remove_permanent_pier_column(30.37), 0)


class TestPermanentPairPickingUI(unittest.TestCase):
    """UI：永久墩点选按 X 成对生成 ±Y、坐标与格栅解绑、完成点选按钮。"""

    @classmethod
    def setUpClass(cls):
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PyQt5.QtWidgets import QApplication
            from src.CoordinateGeneration.qt_runtime import configure_qt_environment
            configure_qt_environment()
            cls.app = QApplication.instance() or QApplication([])
        except ImportError:
            raise unittest.SkipTest("PyQt5 不可用")

    def _make_tab(self):
        from src.CoordinateGeneration.grid_modeling import grid_widget
        from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer

        grid = GridModel(0.0, -30.0, 100.0, 60.0, grid_size=1.0)
        grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
        tab = grid_widget.GridTab()
        tab.grid = grid
        tab.affine = grid.affine
        tab.scene.addItem(tab.hover_item)
        tab.sp_y_amp.setValue(15.8)
        return grid_widget, grid, tab

    def test_point_pick_pair_free_x_and_finish(self):
        from PyQt5.QtCore import QPointF

        grid_widget, grid, tab = self._make_tab()
        warnings = []
        orig_warning = grid_widget.QMessageBox.warning
        grid_widget.QMessageBox.warning = staticmethod(
            lambda *a, **k: warnings.append(a))
        try:
            tab.set_mode(grid_widget.MODE_PERMANENT)
            self.assertTrue(tab.b_finish_permanent.isEnabled())

            # 与格栅解绑：grid_size=1.0 时 X=30.37 仍按自由坐标保留，不吸附格栅节点
            tab._add_permanent_pair_at(30.37)
            self.assertEqual(
                sorted(grid.permanent_piers),
                [(30.37, -15.8), (30.37, 15.8)])
            self.assertEqual(len(tab.permanent_items), 2)
            self.assertIn("已添加双排永久墩", tab.lbl_info.text())
            self.assertIn("30.370", tab.lbl_info.text())

            # 同一 X 列重复点选不重复生成
            tab._add_permanent_pair_at(30.37)
            self.assertEqual(len(grid.permanent_piers), 2)

            # 任一排落禁区 -> 整列拒绝并弹窗
            grid.mark_world_point(50.5, 15.8, True)
            tab._add_permanent_pair_at(50.5)
            self.assertEqual(len(grid.permanent_piers), 2)
            self.assertTrue(warnings)
            self.assertIn("永久墩位置不合法", tab.lbl_info.text())

            # 右键按图面像素命中删除整列（点在 -Y 墩附近即可成对删两排）
            img = grid.affine.to_image(30.37, -15.8)
            tab._remove_permanent_pair_near(
                QPointF(img[0] + 2.0, img[1] - 2.0))
            self.assertEqual(grid.permanent_piers, [])
            self.assertEqual(len(tab.permanent_items), 0)

            # 完成点选：退出模式、按钮恢复禁用并汇总列数/个数
            tab._add_permanent_pair_at(60.0)
            tab.finish_permanent_picking()
            self.assertEqual(tab.mode, grid_widget.MODE_NONE)
            self.assertFalse(tab.b_mark_permanent.isChecked())
            self.assertFalse(tab.b_finish_permanent.isEnabled())
            self.assertIn("已完成永久墩点选", tab.lbl_info.text())
            self.assertIn("1 列 / 2 个", tab.lbl_info.text())
        finally:
            grid_widget.QMessageBox.warning = orig_warning
            tab.close()

    def test_grid_frozen_during_permanent_picking(self):
        """进入永久墩标记模式时隐藏格栅线与禁布阴影，退出后恢复。"""
        grid_widget, grid, tab = self._make_tab()
        try:
            tab._draw_grid()
            self.assertTrue(tab.grid_path_item.isVisible())
            self.assertTrue(tab.forbid_path_item.isVisible())

            # 进入永久墩点选：格栅冻结（隐藏），栅格数据本身不变
            tab.b_mark_permanent.setChecked(True)
            tab.set_mode(grid_widget.MODE_PERMANENT)
            self.assertFalse(tab.grid_path_item.isVisible())
            self.assertFalse(tab.forbid_path_item.isVisible())
            self.assertIn("格栅已临时隐藏", tab.lbl_info.text())
            self.assertEqual(len(grid.permission), 100 * 60)

            # 标记模式下重绘格栅，新图元仍保持隐藏
            tab._draw_grid()
            self.assertFalse(tab.grid_path_item.isVisible())
            self.assertFalse(tab.forbid_path_item.isVisible())

            # 完成点选退出模式：格栅恢复显示
            tab.finish_permanent_picking()
            self.assertEqual(tab.mode, grid_widget.MODE_NONE)
            self.assertTrue(tab.grid_path_item.isVisible())
            self.assertTrue(tab.forbid_path_item.isVisible())

            # 再次进入后通过取消按钮退出同样恢复
            tab.b_mark_permanent.setChecked(True)
            tab.set_mode(grid_widget.MODE_PERMANENT)
            self.assertFalse(tab.grid_path_item.isVisible())
            tab.b_mark_permanent.setChecked(False)
            tab.set_mode(grid_widget.MODE_NONE)
            self.assertTrue(tab.grid_path_item.isVisible())
        finally:
            tab.close()

    def test_cursor_tracks_free_mouse_position_in_permanent_mode(self):
        """永久墩模式下不显示吸附格栅的方格，光标直接跟随鼠标自由坐标。"""
        from PyQt5.QtCore import QPointF, Qt
        from PyQt5.QtGui import QPixmap
        from PyQt5.QtWidgets import QGraphicsPixmapItem

        grid_widget, grid, tab = self._make_tab()
        tab.pixmap_item = QGraphicsPixmapItem(QPixmap(120, 90))
        tab.scene.addItem(tab.pixmap_item)

        class _Event:
            def __init__(self, x, y):
                self._q = QPointF(x, y)

            def pos(self):
                return self._q

            def buttons(self):
                return Qt.NoButton

        # 场景坐标直接等于图像坐标（affine 为恒等映射）
        tab._scene_pos = lambda ev: QPointF(ev.pos().x(), ev.pos().y())
        try:
            tab._draw_grid()
            tab.b_mark_permanent.setChecked(True)
            tab.set_mode(grid_widget.MODE_PERMANENT)
            # 鼠标位于 X=30.37、非格栅节点处
            tab.on_view_move(_Event(30.37, 20.0))
            self.assertFalse(tab.hover_item.isVisible())
            self.assertTrue(tab.permanent_cursor_item.isVisible())
            rect = tab.permanent_cursor_item.path().boundingRect()
            # 竖线与两个预瞄圆点以 30.37 为中轴，不吸附到 30.0 格栅节点
            self.assertAlmostEqual((rect.left() + rect.right()) / 2.0, 30.37, places=6)
            self.assertAlmostEqual(rect.width(), 12.0, places=6)
            self.assertIn("30.370", tab.lbl_info.text())
            self.assertIn("不吸附格栅", tab.lbl_info.text())

            # 移到另一自由位置，光标随之更新
            tab.on_view_move(_Event(45.283, 5.0))
            self.assertIn("45.283", tab.lbl_info.text())
            rect2 = tab.permanent_cursor_item.path().boundingRect()
            self.assertAlmostEqual((rect2.left() + rect2.right()) / 2.0, 45.283, places=6)

            # 退出永久墩模式后恢复方格高亮、隐藏自由光标
            tab.set_mode(grid_widget.MODE_NONE)
            self.assertFalse(tab.permanent_cursor_item.isVisible())
            tab.on_view_move(_Event(30.37, 20.0))
            self.assertTrue(tab.hover_item.isVisible())
            self.assertFalse(tab.permanent_cursor_item.isVisible())
        finally:
            tab.close()


if __name__ == "__main__":
    unittest.main()
