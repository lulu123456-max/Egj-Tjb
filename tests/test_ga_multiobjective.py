# -*- coding: utf-8 -*-
"""FP-B-04-01 多目标遗传算法单测（离线，不需要 MIDAS / GUI）。

覆盖：
1. Pareto 支配规则（正常 / 同目标 / 未评价个体）；
2. 快速非支配排序与拥挤度距离；
3. 个数基因（x 列数 ±1）变异与跨列数交叉，子代仍满足全部硬约束；
4. 跨代 Pareto 档案：非支配保留、被支配剔除、去重；
5. 每代前沿档案 front_history 与 checkpoint/restore 完整保留。
"""
from __future__ import annotations

import json
import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.grid_modeling.grid_model import GridModel  # noqa: E402
from src.CoordinateGeneration.optimization.ga import (  # noqa: E402
    GeneticSolver,
    Individual,
    check_layout,
    crowding_distance,
    dominates,
    fast_non_dominated_sort,
)


def _grid():
    """研究区域 0..200 × -30..30，可容纳 2..16 列（最小间距 10 m）。"""
    return GridModel(0.0, -30.0, 200.0, 60.0, grid_size=1.0)


GA = {
    "pop_size": 8, "max_gen": 5, "elite": 2,
    "pc": 0.9, "pm": 1.0, "p_count": 1.0,
    "n_min": 2, "n_max": 6, "min_spacing": 10.0,
    "y_amp": 15.8, "sigma_x": 4.0, "seed": 11,
}


def _mechanics(scale=1.0):
    """六项指标齐全的 mechanics（复制样例结构并按 scale 缩放指标值）。"""
    with open(ROOT / "examples" / "analysis_response_sample.json",
              encoding="utf-8") as fp:
        template = json.load(fp)["results"][0]["mechanics"]

    def scale_values(obj):
        if isinstance(obj, dict):
            return {
                k: (round(v * scale, 4)
                    if k == "value" and isinstance(v, (int, float))
                    and not isinstance(v, bool)
                    else scale_values(v))
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [scale_values(v) for v in obj]
        return obj

    return scale_values(template)


def _response(case_ids, scale_fn):
    results = []
    for case_id in case_ids:
        results.append({
            "case_id": case_id,
            "status": "success",
            "mechanics": _mechanics(scale_fn(case_id)),
            "analysis_info": {},
            "error": None,
        })
    return {
        "schema_version": "1.1",
        "message_type": "AnalysisResponse",
        "task_id": "TASK-MO-TEST",
        "project_id": "TiedArchBridge_Push_01",
        "sender": "A", "receiver": "B",
        "created_at": "2026-12-16T09:00:00+08:00",
        "status": "completed",
        "units": {"stress": "MPa"},
        "results": results,
        "failed_case_ids": [],
    }


class TestDominance(unittest.TestCase):
    def test_dominates_normal(self):
        a = Individual([0.0, 20.0], 15.8, fitness=1.0)   # 4 墩
        b = Individual([0.0, 20.0], 15.8, fitness=2.0)   # 4 墩
        self.assertTrue(dominates(a, b))
        self.assertFalse(dominates(b, a))

    def test_equal_objectives_do_not_dominate(self):
        a = Individual([0.0, 20.0], 15.8, fitness=1.0)
        b = Individual([5.0, 25.0], 15.8, fitness=1.0)
        self.assertFalse(dominates(a, b))
        self.assertFalse(dominates(b, a))

    def test_tradeoff_does_not_dominate(self):
        cheap = Individual([0.0, 20.0], 15.8, fitness=3.0)   # 4 墩，力学差
        better = Individual([0.0, 10.0, 20.0], 15.8, fitness=1.0)  # 6 墩，力学好
        self.assertFalse(dominates(cheap, better))
        self.assertFalse(dominates(better, cheap))

    def test_un_evaluated_is_dominated_by_evaluated(self):
        ok = Individual([0.0, 20.0], 15.8, fitness=1.0)
        inf = Individual([0.0, 20.0], 15.8)  # fitness=inf
        self.assertTrue(dominates(ok, inf))
        self.assertFalse(dominates(inf, ok))
        self.assertFalse(dominates(inf, inf))


class TestSortingAndCrowding(unittest.TestCase):
    def test_fast_non_dominated_sort_layers(self):
        # (fitness, pier_count)：(1,10) 与 (2,4) 互不支配；(3,12) 被 (1,10) 支配
        pop = [
            Individual([0.0, 10.0, 20.0, 30.0, 40.0], 15.8, fitness=1.0),  # 10 墩
            Individual([0.0, 10.0], 15.8, fitness=2.0),                     # 4 墩
            Individual([0.0, 10.0, 20.0, 30.0, 40.0, 50.0], 15.8, fitness=3.0),  # 12 墩
        ]
        fronts = fast_non_dominated_sort(pop)
        self.assertEqual(len(fronts), 2)
        self.assertEqual(set(fronts[0]), {0, 1})
        self.assertEqual(fronts[1], [2])

    def test_crowding_distance_boundaries_and_middle(self):
        points = [(1.0, 10.0), (2.0, 6.0), (3.0, 2.0)]  # 相邻等间隔
        dist = crowding_distance(points)
        self.assertTrue(math.isinf(dist[0]))
        self.assertTrue(math.isinf(dist[2]))
        self.assertAlmostEqual(dist[1], 2.0, places=6)  # 每个目标各贡献 1.0

    def test_crowding_distance_small_front(self):
        self.assertEqual(crowding_distance([]), [])
        self.assertEqual(crowding_distance([(1.0, 4.0)]), [float("inf")])
        self.assertEqual(crowding_distance([(1.0, 4.0), (2.0, 6.0)]),
                         [float("inf"), float("inf")])


class TestEncodingOperators(unittest.TestCase):
    def test_mutation_can_change_pier_count(self):
        solver = GeneticSolver(_grid(), ga=GA)  # p_count=1.0：变异只改个数
        src = solver.pop[0]
        counts = set()
        n_x_values = set()
        for _ in range(60):
            child = Individual(src.xs, src.a)
            solver._mutate(child)
            solver._repair(child)
            layout = check_layout(child.genes, solver.grid, solver.min_spacing)
            self.assertTrue(layout["valid"], layout["violations"])
            self.assertAlmostEqual(child.a, GA["y_amp"], places=9)
            n_x_values.add(child.n_x)
            counts.add(child.pier_count)
        self.assertGreater(len(n_x_values), 1, "个数基因应可变异出不同列数")
        self.assertTrue(all(n in solver._feasible_n for n in n_x_values))
        self.assertEqual(counts, {2 * n for n in n_x_values})

    def test_crossover_transfers_count_gene(self):
        solver = GeneticSolver(_grid(), ga=GA)
        p1 = Individual([0.0, 20.0], 15.8)               # 2 列 / 4 墩
        p2 = Individual([0.0, 10.0, 20.0, 30.0], 15.8)   # 4 列 / 8 墩
        seen_pairs = set()
        for _ in range(80):
            c1, c2 = solver._crossover(p1, p2)
            solver._repair(c1)
            solver._repair(c2)
            for child in (c1, c2):
                layout = check_layout(child.genes, solver.grid, solver.min_spacing)
                self.assertTrue(layout["valid"], layout["violations"])
            self.assertEqual({c1.pier_count, c2.pier_count}, {4, 8})
            seen_pairs.add((c1.pier_count, c2.pier_count))
        self.assertEqual(seen_pairs, {(4, 8), (8, 4)})

    def test_y_not_encoded(self):
        """用户 Y 值固定 ±Y，不属于编码基因：初始化/变异后 y 恒为 ±y_amp。"""
        solver = GeneticSolver(_grid(), ga=GA)
        for ind in solver.pop:
            self.assertAlmostEqual(ind.a, GA["y_amp"], places=9)
            ys = sorted({round(y, 6) for _, y in ind.genes})
            self.assertEqual(ys, [-GA["y_amp"], GA["y_amp"]])


class TestParetoArchive(unittest.TestCase):
    def test_archive_keeps_front_and_prunes_dominated(self):
        solver = GeneticSolver(_grid(), ga={"pop_size": 4, "n_min": 2, "n_max": 4,
                                            "min_spacing": 10.0, "y_amp": 15.8,
                                            "seed": 3}, )
        self.assertEqual(solver.pareto_front(), [])
        req = solver.export_population()
        # 按个体列数给定缩放：少墩个体力学差、多墩个体力学好 -> 两两互不支配
        case_scale = {
            case_id: 1.0 - 0.1 * (solver.pop[idx].n_x - 2)
            for case_id, idx in solver._case_to_index.items()
        }
        solver.apply_response(_response(
            list(case_scale), lambda cid: case_scale[cid]))
        front = solver.pareto_front()
        self.assertTrue(front)
        for i in range(len(front)):
            for j in range(len(front)):
                if i != j:
                    self.assertFalse(dominates(front[i], front[j]))
        # 再回填一批被支配个体：同墩数更差 / 更多墩且更差，档案只保留非支配
        solver.apply_response(_response(
            list(case_scale), lambda cid: 5.0))
        front_after = solver.pareto_front()
        self.assertTrue(front_after)
        for ind in front_after:
            self.assertTrue(math.isfinite(ind.fitness))
        # 档案内布局去重
        sigs = [ind.signature() for ind in solver.archive]
        self.assertEqual(len(sigs), len(set(sigs)))


class TestFrontHistoryAndCheckpoint(unittest.TestCase):
    def test_front_history_and_checkpoint_restore(self):
        solver = GeneticSolver(_grid(), ga=GA)
        for gen in range(2):
            req = solver.export_population(generation=gen)
            ids = [c["case_id"] for c in req["cases"]]
            # 力学得分随列数单调变好：列数越少 score 越高
            case_scale = {cid: 1.0 - 0.05 * solver.pop[idx].n_x
                          for cid, idx in solver._case_to_index.items()}
            solver.apply_response(_response(ids, lambda cid: case_scale[cid]))
            solver.step()

        self.assertEqual(len(solver.front_history), 2)
        self.assertEqual([r["gen"] for r in solver.front_history], [0, 1])
        for record in solver.front_history:
            self.assertTrue(record["front"])
            for item in record["front"]:
                self.assertIn("pier_count", item)
                self.assertIn("score", item)
        self.assertEqual(len(solver.best_history), 2)

        ck = solver.checkpoint()
        self.assertIn("archive", ck)
        self.assertEqual(len(ck["front_history"]), 2)
        restored = GeneticSolver(_grid(), ga=GA)
        restored.restore(ck)
        self.assertEqual(restored.gen, solver.gen)
        self.assertEqual(len(restored.archive), len(solver.archive))
        self.assertEqual(
            [ind.signature() for ind in restored.pareto_front()],
            [ind.signature() for ind in solver.pareto_front()],
        )
        self.assertEqual(restored.front_history, solver.front_history)


if __name__ == "__main__":
    unittest.main(verbosity=2)
