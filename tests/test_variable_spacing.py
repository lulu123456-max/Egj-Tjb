# -*- coding: utf-8 -*-
"""非等间距（双层编码 counts + ratios）集成单测。

覆盖：
1. 间距比例工具：等分比例、xs ↔ ratios 往返、CDF 分位插值、归一化投影、
   全线间距统计（min/max/ratio）；
2. check_layout 的 allow_variable_spacing 分支：不放行等分硬约束、
   放行后三项安全阀仍生效；
3. GeneticSolver 非等间距模式：初始种群基因一致性、10 代进化无违规、
   搜索空间显著大于等分模式、精英与检查点不丢间距层基因；
4. UI：默认等间距自动评估方案数、少于 20 种时询问并按需弹窗确认
   非等间距参数、_collect_ga_params 五键、「初始种群校验」按钮按决策
   生成种群、运行中锁定；
5. 推荐结果留痕：scheme_dict 与 finish payload 带模式与间距统计。
"""
from __future__ import annotations

import math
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
    anchor_candidate_xs_from_ratios,
    anchor_x_columns,
    anchor_segment_table,
    cdf_child_ratios,
    decode_anchor_counts,
    gap_stats,
    normalize_ratios,
    spacing_ratios_from_xs,
    uniform_spacing_ratios,
    variable_segment_table,
)
from src.CoordinateGeneration.optimization.ga import (  # noqa: E402
    GeneticSolver, Individual, check_layout, normalize_layout_mode,
)
from src.CoordinateGeneration.optimization.orchestrator import (  # noqa: E402
    scheme_dict,
)

PERMS = [(30.0, 15.8), (30.0, -15.8), (60.0, 15.8), (60.0, -15.8)]
ANCHORS = anchor_bounds(0.5, 99.5, anchor_x_columns(PERMS))
Y_AMP = 15.8
MS = 10.0


def _grid(width=100.0, perms=PERMS):
    grid = GridModel(0.0, -30.0, width, 60.0, 1.0)
    for x, y in perms:
        grid.add_permanent_pier(x, y)
    return grid


def _params(mode="variable", **kwargs):
    ga = dict(pop_size=10, max_gen=10, elite=2, pc=0.8, pm=0.3,
              n_min=3, n_max=8, min_spacing=MS, spacing_tol=2.0,
              y_amp=Y_AMP, seed=42, layout_mode=mode,
              gap_ratio_max=3.0, max_gap=60.0,
              dirichlet_alpha=8.0, skew_sigma=0.15)
    ga.update(kwargs)
    return ga


def _assert_population(test, solver, tag):
    for ind in solver.pop:
        counts = solver._counts_of(ind)
        test.assertIsNotNone(counts, tag)
        if solver.variable_spacing:
            test.assertIsNotNone(ind.ratios, tag)
            test.assertEqual(len(ind.ratios), len(counts), tag)
            for i, k in enumerate(counts):
                test.assertEqual(len(ind.ratios[i]), k, tag)
                test.assertAlmostEqual(sum(ind.ratios[i]), 1.0, places=6,
                                       msg=tag)
            xs = anchor_candidate_xs_from_ratios(
                solver.anchor_xs, counts, ind.ratios)
            test.assertEqual(len(xs), len(ind.xs), tag)
            for a, b in zip(xs, ind.xs):
                test.assertAlmostEqual(a, b, places=6, msg=tag)
        layout = solver._layout_check(ind)
        test.assertTrue(layout["valid"],
                        "{}: {}".format(tag, layout["violations"]))


class TestRatioTools(unittest.TestCase):
    def test_uniform_ratios_and_xs_roundtrip(self):
        counts = (2, 3, 4)
        ratios = uniform_spacing_ratios(counts)
        self.assertEqual(tuple(len(r) for r in ratios), counts)
        for seg in ratios:
            self.assertAlmostEqual(sum(seg), 1.0, places=9)
        xs = anchor_candidate_xs_from_ratios(ANCHORS, counts, ratios)
        self.assertEqual(xs, anchor_candidate_xs(ANCHORS, counts))
        self.assertEqual(decode_anchor_counts(xs, ANCHORS), counts)
        self.assertEqual(spacing_ratios_from_xs(xs, ANCHORS), ratios)

    def test_variable_ratios_roundtrip(self):
        counts = (2, 4, 3)
        ratios = ((0.35, 0.65), (0.15, 0.30, 0.35, 0.20), (0.2, 0.3, 0.5))
        xs = anchor_candidate_xs_from_ratios(ANCHORS, counts, ratios)
        self.assertEqual(len(xs), sum(k - 1 for k in counts))
        self.assertEqual(xs, sorted(xs))
        back = spacing_ratios_from_xs(xs, ANCHORS)
        self.assertEqual(tuple(len(r) for r in back), counts)
        for a, b in zip(ratios, back):
            for u, v in zip(a, b):
                self.assertAlmostEqual(u, v, places=6)

    def test_normalize_ratios_projects_to_feasible_domain(self):
        raw = (0.8, 0.15, 0.05)
        r = normalize_ratios(raw, 3, 90.0, MS, 3.0, 60.0)
        self.assertAlmostEqual(sum(r), 1.0, places=6)
        self.assertGreaterEqual(min(r) * 90.0, MS - 1e-6)
        self.assertLessEqual(max(r) * 90.0, 60.0 + 1e-6)
        self.assertLessEqual(max(r) / min(r), 3.0 + 1e-6)
        # 等分比例本身满足约束，投影结果应严格落在等分与原始形态之间
        self.assertLess(r[0], raw[0])
        self.assertGreaterEqual(r[0], 1.0 / 3)

    def test_cdf_child_ratios_changes_length_and_sums_to_one(self):
        a = (0.2, 0.3, 0.5)
        b = (0.4, 0.6)
        for k in (2, 3, 5):
            child = cdf_child_ratios(a, b, k, 0.5)
            self.assertEqual(len(child), k)
            self.assertAlmostEqual(sum(child), 1.0, places=6)
        self.assertEqual(cdf_child_ratios(a, a, 3, 0.5),
                         cdf_child_ratios(a, a, 3, 0.5))

    def test_gap_stats_adds_ratio(self):
        xs = anchor_candidate_xs(ANCHORS, (2, 3, 3))
        stat = gap_stats(xs, ANCHORS)
        self.assertIn("ratio", stat)
        self.assertAlmostEqual(stat["ratio"],
                               stat["max"] / stat["min"], places=6)
        self.assertAlmostEqual(gap_stats([], ANCHORS)["ratio"], 1.0)

    def test_normalize_layout_mode(self):
        self.assertEqual(normalize_layout_mode(None), "uniform")
        self.assertEqual(normalize_layout_mode("VARIABLE"), "variable")
        self.assertEqual(normalize_layout_mode("unknown"), "uniform")


class TestCheckLayoutVariable(unittest.TestCase):
    def _genes(self, counts, ratios=None):
        xs = (anchor_candidate_xs_from_ratios(ANCHORS, counts, ratios)
              if ratios else anchor_candidate_xs(ANCHORS, counts))
        return [(x, y) for x in xs for y in (-Y_AMP, Y_AMP)]

    def test_unequal_spacing_rejected_by_default(self):
        # 段内相邻差不等（0.3/0.24/0.22/0.24）：等分模式必须报「间距不等」，
        # 放行后该条违规消失，改由三项安全阀判定。
        ratios = ((0.35, 0.65), (0.5, 0.5), (0.3, 0.24, 0.22, 0.24))
        genes = self._genes((2, 2, 4), ratios)
        out = check_layout(genes, _grid(), MS, permanent_piers=PERMS)
        self.assertFalse(out["valid"])
        self.assertTrue(any("间距不等" in v for v in out["violations"]))
        allowed = check_layout(genes, _grid(), MS, permanent_piers=PERMS,
                               allow_variable_spacing=True,
                               gap_ratio_max=3.0, max_gap=60.0)
        self.assertFalse(any("间距不等" in v
                             for v in allowed["violations"]))

    def test_unequal_spacing_allowed_with_safety_valves(self):
        genes = self._genes((2, 2, 3),
                            ((0.35, 0.65), (0.5, 0.5), (0.3, 0.33, 0.37)))
        out = check_layout(genes, _grid(), MS, permanent_piers=PERMS,
                           allow_variable_spacing=True,
                           gap_ratio_max=3.0, max_gap=60.0)
        self.assertTrue(out["valid"], out["violations"])
        self.assertGreater(out["spacing_ratio"], 1.0)
        self.assertLessEqual(out["spacing_ratio"], 3.0 + 1e-6)

    def test_gap_ratio_and_max_gap_still_hard_constraints(self):
        # 构造全线 gaps=[5.9,15,15,19.75]：ratio=3.35、max=19.75，
        # 用 min_spacing=5 排除最小间距干扰，单独验证 ratio / max_gap 两项。
        genes = self._genes((2, 2, 2),
                            ((0.8, 0.2), (0.5, 0.5), (0.5, 0.5)))
        out = check_layout(genes, _grid(), 5.0, permanent_piers=PERMS,
                           allow_variable_spacing=True,
                           gap_ratio_max=2.0, max_gap=60.0)
        self.assertFalse(out["valid"])
        self.assertTrue(any("间距比" in v for v in out["violations"]))
        out = check_layout(genes, _grid(), 5.0, permanent_piers=PERMS,
                           allow_variable_spacing=True,
                           gap_ratio_max=100.0, max_gap=15.0)
        self.assertFalse(out["valid"])
        self.assertTrue(any("悬臂跨" in v for v in out["violations"]))


class TestVariableSolver(unittest.TestCase):
    def test_uniform_keeps_legacy_genome(self):
        solver = GeneticSolver(_grid(), ga=_params("uniform"))
        self.assertEqual(solver.layout_mode, "uniform")
        self.assertFalse(solver.variable_spacing)
        self.assertIsNone(solver.pop[0].ratios)
        for ind in solver.pop:
            self.assertIsNone(ind.ratios)
        _assert_population(self, solver, "uniform init")

    def test_variable_initial_population_consistent(self):
        solver = GeneticSolver(_grid(), ga=_params())
        self.assertEqual(solver.layout_mode, "variable")
        self.assertTrue(solver.variable_spacing)
        self.assertEqual(solver.anchor_xs, ANCHORS)
        _assert_population(self, solver, "variable init")
        self.assertGreater(
            len({ind.signature() for ind in solver.pop}), 1)

    def test_variable_expands_search_space_over_ten_generations(self):
        import random
        uniform = GeneticSolver(_grid(), ga=_params("uniform"))
        variable = GeneticSolver(_grid(), ga=_params())
        seen_u, seen_v = set(), set()
        rnd = random.Random(7)
        for solver, seen, tag in ((uniform, seen_u, "u"),
                                  (variable, seen_v, "v")):
            for gen in range(11):
                seen.update(ind.signature() for ind in solver.pop)
                _assert_population(self, solver, "{} gen{}".format(tag, gen))
                if gen == 10:
                    break
                for ind in solver.pop:
                    ind.fitness = rnd.uniform(0.2, 1.5)
                    ind.feasible = True
                solver.step()
        self.assertGreater(len(seen_v), len(seen_u) * 2)

    def test_elite_and_checkpoint_keep_ratios(self):
        import random
        solver = GeneticSolver(_grid(), ga=_params())
        for ind in solver.pop:
            ind.fitness = random.Random(3).uniform(0.2, 1.5)
            ind.feasible = True
        solver.step()
        ck = solver.checkpoint()
        self.assertIn("layout_mode", ck["ga"])
        self.assertEqual(ck["ga"]["layout_mode"], "variable")
        self.assertTrue(all(d.get("ratios") for d in ck["pop"]))
        restored = GeneticSolver(_grid(), ga=_params())
        restored.restore(ck)
        _assert_population(self, restored, "restored")
        self.assertEqual([ind.signature() for ind in restored.pop],
                         [ind.signature() for ind in solver.pop])

    def test_restore_rejects_mode_mismatch(self):
        solver = GeneticSolver(_grid(), ga=_params())
        ck = solver.checkpoint()
        other = GeneticSolver(_grid(), ga=_params("uniform"))
        with self.assertRaises(ValueError):
            other.restore(ck)

    def test_restore_rebuilds_ratios_from_legacy_checkpoint(self):
        # 同一布置模式的旧格式：保留 layout_mode，仅个体缺 ratios
        solver = GeneticSolver(_grid(), ga=_params())
        ck = solver.checkpoint()
        for item in ck["pop"]:
            item.pop("ratios", None)
        restored = GeneticSolver(_grid(), ga=_params())
        restored.restore(ck)
        _assert_population(self, restored, "legacy restore")

    def test_restore_rejects_true_legacy_checkpoint_in_variable_mode(self):
        solver = GeneticSolver(_grid(), ga=_params())
        ck = solver.checkpoint()
        ck["ga"].pop("layout_mode", None)
        for item in ck["pop"]:
            item.pop("ratios", None)
        restored = GeneticSolver(_grid(), ga=_params())
        with self.assertRaises(ValueError) as ctx:
            restored.restore(ck)
        self.assertIn("旧检查点未记录布置模式", str(ctx.exception))
        self.assertIn("等间距", str(ctx.exception))

    def test_restore_allows_true_legacy_checkpoint_in_uniform_mode(self):
        solver = GeneticSolver(_grid(), ga=_params("uniform"))
        ck = solver.checkpoint()
        ck["ga"].pop("layout_mode", None)
        restored = GeneticSolver(_grid(), ga=_params("uniform"))
        restored.restore(ck)
        _assert_population(self, restored, "true legacy uniform restore")

    def test_no_permanent_uses_single_anchor_segment(self):
        solver = GeneticSolver(_grid(perms=()), ga=_params())
        self.assertIsNotNone(solver.anchor_xs)
        self.assertEqual(len(solver.anchor_xs), 2)
        self.assertEqual(solver._counts_of(solver.pop[0])[0],
                         solver.pop[0].n_x + 1)
        _assert_population(self, solver, "no permanent")

    def test_gap_ratio_max_is_effective(self):
        loose = GeneticSolver(_grid(), ga=_params(gap_ratio_max=5.0))
        tight = GeneticSolver(_grid(), ga=_params(gap_ratio_max=1.5))
        for solver, cap in ((loose, 5.0), (tight, 1.5)):
            for ind in solver.pop:
                stat = gap_stats(ind.xs, solver.anchor_xs)
                self.assertLessEqual(stat["ratio"], cap + 1e-6)


class TestSimilarityGap(unittest.TestCase):
    """近似结构差异阈值（综合差异度 + 重抽样替换）。"""

    def test_threshold_default_and_override(self):
        self.assertAlmostEqual(
            GeneticSolver(_grid(), ga=_params()).similarity_gap, 0.2)
        self.assertAlmostEqual(
            GeneticSolver(_grid(), ga=_params("uniform")).similarity_gap, 2.0)
        self.assertAlmostEqual(
            GeneticSolver(_grid(), ga=_params(similarity_gap=3.5))
            .similarity_gap, 3.5)
        self.assertAlmostEqual(
            GeneticSolver(_grid(), ga=_params("uniform",
                                              similarity_gap=-1.0))
            .similarity_gap, 0.0)

    def test_layout_distance_combines_counts_and_ratios(self):
        counts = (3, 3, 3)
        r1 = uniform_spacing_ratios(counts)
        r2 = ((0.20, 0.30, 0.50),) * 3
        a = Individual(anchor_candidate_xs_from_ratios(ANCHORS, counts, r1),
                       Y_AMP, ratios=r1)
        b = Individual(anchor_candidate_xs_from_ratios(ANCHORS, counts, r2),
                       Y_AMP, ratios=r2)
        variable = GeneticSolver(_grid(), ga=_params())
        self.assertEqual(variable._struct_key(a), variable._struct_key(b))
        self.assertGreater(variable._layout_distance(a, b), 0.05)
        uniform = GeneticSolver(_grid(), ga=_params("uniform"))
        self.assertAlmostEqual(uniform._layout_distance(a, b), 0.0)
        c = Individual(anchor_candidate_xs_from_ratios(
            ANCHORS, (4, 3, 3), uniform_spacing_ratios((4, 3, 3))),
            Y_AMP)
        self.assertGreaterEqual(variable._layout_distance(a, c), 1.0)

    def test_threshold_zero_disables_suppression(self):
        solver = GeneticSolver(_grid(), ga=_params(similarity_gap=0.0))
        child = solver._clone(solver.pop[0])
        out = solver._suppress_similar(child, [solver.pop[0]])
        self.assertIs(out, child)

    def test_threshold_controls_replacement(self):
        for threshold in (2.0, 4.0):
            solver = GeneticSolver(
                _grid(), ga=_params(similarity_gap=threshold))
            child = solver._clone(solver.pop[0])
            existing = [solver.pop[0]]
            out = solver._suppress_similar(child, existing)
            self.assertIsNotNone(out)
            self.assertGreaterEqual(
                solver._layout_distance(out, existing[0]),
                threshold - 1e-9)
            self.assertTrue(solver._layout_check(out)["valid"],
                            solver._layout_check(out)["violations"])

    def test_unreachable_threshold_still_returns_valid_best_candidate(self):
        solver = GeneticSolver(_grid(), ga=_params())
        child = solver._clone(solver.pop[0])
        existing = [solver.pop[0]]
        out = solver._suppress_similar(
            child, existing, max_retry=2, gap=1000.0)
        self.assertIsNotNone(out)
        self.assertTrue(solver._layout_check(out)["valid"],
                        solver._layout_check(out)["violations"])

    def test_default_variable_step_has_no_fallback_clones(self):
        import random
        solver = GeneticSolver(_grid(), ga=_params())
        rnd = random.Random(11)
        for gen in range(3):
            _assert_population(self, solver, "default gap gen{}".format(gen))
            prev = {ind.signature() for ind in solver.pop}
            for ind in solver.pop:
                ind.fitness = rnd.uniform(0.2, 1.5)
                ind.feasible = True
            solver.step()
            pending = [ind for ind in solver.pop
                       if not math.isfinite(ind.fitness)]
            self.assertEqual(len(pending), 8)
            self.assertEqual(
                len({ind.signature() for ind in solver.pop}), 10)
            for ind in pending:
                self.assertNotIn(ind.signature(), prev)

    def test_step_with_strict_threshold(self):
        import random
        solver = GeneticSolver(_grid(), ga=_params(similarity_gap=4.0))
        rnd = random.Random(11)
        for gen in range(4):
            _assert_population(self, solver, "gap4 gen{}".format(gen))
            self.assertEqual(len(solver.pop), 10)
            for ind in solver.pop:
                ind.fitness = rnd.uniform(0.2, 1.5)
                ind.feasible = True
            solver.step()

    def test_checkpoint_records_threshold(self):
        solver = GeneticSolver(_grid(), ga=_params(similarity_gap=3.5))
        ck = solver.checkpoint()
        self.assertAlmostEqual(ck["ga"]["similarity_gap"], 3.5)
        restored = GeneticSolver(_grid(), ga=_params(similarity_gap=3.5))
        restored.restore(ck)
        self.assertAlmostEqual(restored.similarity_gap, 3.5)


class TestMutationAndRepairFixes(unittest.TestCase):
    def test_ratio_layer_can_mutate_when_structure_gate_misses(self):
        solver = GeneticSolver(_grid(), ga=_params(pm=0.3))
        ind = solver._clone(solver.pop[0])
        calls = {"ratios": 0}

        def fake_mutate(_ind):
            calls["ratios"] += 1

        class _SeqRng:
            def __init__(self, values):
                self._it = iter(values)

            def random(self):
                return next(self._it)

        solver._mutate_ratios = fake_mutate
        # 第一次 0.99 > pm：结构层不触发；第二次 0.01 <= pm：间距层触发
        solver.rng = _SeqRng([0.99, 0.01])
        solver._mutate_segment(ind)
        self.assertEqual(calls["ratios"], 1)

    def test_ratio_layer_disabled_when_pm_zero(self):
        solver = GeneticSolver(_grid(), ga=_params(pm=0.0))
        ind = solver._clone(solver.pop[0])
        calls = {"ratios": 0}

        def fake_mutate(_ind):
            calls["ratios"] += 1

        solver._mutate_ratios = fake_mutate
        solver._mutate_segment(ind)
        self.assertEqual(calls["ratios"], 0)

    def test_repair_variable_fallback_checks_min_spacing(self):
        from unittest import mock
        from src.CoordinateGeneration.optimization import ga as ga_module
        solver = GeneticSolver(_grid(), ga=_params())
        ind = solver._clone(solver.pop[0])
        fake_stat = {"min": 0.0, "max": 1.0, "ratio": 1.0, "gaps": []}
        with mock.patch.object(ga_module, "gap_stats", return_value=fake_stat):
            self.assertFalse(solver._repair_variable(ind))


class TestVariableUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])

    def _tab(self, with_grid=True):
        from src.CoordinateGeneration.grid_modeling import grid_widget
        from src.CoordinateGeneration.grid_modeling.affine import (
            AffineTransformer)
        tab = grid_widget.GridTab()
        if with_grid:
            grid = _grid()
            grid.affine = AffineTransformer(
                sx=1.0, sy=1.0, dx=0.0, dy=0.0)
            tab.grid = grid
            tab.affine = grid.affine
            tab.scene.addItem(tab.hover_item)
        return tab

    def test_auto_layout_has_status_switch_and_internal_modes(self):
        tab = self._tab()
        self.assertEqual(tab.layout_mode(), "uniform")
        self.assertFalse(hasattr(tab, "cb_layout_mode"))
        self.assertTrue(tab.chk_layout_uniform.isChecked())
        self.assertFalse(tab.chk_layout_variable.isChecked())
        self.assertEqual(tab.chk_layout_uniform.text(), "等间距")
        self.assertEqual(tab.chk_layout_variable.text(), "非等间距")
        self.assertIn("自动判断", tab.lbl_layout_mode.text())
        self.assertIn("等间距", tab.lbl_layout_mode.text())
        self.assertFalse(tab._variable_param_group.isEnabled())
        self.assertTrue(tab.sp_spacing_tol.isEnabled())
        tab._set_layout_mode("variable")
        self.assertEqual(tab.layout_mode(), "variable")
        self.assertFalse(tab.chk_layout_uniform.isChecked())
        self.assertTrue(tab.chk_layout_variable.isChecked())
        self.assertTrue(tab._variable_param_group.isEnabled())
        self.assertFalse(tab.sp_spacing_tol.isEnabled())
        self.assertIn("非等间距", tab.lbl_layout_mode.text())
        self.assertEqual(tab.b_random.text(), "初始种群校验")
        self.assertIn("初始种群校验", tab._step_titles[5])
        tab.close()

    def test_collect_ga_params_has_five_new_keys(self):
        tab = self._tab()
        p = tab._collect_ga_params()
        for key in ("layout_mode", "gap_ratio_max", "max_gap",
                    "dirichlet_alpha", "skew_sigma"):
            self.assertIn(key, p)
        self.assertEqual(p["layout_mode"], "uniform")
        self.assertAlmostEqual(p["gap_ratio_max"], 3.0)
        self.assertAlmostEqual(p["max_gap"], 60.0)
        self.assertAlmostEqual(p["dirichlet_alpha"], 8.0)
        self.assertAlmostEqual(p["skew_sigma"], 0.15)
        tab._set_layout_mode("variable")
        self.assertEqual(tab._collect_ga_params()["layout_mode"], "variable")
        tab.close()

    def test_similarity_gap_spinbox_and_lock(self):
        tab = self._tab()
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 2.0)
        tab._set_layout_mode("variable", reset_defaults=True)
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 0.2)
        tab.sp_similarity_gap.setValue(3.5)
        self.assertAlmostEqual(
            tab._collect_ga_params()["similarity_gap"], 3.5)
        tab._set_layout_mode("uniform", reset_defaults=True)
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 2.0)
        tab.set_optimization_locked(True)
        self.assertFalse(tab.sp_similarity_gap.isEnabled())
        tab.set_optimization_locked(False)
        self.assertTrue(tab.sp_similarity_gap.isEnabled())
        tab.close()

    def test_optimization_lock(self):
        tab = self._tab()
        tab._set_layout_mode("variable")
        tab.set_optimization_locked(True)
        self.assertFalse(tab.sp_gap_ratio_max.isEnabled())
        self.assertFalse(tab.sp_similarity_gap.isEnabled())
        self.assertFalse(tab.chk_layout_uniform.isEnabled())
        self.assertFalse(tab.chk_layout_variable.isEnabled())
        tab.set_optimization_locked(False)
        self.assertTrue(tab._variable_param_group.isEnabled())
        self.assertTrue(tab.sp_gap_ratio_max.isEnabled())
        self.assertTrue(tab.sp_similarity_gap.isEnabled())
        self.assertTrue(tab.chk_layout_uniform.isEnabled())
        self.assertTrue(tab.chk_layout_variable.isEnabled())
        tab.close()

    def test_manual_switch_to_uniform_and_skip_auto_probe(self):
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        tab._set_layout_mode("variable")
        tab.set_optimization_locked(False)
        tab.chk_layout_uniform.setChecked(True)
        self.assertEqual(tab._layout_override, "uniform")
        self.assertEqual(tab.layout_mode(), "uniform")
        self.assertTrue(tab.chk_layout_uniform.isChecked())
        self.assertFalse(tab.chk_layout_variable.isChecked())
        self.assertIn("等间距", tab.lbl_layout_mode.text())
        self.assertIn("手动", tab.lbl_layout_mode.text())
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 2.0)
        with patch.object(grid_widget, "GeneticSolver") as solver_cls, \
                patch.object(grid_widget.QMessageBox, "question") as question:
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "uniform")
            solver_cls.assert_not_called()
            question.assert_not_called()
        tab.close()

    def test_manual_switch_to_variable_skip_auto_probe(self):
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        tab.chk_layout_variable.setChecked(True)
        self.assertEqual(tab._layout_override, "variable")
        self.assertEqual(tab.layout_mode(), "variable")
        self.assertFalse(tab.chk_layout_uniform.isChecked())
        self.assertTrue(tab.chk_layout_variable.isChecked())
        self.assertIn("非等间距", tab.lbl_layout_mode.text())
        self.assertIn("手动", tab.lbl_layout_mode.text())
        self.assertTrue(tab._variable_param_group.isEnabled())
        self.assertFalse(tab.sp_spacing_tol.isEnabled())
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 0.2)
        with patch.object(grid_widget, "GeneticSolver") as solver_cls, \
                patch.object(grid_widget.QMessageBox, "question") as question:
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "variable")
            solver_cls.assert_not_called()
            question.assert_not_called()
        tab.close()

    def test_manual_switch_locked_and_restore_auto(self):
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        tab.chk_layout_variable.setChecked(True)
        tab._validation_population = [object()]
        tab.set_optimization_locked(True)
        self.assertFalse(tab.chk_layout_uniform.isEnabled())
        self.assertFalse(tab.chk_layout_variable.isEnabled())
        tab.chk_layout_uniform.setChecked(True)
        self.assertEqual(tab._layout_override, "variable")
        self.assertEqual(tab.layout_mode(), "variable")
        self.assertTrue(tab.chk_layout_variable.isChecked())
        self.assertFalse(tab.chk_layout_uniform.isChecked())
        self.assertTrue(tab._validation_population)
        tab.set_optimization_locked(False)
        self.assertTrue(tab.chk_layout_uniform.isEnabled())
        self.assertTrue(tab.chk_layout_variable.isEnabled())
        tab.chk_layout_variable.setChecked(False)
        self.assertIsNone(tab._layout_override)
        self.assertEqual(tab.layout_mode(), "uniform")
        self.assertIn("自动判断", tab.lbl_layout_mode.text())
        self.assertTrue(tab.chk_layout_uniform.isChecked())
        self.assertFalse(tab.chk_layout_variable.isChecked())
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 2.0)
        with patch.object(grid_widget.QMessageBox, "question",
                          return_value=grid_widget.QMessageBox.No) as question:
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "uniform")
            question.assert_called_once()
        tab.close()

    def test_low_scheme_count_accept_uses_variable_and_confirms_params(self):
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        values = {
            "gap_ratio_max": 2.5,
            "max_gap": 45.0,
            "dirichlet_alpha": 10.0,
            "skew_sigma": 0.2,
            "similarity_gap": 0.4,
        }
        with patch.object(grid_widget.QMessageBox, "question",
                          return_value=grid_widget.QMessageBox.Yes) as question, \
                patch.object(tab, "_prompt_variable_layout_params",
                             return_value=values) as prompt:
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "variable")
            question.assert_called_once()
            text = question.call_args[0][2]
            self.assertIn("当前等间距可行方案数约为", text)
            self.assertIn("少于 20 种", text)
            prompt.assert_called_once()
            self.assertGreater(prompt.call_args[0][0], 0)
            self.assertLess(prompt.call_args[0][0], 20)
            self.assertEqual(tab.layout_mode(), "variable")
            self.assertTrue(tab._variable_param_group.isEnabled())
            self.assertFalse(tab.sp_spacing_tol.isEnabled())
            self.assertAlmostEqual(tab.sp_gap_ratio_max.value(), 2.5)
            self.assertAlmostEqual(tab.sp_max_gap.value(), 45.0)
            self.assertAlmostEqual(tab.sp_dirichlet_alpha.value(), 10.0)
            self.assertAlmostEqual(tab.sp_skew_sigma.value(), 0.2)
            self.assertAlmostEqual(tab.sp_similarity_gap.value(), 0.4)
            # 同一配置再次执行复用决策，不重复弹窗
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "variable")
            question.assert_called_once()
            prompt.assert_called_once()
            self.assertAlmostEqual(tab.sp_similarity_gap.value(), 0.4)
        tab.close()

    def test_low_scheme_count_decline_stays_uniform(self):
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        with patch.object(grid_widget.QMessageBox, "question",
                          return_value=grid_widget.QMessageBox.No) as question, \
                patch.object(tab, "_prompt_variable_layout_params") as prompt:
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "uniform")
            question.assert_called_once()
            prompt.assert_not_called()
            self.assertEqual(tab.layout_mode(), "uniform")
            self.assertFalse(tab._variable_param_group.isEnabled())
            self.assertTrue(tab.sp_spacing_tol.isEnabled())
            self.assertIn("等间距", tab.lbl_info.text())
            # 决策缓存后再次执行仍直接等间距，不重复询问
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "uniform")
            question.assert_called_once()
        tab.close()

    def test_enough_schemes_skips_prompt(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        probe = SimpleNamespace(permanent_piers_valid=True,
                                permanent_violations=[],
                                structure_count=20)
        with patch.object(grid_widget, "GeneticSolver",
                          return_value=probe) as solver_cls, \
                patch.object(grid_widget.QMessageBox, "question") as question:
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "uniform")
            solver_cls.assert_called_once()
            question.assert_not_called()
            self.assertEqual(tab.layout_mode(), "uniform")
        # 19 种触发询问；界面读取配置后传入的下限是 < 20
        probe.structure_count = 19
        tab._layout_decision_key = None
        tab._layout_decision_mode = None
        with patch.object(grid_widget, "GeneticSolver", return_value=probe), \
                patch.object(grid_widget.QMessageBox, "question",
                             return_value=grid_widget.QMessageBox.No) as question:
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "uniform")
            question.assert_called_once()
            self.assertIn("19", question.call_args[0][2])
        tab.close()

    def test_cancel_params_dialog_aborts_and_resets_uniform(self):
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        with patch.object(grid_widget.QMessageBox, "question",
                          return_value=grid_widget.QMessageBox.Yes), \
                patch.object(tab, "_prompt_variable_layout_params",
                             return_value=None) as prompt, \
                patch.object(grid_widget, "export_analysis_request") as export:
            self.assertIsNone(tab._resolve_layout_mode_for_action())
            prompt.assert_called_once()
            self.assertEqual(tab.layout_mode(), "uniform")
            self.assertFalse(tab._variable_param_group.isEnabled())
            self.assertAlmostEqual(tab.sp_similarity_gap.value(), 2.0)
            tab.generate_initial_population()
            self.assertIsNone(tab.solver)
            export.assert_not_called()
        tab.close()

    def test_no_permanent_pier_question_mentions_single_segment(self):
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        tab.grid.permanent_piers.clear()
        with patch.object(grid_widget.QMessageBox, "question",
                          return_value=grid_widget.QMessageBox.No) as question:
            self.assertEqual(
                tab._resolve_layout_mode_for_action(), "uniform")
            text = question.call_args[0][2]
            self.assertIn("未标定永久墩", text)
            self.assertIn("单一锚点段", text)
        tab.close()

    def test_parameter_dialog_returns_values_and_cancel(self):
        from unittest.mock import patch
        from PyQt5.QtWidgets import QDialog, QDoubleSpinBox
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        tab._set_layout_mode("variable", reset_defaults=True)

        def accept_dialog(dialog):
            boxes = dialog.findChildren(QDoubleSpinBox)
            boxes[2].setValue(12.5)
            return QDialog.Accepted

        with patch.object(grid_widget.QDialog, "exec_", accept_dialog):
            values = tab._prompt_variable_layout_params(3)
        self.assertEqual(set(values), {
            "gap_ratio_max", "max_gap", "dirichlet_alpha",
            "skew_sigma", "similarity_gap"})
        self.assertAlmostEqual(values["gap_ratio_max"], 3.0)
        self.assertAlmostEqual(values["max_gap"], 60.0)
        self.assertAlmostEqual(values["dirichlet_alpha"], 12.5)
        self.assertAlmostEqual(values["skew_sigma"], 0.15)
        self.assertAlmostEqual(values["similarity_gap"], 0.2)
        with patch.object(grid_widget.QDialog, "exec_",
                          return_value=QDialog.Rejected):
            self.assertIsNone(tab._prompt_variable_layout_params(3))
        tab.close()

    def test_advanced_variable_sliders_and_preset_sync(self):
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        self.assertTrue(hasattr(tab, "sl_gap_ratio_max"))
        self.assertTrue(hasattr(tab, "cb_variable_preset"))
        # 默认等间距：内部非等间距参数为均衡默认值，相似阈值为 2.0
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 2.0)
        self.assertEqual(tab.sl_similarity_gap.value(), 20)
        self.assertAlmostEqual(tab.sp_gap_ratio_max.value(), 3.0)
        self.assertEqual(tab.sl_gap_ratio_max.value(), 30)
        tab._set_layout_mode("variable", reset_defaults=True)
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 0.2)
        self.assertEqual(tab.sl_similarity_gap.value(), 2)
        self.assertEqual(tab.cb_variable_preset.currentIndex(), 1)
        names = [item["name"] for item in grid_widget.VARIABLE_LAYOUT_PRESETS]
        efficient = names.index("效率优先")
        diverse = names.index("方案多样性优先")
        conservative = names.index("稳健保守")
        # 选择推荐组合应同步全部 5 个参数与滑条位置
        tab.cb_variable_preset.setCurrentIndex(efficient)
        self.assertEqual(tab.cb_variable_preset.currentIndex(), efficient)
        self.assertAlmostEqual(tab.sp_gap_ratio_max.value(), 2.0)
        self.assertEqual(tab.sl_gap_ratio_max.value(), 20)
        self.assertAlmostEqual(tab.sp_max_gap.value(), 50.0)
        self.assertEqual(tab.sl_max_gap.value(), 500)
        self.assertAlmostEqual(tab.sp_dirichlet_alpha.value(), 16.0)
        self.assertEqual(tab.sl_dirichlet_alpha.value(), 160)
        self.assertAlmostEqual(tab.sp_skew_sigma.value(), 0.05)
        self.assertEqual(tab.sl_skew_sigma.value(), 5)
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 0.2)
        self.assertEqual(tab.sl_similarity_gap.value(), 2)
        params = tab._collect_ga_params()
        self.assertAlmostEqual(params["dirichlet_alpha"], 16.0)
        self.assertIn("跨 50 m", tab.lbl_variable_preset_hint.text())
        # 手动拖动/修改任一参数后组合回到“自定义”
        tab.sp_gap_ratio_max.setValue(2.1)
        self.assertEqual(tab.cb_variable_preset.currentIndex(), 0)
        self.assertEqual(tab.sl_gap_ratio_max.value(), 21)
        self.assertIn("手动拖动", tab.lbl_variable_preset_hint.text())
        # 滑条反向同步数值输入框
        tab.sl_dirichlet_alpha.setValue(120)
        self.assertAlmostEqual(tab.sp_dirichlet_alpha.value(), 12.0)
        self.assertEqual(tab.cb_variable_preset.currentIndex(), 0)
        # 其余预设也可正常应用
        tab.cb_variable_preset.setCurrentIndex(diverse)
        self.assertAlmostEqual(tab.sp_gap_ratio_max.value(), 4.0)
        self.assertAlmostEqual(tab.sp_max_gap.value(), 80.0)
        self.assertAlmostEqual(tab.sp_dirichlet_alpha.value(), 2.0)
        self.assertAlmostEqual(tab.sp_skew_sigma.value(), 0.35)
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 1.2)
        self.assertEqual(tab.sl_skew_sigma.value(), 35)
        self.assertEqual(tab.sl_similarity_gap.value(), 12)
        tab.cb_variable_preset.setCurrentIndex(conservative)
        self.assertEqual(tab.cb_variable_preset.currentIndex(), conservative)
        self.assertAlmostEqual(tab.sp_max_gap.value(), 45.0)
        # 锁定优化时滑条与数值框一并禁用
        tab.set_optimization_locked(True)
        self.assertFalse(tab.sl_gap_ratio_max.isEnabled())
        self.assertFalse(tab.sp_gap_ratio_max.isEnabled())
        tab.set_optimization_locked(False)
        self.assertTrue(tab.sl_gap_ratio_max.isEnabled())
        self.assertTrue(tab.sp_gap_ratio_max.isEnabled())
        # 手动切回等间距时相似阈值恢复 2.0，滑条同步为 20
        tab._set_layout_mode("uniform", reset_defaults=True)
        self.assertAlmostEqual(tab.sp_similarity_gap.value(), 2.0)
        self.assertEqual(tab.sl_similarity_gap.value(), 20)
        tab.close()

    def test_parameter_dialog_uses_sliders_and_preset_combo(self):
        from unittest.mock import patch
        from PyQt5.QtWidgets import (
            QComboBox, QDialog, QDoubleSpinBox, QSlider)
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        tab._set_layout_mode("variable", reset_defaults=True)
        names = [item["name"] for item in grid_widget.VARIABLE_LAYOUT_PRESETS]
        efficient = names.index("效率优先")
        seen = {}

        def accept_dialog(dialog):
            sliders = dialog.findChildren(QSlider)
            boxes = dialog.findChildren(QDoubleSpinBox)
            combos = dialog.findChildren(QComboBox)
            seen["slider_count"] = len(sliders)
            seen["box_count"] = len(boxes)
            seen["combo_count"] = len(combos)
            seen["initial_preset"] = combos[0].currentIndex()
            combos[0].setCurrentIndex(efficient)
            seen["after_preset"] = sorted(box.value() for box in boxes)
            boxes[0].setValue(2.3)
            seen["after_edit_preset"] = combos[0].currentIndex()
            return QDialog.Accepted

        with patch.object(grid_widget.QDialog, "exec_", accept_dialog):
            values = tab._prompt_variable_layout_params(3)
        self.assertEqual(seen["slider_count"], 5)
        self.assertEqual(seen["box_count"], 5)
        self.assertEqual(seen["combo_count"], 1)
        self.assertEqual(seen["initial_preset"], 1)
        self.assertEqual(
            seen["after_preset"],
            sorted([2.0, 50.0, 16.0, 0.05, 0.2]))
        self.assertEqual(seen["after_edit_preset"], 0)
        self.assertAlmostEqual(values["gap_ratio_max"], 2.3)
        self.assertAlmostEqual(values["max_gap"], 50.0)
        self.assertAlmostEqual(values["dirichlet_alpha"], 16.0)
        self.assertAlmostEqual(values["skew_sigma"], 0.05)
        self.assertAlmostEqual(values["similarity_gap"], 0.2)
        tab.close()

    def test_initial_population_validation_follows_decision(self):
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        values = {
            "gap_ratio_max": 3.0,
            "max_gap": 60.0,
            "dirichlet_alpha": 8.0,
            "skew_sigma": 0.15,
            "similarity_gap": 0.2,
        }
        with patch.object(grid_widget.QMessageBox, "warning",
                          return_value=None), \
                patch.object(grid_widget.QMessageBox, "information",
                             return_value=None), \
                patch.object(grid_widget.QMessageBox, "question",
                             return_value=grid_widget.QMessageBox.Yes) as question, \
                patch.object(tab, "_prompt_variable_layout_params",
                             return_value=values) as prompt:
            tab.validate_initial_population()
            self.assertIn("非等间距", tab.lbl_info.text())
            self.assertTrue(tab._validation_solver.variable_spacing)
            self.assertTrue(all(ind.ratios is not None
                                for ind in tab._validation_population))
            self.assertEqual(len(tab._validation_population),
                             tab.sp_pop.value())
            question.assert_called_once()
            prompt.assert_called_once()
            # 重复点击轮换到不同个体，不重复弹窗或重建种群
            tab.validate_initial_population()
            self.assertIn("第 2/", tab.lbl_info.text())
            question.assert_called_once()
            prompt.assert_called_once()
        tab.close()

    def test_initial_population_validation_honors_decline(self):
        from unittest.mock import patch
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        with patch.object(grid_widget.QMessageBox, "warning",
                          return_value=None), \
                patch.object(grid_widget.QMessageBox, "information",
                             return_value=None), \
                patch.object(grid_widget.QMessageBox, "question",
                             return_value=grid_widget.QMessageBox.No), \
                patch.object(tab, "_prompt_variable_layout_params") as prompt:
            tab.validate_initial_population()
            self.assertIn("等间距", tab.lbl_info.text())
            self.assertIn("初始种群", tab.lbl_info.text())
            self.assertTrue(tab.candidate_points)
            self.assertFalse(tab._validation_solver.variable_spacing)
            self.assertTrue(all(ind.ratios is None
                                for ind in tab._validation_population))
            prompt.assert_not_called()
        tab.close()

    def test_temporary_point_markers_are_red_in_all_display_flows(self):
        from types import SimpleNamespace
        from src.CoordinateGeneration.grid_modeling import grid_widget
        tab = self._tab()
        ind = SimpleNamespace(genes=[(10.0, 15.8), (10.0, -15.8),
                                     (20.0, 15.8)])
        tab._draw_validation_individual(ind)
        self.assertEqual(len(tab.candidate_items), 3)
        for item in tab.candidate_items:
            self.assertEqual(item.pen().color().rgba(),
                             grid_widget.CANDIDATE_COLOR.rgba())
            self.assertEqual(item.brush().color().rgba(),
                             grid_widget.CANDIDATE_FILL.rgba())
        # 推荐方案只高亮临时墩且同样使用红色
        tab.highlight_recommendation({
            "label": "测试",
            "fitness": 0.5,
            "piers": [
                {"x": 10.0, "y": 15.8, "pier_type": "temporary"},
                {"x": 10.0, "y": -15.8, "pier_type": "temporary"},
                {"x": 30.0, "y": 15.8, "pier_type": "permanent"},
            ],
        })
        self.assertEqual(len(tab.candidate_items), 2)
        for item in tab.candidate_items:
            self.assertEqual(item.pen().color().rgba(),
                             grid_widget.CANDIDATE_COLOR.rgba())
            self.assertEqual(item.brush().color().rgba(),
                             grid_widget.CANDIDATE_FILL.rgba())
        # “生成候选点位”和“生成初始种群”也共用该红色圆点绘制入口
        self.assertIn("_add_temporary_point_item", tab.random_points.__code__.co_names)
        self.assertIn("_add_temporary_point_item",
                      tab.generate_initial_population.__code__.co_names)
        tab.close()


class TestRecommendationProvenance(unittest.TestCase):
    def test_scheme_dict_includes_ratios_and_spacing_stats(self):
        solver = GeneticSolver(_grid(), ga=_params())
        ind = solver.pop[0]
        ind.fitness = 0.75
        perm_dicts = [{"x": x, "y": y, "pier_type": "permanent"}
                      for x, y in PERMS]
        item = scheme_dict("推荐方案", ind, "测试", perm_dicts,
                           solver.anchor_xs)
        self.assertIsNotNone(item["ratios"])
        for key in ("spacing_min", "spacing_max", "spacing_ratio",
                    "spacing_spread"):
            self.assertIn(key, item)
        self.assertGreaterEqual(item["spacing_max"], item["spacing_min"])
        uniform = GeneticSolver(_grid(), ga=_params("uniform"))
        item_u = scheme_dict("推荐方案", uniform.pop[0], "测试",
                             perm_dicts, uniform.anchor_xs)
        self.assertIsNone(item_u["ratios"])


class TestVariableNonUniformObstacles(unittest.TestCase):
    """等分点被禁区挡住、但存在非等分布置时不得把整段误判为空段。"""

    def _grid_block_middle_equal_points(self):
        grid = _grid()
        # 中间段 [30, 60]：k=2 等分点 45；k=3 等分点 40、50。
        # 只封住包含这些等分点的栅格列，非等分布置仍可从列内其他位置通过。
        for col in (40, 45, 50):
            for y in (Y_AMP, -Y_AMP):
                i, j = grid.world_to_cell(col + 0.5, y)
                grid.set_cell(i, j, True)
        return grid

    def test_variable_table_finds_nonuniform_layout_when_equal_points_blocked(self):
        grid = self._grid_block_middle_equal_points()
        uniform_table = anchor_segment_table(
            grid, ANCHORS, Y_AMP, MS)
        var_table = variable_segment_table(
            grid, ANCHORS, Y_AMP, MS, 60.0)
        self.assertFalse(uniform_table[1].get(2, False))
        self.assertFalse(uniform_table[1].get(3, False))
        self.assertTrue(var_table[1].get(2, False))
        # 宽30 m且最小间距10 m时，k=3只能恰好等分(40/50)，
        # 等分点被禁后k=3确实不可行；k=2仍有非等分可行解。
        self.assertFalse(var_table[1].get(3, False))

    def test_variable_population_keeps_middle_segment_populated(self):
        grid = self._grid_block_middle_equal_points()
        solver = GeneticSolver(grid, ga=_params())
        self.assertTrue(solver.variable_spacing)
        self.assertEqual(solver.repair_failures, 0)
        self.assertFalse(solver.wide_empty_relaxed)
        self.assertFalse(solver.pool_warnings)
        self.assertTrue(all(solver._segment_has_alt()))
        _assert_population(self, solver, "blocked equal points")
        for ind in solver.pop:
            counts = solver._counts_of(ind)
            self.assertGreaterEqual(counts[1], 2)
            stat = gap_stats(ind.xs, ANCHORS)
            self.assertGreaterEqual(stat["min"] + 1e-4, MS)
            self.assertLessEqual(stat["max"], 60.0 + 1e-4)
            self.assertLessEqual(stat["ratio"], 3.0 + 1e-6)
            corners = [
                (x, y) for x in ind.xs for y in (-Y_AMP, Y_AMP)]
            for x, y in corners:
                self.assertFalse(grid.is_world_forbidden(x, y))

    def test_repair_variable_never_returns_unrepaired_layout(self):
        grid = self._grid_block_middle_equal_points()
        solver = GeneticSolver(grid, ga=_params())
        ind = solver._clone(solver.pop[0])
        # 人为放入被等分点禁区挡住的等分骨架（中间段 k=2，中心 45 被禁）
        counts = (2, 2, 2)
        eq = uniform_spacing_ratios(counts)
        ind._set_xs(anchor_candidate_xs_from_ratios(
            solver.anchor_xs, counts, eq))
        ind._set_ratios(eq)
        self.assertTrue(solver._repair(ind))
        self.assertTrue(solver._layout_check(ind)["valid"])
        _assert_population(self, solver, "repair variable blocked equal")
        self.assertGreaterEqual(solver._counts_of(ind)[1], 2)

    def test_export_rejects_variable_gap_violation(self):
        solver = GeneticSolver(_grid(), ga=_params())
        solver.max_gap = 10.0  # 使当前合法个体出现超过上限的支承间距
        with self.assertRaises(ValueError) as ctx:
            solver.export_population(task_id="TASK-GAP")
        self.assertIn("导出校验失败", str(ctx.exception))
        self.assertIn("最大悬臂跨", str(ctx.exception))

    def test_truly_infeasible_variable_layout_raises_clearly(self):
        grid = self._grid_block_middle_equal_points()
        # 上限10 m时中间段只有恰好等分(40/50)的k=3可行，
        # 等分点被禁后该段实际无任何可行位置，应给出明确的可行池为空错误。
        with self.assertRaises(ValueError) as ctx:
            GeneticSolver(grid, ga=_params(max_gap=10.0))
        msg = str(ctx.exception)
        self.assertIn("不存在可行的非等间距临时墩布置", msg)
        self.assertIn("最大悬臂跨", msg)


if __name__ == "__main__":
    unittest.main()
