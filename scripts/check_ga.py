# -*- coding: utf-8 -*-
"""遗传算法核心流程验证（无需 MIDAS / GUI，纯离线）。

检查项：
1. 初始种群生成：每个个体都满足 y 对称、x 等间距、不落禁区；
2. 变异算子：变异后仍满足全部硬约束；
3. 交叉算子：子代仍满足全部硬约束；
4. 六指标适应度：用样例 AnalysisResponse 回填，仅力学指标、无经济指标；
5. 初始种群 JSON 导出：包含多个方案（case），且 case 只含坐标；
6. 完整一代进化：导出 -> 回填适应度 -> step；
7. 固定 Y 幅值：y 恒为 ±Y（不纳入编码）；
8. 个数基因（x 列数 ±1）变异与跨列数交叉，子代仍满足约束；
9. 多目标 GA（离线代理模型）：Pareto 前沿无断层（相邻解最大间隔 < 10%），
   两端分别对应“支墩数目最少”与“力学优先”，并输出每代档案；
10. 同 seed 重跑前沿差异 < 1%。
"""

import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.grid_modeling.grid_model import GridModel  # noqa: E402
from src.CoordinateGeneration.optimization.ga import (  # noqa: E402
    GeneticSolver, check_layout, dominates,
)


def build_grid():
    """研究区域横跨 y=0（-30~+30），并设置少量禁区。"""
    grid = GridModel(0.0, -30.0, 120.0, 60.0, grid_size=1.0)
    for j in range(2, 12):
        grid.set_cell(30, j, True)     # 下半区一片禁区
        grid.set_cell(31, j, True)
    for j in range(48, 58):
        grid.set_cell(80, j, True)     # 上半区一片禁区
    return grid


GA_PARAMS = {
    "pop_size": 12,
    "max_gen": 50,
    "elite": 2,
    "pc": 0.9,
    "pm": 0.5,
    "n_min": 3,
    "n_max": 8,
    "min_spacing": 10.0,
    "sigma_y": 4.0,
    "sigma_x": 4.0,
    "seed": 42,
}


def assert_individual_valid(ind, grid, min_spacing, tag):
    res = check_layout(ind.genes, grid, min_spacing=min_spacing)
    assert res["valid"], "[{}] 约束违反: {}".format(tag, res["violations"])
    return res


def _scale_mechanics(obj, factor):
    """按比例缩放样例 mechanics 的指标 value（用于离线代理评价）。"""
    if isinstance(obj, dict):
        return {
            k: (round(v * factor, 4)
                if k == "value" and isinstance(v, (int, float))
                and not isinstance(v, bool)
                else _scale_mechanics(v, factor))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_scale_mechanics(v, factor) for v in obj]
    return obj


def _surrogate_factor(ind, grid, n_max):
    """离线代理力学缩放因子：墩数越多/覆盖越均匀 -> 越小（力学越好）。"""
    margin = grid.grid_size * 0.5
    x_lo = grid.x0 + margin
    x_hi = grid.x0 + grid.width - margin
    span = x_hi - x_lo
    left_gap = (ind.xs[0] - x_lo) / span
    right_gap = (x_hi - ind.xs[-1]) / span
    return 0.42 + 0.045 * (n_max - ind.n_x) + 0.04 * (left_gap + right_gap)


def run_mo_evolution(template, seed, max_gen=40):
    """离线多目标进化（每代导出→代理评价→回填→非支配进化），返回 solver。"""
    grid = GridModel(0.0, -30.0, 200.0, 60.0, grid_size=1.0)
    params = {
        "pop_size": 20, "max_gen": max_gen, "elite": 4,
        "pc": 0.9, "pm": 0.6, "p_count": 0.35,
        "n_min": 2, "n_max": 16, "min_spacing": 10.0,
        "y_amp": 15.8, "sigma_x": 8.0, "seed": seed,
    }
    solver = GeneticSolver(grid, ga=params)
    for gen in range(max_gen):
        req = solver.export_population(generation=gen)
        results = []
        for case in req["cases"]:
            idx = solver._case_to_index[case["case_id"]]
            ind = solver.pop[idx]
            factor = _surrogate_factor(ind, grid, params["n_max"])
            results.append({
                "case_id": case["case_id"], "status": "success",
                "mechanics": _scale_mechanics(template, factor),
                "analysis_info": {}, "error": None,
            })
        response = {
            "schema_version": "1.1",
            "message_type": "AnalysisResponse",
            "task_id": "TASK-MO-OFFLINE",
            "project_id": "TiedArchBridge_Push_01",
            "sender": "A", "receiver": "B",
            "created_at": "2026-12-16T09:00:00+08:00",
            "status": "completed",
            "units": {"stress": "MPa"},
            "results": results,
            "failed_case_ids": [],
        }
        applied = solver.apply_response(response)
        assert applied["applied"] == solver.pop_size, \
            "第 {} 代回填数量不符: {}".format(gen, applied)
        if not solver.step():
            break
    return solver, params


def main():
    grid = build_grid()
    solver = GeneticSolver(grid, ga=GA_PARAMS)

    # ---- 1. 初始种群 ----
    assert len(solver.pop) == GA_PARAMS["pop_size"], "初始种群规模不符"
    for i, ind in enumerate(solver.pop):
        assert_individual_valid(ind, grid, GA_PARAMS["min_spacing"],
                                "初始个体#{}".format(i + 1))
        assert not any(len(g) != 2 for g in ind.genes), "基因含非坐标字段"
    print("[1] 初始种群 {} 个个体，全部满足约束，编码仅含 (x,y)".format(len(solver.pop)))

    # ---- 2. 变异算子（放大概率确保触发）----
    src = solver.pop[0]
    mut_count = 0
    for _ in range(200):
        child = type(src)(src.xs, src.a)
        solver._mutate(child)
        solver._repair(child)
        assert_individual_valid(child, grid, GA_PARAMS["min_spacing"], "变异子代")
        if child.a != src.a or child.xs != src.xs:
            mut_count += 1
    assert mut_count > 0, "变异从未改变个体"
    print("[2] 变异 200 次全部满足约束，其中 {} 次产生实际变化".format(mut_count))

    # ---- 3. 交叉算子 ----
    cross_count = 0
    for _ in range(200):
        p1, p2 = solver.pop[0], solver.pop[1]
        c1, c2 = solver._crossover(p1, p2)
        for child in (c1, c2):
            solver._repair(child)
            assert_individual_valid(child, grid, GA_PARAMS["min_spacing"], "交叉子代")
        if c1.a != p1.a or c1.xs != p1.xs:
            cross_count += 1
    assert cross_count > 0, "交叉从未产生差异"
    print("[3] 交叉 200 次，子代全部满足约束，其中 {} 次产生差异".format(cross_count))

    # ---- 4. 六指标适应度（无经济指标）----
    resp_path = os.path.join(BASE_DIR, "examples", "analysis_response_sample.json")
    with open(resp_path, "r", encoding="utf-8") as fp:
        sample = json.load(fp)
    template = sample["results"][0]["mechanics"]

    # 为种群中每个 case 构造一条响应，case_id 与导出时一致
    request = solver.export_population()
    results = []
    for case in request["cases"]:
        results.append({
            "case_id": case["case_id"],
            "status": "success",
            "mechanics": json.loads(json.dumps(template)),
            "analysis_info": {},
            "error": None,
        })
    response = {
        "schema_version": "1.1",
        "message_type": "AnalysisResponse",
        "task_id": "TASK-TEST",
        "project_id": "TiedArchBridge_Push_01",
        "sender": "A", "receiver": "B",
        "created_at": "2026-12-16T09:00:00+08:00",
        "status": "completed",
        "units": {"stress": "MPa"},
        "results": results,
        "failed_case_ids": [],
    }
    applied = solver.apply_response(response)
    assert applied["applied"] == solver.pop_size, "适应度回填数量不符: {}".format(applied)
    assert applied["missing"] == [], "有 case 未匹配: {}".format(applied["missing"])
    finites = solver._finite_indices()
    assert len(finites) == solver.pop_size, "适应度非有限值"
    metric_keys = set(solver.pop[0].indicators.keys())
    expected = {"guide_combined", "guide_shear", "arch_combined",
                "arch_shear", "tie_combined", "tie_shear"}
    assert metric_keys == expected, "六指标不符: {}".format(metric_keys)
    print("[4] 六指标适应度回填成功（{} 项，无经济指标），score={:.6f}".format(
        len(metric_keys), solver.pop[0].fitness))

    # ---- 5. 初始种群 JSON 导出（多方案，坐标 + 墩位类型）----
    out_path = os.path.join(BASE_DIR, "exports", "check_ga_initial_population.json")
    req = solver.export_population(generation=0, path=out_path)
    assert len(req["cases"]) > 1, "导出的方案数不为多个"
    first_pier = req["cases"][0]["piers"][0]
    # Spec v1.1：pier 含 pier_type（缺省 temporary），不再断言"仅坐标"
    assert set(first_pier.keys()) == {"pier_id", "x", "y", "pier_type"}, \
        "pier 字段不符: {}".format(first_pier.keys())
    assert all(p["pier_type"] == "temporary"
               for c in req["cases"] for p in c["piers"]), \
        "初始种群应全为临时墩"
    assert os.path.exists(out_path), "JSON 未写盘"
    print("[5] 初始种群 JSON 导出 {} 个方案，pier 含 x/y/pier_type，已写盘".format(
        len(req["cases"])))

    # ---- 6. 完整一代进化 ----
    solver.step()
    for i, ind in enumerate(solver.pop):
        assert_individual_valid(ind, grid, GA_PARAMS["min_spacing"],
                                "第1代个体#{}".format(i + 1))
    assert solver.gen == 1, "代数未推进"
    assert solver.best_history, "最优历史为空"
    print("[6] 完成第 1 代进化，新种群 {} 个个体全部满足约束".format(len(solver.pop)))

    # ---- 7. 固定 Y 幅值：与“生成候选点位”同一输入框逻辑 ----
    for y_amp in (15.8, 12.5):
        fixed_params = dict(GA_PARAMS, y_amp=y_amp)
        fixed = GeneticSolver(grid, ga=fixed_params)
        for i, ind in enumerate(fixed.pop):
            assert abs(ind.a - y_amp) < 1e-9, \
                "初始个体#{} 幅值 {} != {}".format(i + 1, ind.a, y_amp)
            ys = sorted({round(y, 6) for _, y in ind.genes})
            assert ys == [round(-y_amp, 6), round(y_amp, 6)], \
                "初始个体#{} y 取值错误: {}".format(i + 1, ys)
            assert_individual_valid(ind, grid, GA_PARAMS["min_spacing"],
                                    "固定幅值初始个体#{}".format(i + 1))
        # 交叉 / 变异 200 次后仍保持固定幅值
        for _ in range(200):
            p1, p2 = fixed.pop[0], fixed.pop[1]
            c1, c2 = fixed._crossover(p1, p2)
            for child in (c1, c2):
                fixed._mutate(child)
                fixed._repair(child)
                assert abs(child.a - y_amp) < 1e-9, \
                    "交叉/变异后幅值漂移: {}".format(child.a)
        # 导出 JSON 的 y 也必须是输入值
        req_fixed = fixed.export_population()
        for case in req_fixed["cases"]:
            for pier in case["piers"]:
                assert abs(abs(pier["y"]) - y_amp) < 1e-6, \
                    "导出 JSON 中 y 不是 ±{}: {}".format(y_amp, pier["y"])
        # 回填适应度后进化一代，子代仍固定
        results_fixed = [{
            "case_id": case["case_id"], "status": "success",
            "mechanics": json.loads(json.dumps(template)),
            "analysis_info": {}, "error": None,
        } for case in req_fixed["cases"]]
        resp_fixed = dict(response, results=results_fixed)
        assert fixed.apply_response(resp_fixed)["applied"] == fixed.pop_size
        fixed.step()
        assert all(abs(ind.a - y_amp) < 1e-9 for ind in fixed.pop), \
            "进化后幅值漂移"
        print("[7] 固定 Y 幅值 {:.1f} m：初始/交叉变异/导出/进化后 y 恒为 ±{:.1f}".format(
            y_amp, y_amp))

    # ---- 8. 个数基因（x 列数 ±1）与跨列数交叉 ----
    count_params = dict(GA_PARAMS, y_amp=15.8, p_count=1.0, pm=1.0)
    count_solver = GeneticSolver(grid, ga=count_params)
    src = count_solver.pop[0]
    n_seen = {src.n_x}
    for base in count_solver.pop[:6]:
        for _ in range(40):
            child = type(src)(base.xs, base.a)
            count_solver._mutate(child)
            count_solver._repair(child)
            assert_individual_valid(child, grid, GA_PARAMS["min_spacing"],
                                    "个数变异子代")
            assert abs(child.a - 15.8) < 1e-9, "Y 幅值漂移：{}".format(child.a)
            n_seen.add(child.n_x)
    assert len(n_seen) > 1, "个数基因变异未改变列数"
    assert n_seen <= set(count_solver._feasible_n), "变异列数越界: {}".format(n_seen)
    p_small = type(src)([5.0, 20.0, 35.0], 15.8)                 # 3 列 / 6 墩
    p_big = type(src)([5.0, 15.0, 25.0, 35.0, 45.0], 15.8)       # 5 列 / 10 墩
    swapped = set()
    for _ in range(60):
        c1, c2 = count_solver._crossover(p_small, p_big)
        for child in (c1, c2):
            count_solver._repair(child)
            assert_individual_valid(child, grid, GA_PARAMS["min_spacing"],
                                    "跨列数交叉子代")
        assert {c1.pier_count, c2.pier_count} == {6, 10}, "交叉未互换列数"
        swapped.add((c1.pier_count, c2.pier_count))
    assert swapped == {(6, 10), (10, 6)}, "跨列数交叉方向不完整: {}".format(swapped)
    print("[8] 个数基因：变异可改变列数（{} 种），交叉可互换列数且子代均合法".format(
        len(n_seen)))

    # ---- 9. 多目标进化（离线代理模型）：前沿无断层 + 两端 + 每代档案 ----
    solver_mo, mo_params = run_mo_evolution(template, seed=42, max_gen=40)
    assert len(solver_mo.front_history) == mo_params["max_gen"], \
        "每代档案条数不符: {}".format(len(solver_mo.front_history))
    assert [r["gen"] for r in solver_mo.front_history] == list(
        range(mo_params["max_gen"])), "每代档案的代数序号不连续"
    assert all(r["front"] for r in solver_mo.front_history), "存在空前沿的档案"
    front = solver_mo.pareto_front()
    assert front, "Pareto 前沿为空"
    counts = [ind.pier_count for ind in front]
    assert counts == sorted(counts) and len(counts) == len(set(counts)), \
        "前沿墩数未严格递增：{}".format(counts)
    count_range = counts[-1] - counts[0]
    max_gap = max(counts[i + 1] - counts[i] for i in range(len(counts) - 1))
    gap_ratio = max_gap / count_range
    assert gap_ratio < 0.10, \
        "Pareto 前沿有断层：最大相邻间隔 {:.2%} >= 10%".format(gap_ratio)
    min_count = 2 * mo_params["n_min"]
    max_count = 2 * mo_params["n_max"]
    assert counts[0] == min_count, "前沿最少墩端 {} != {}".format(
        counts[0], min_count)
    assert counts[-1] == max_count, "前沿最多墩端 {} != {}".format(
        counts[-1], max_count)
    best_score = min(ind.fitness for ind in front)
    assert abs(front[-1].fitness - best_score) < 1e-9, "力学最优端不在前沿末端"
    for i in range(len(front)):
        for j in range(i + 1, len(front)):
            assert not dominates(front[i], front[j]), \
                "前沿内含被支配解：{} / {}".format(front[i], front[j])
    print("[9] 多目标进化 {} 代：前沿 {} 个解，墩数 {}~{}，最大相邻间隔 {:.1%} < 10%，"
          "两端=最少墩/力学优先，每代档案 {} 条".format(
              mo_params["max_gen"], len(front), counts[0], counts[-1],
              gap_ratio, len(solver_mo.front_history)))

    # ---- 10. 同 seed 重跑前沿差异 < 1% ----
    solver_mo2, _ = run_mo_evolution(template, seed=42, max_gen=40)
    front2 = solver_mo2.pareto_front()
    scores1 = {ind.pier_count: ind.fitness for ind in front}
    scores2 = {ind.pier_count: ind.fitness for ind in front2}
    assert set(scores1) == set(scores2), \
        "同 seed 重跑前沿墩数集合不一致: {} vs {}".format(
            sorted(scores1), sorted(scores2))
    denom = max(scores1.values()) - min(scores1.values())
    max_diff = max(abs(scores1[c] - scores2[c]) for c in scores1)
    diff_ratio = max_diff / denom if denom > 0 else 0.0
    assert diff_ratio < 0.01, \
        "同 seed 重跑前沿差异 {:.2%} >= 1%".format(diff_ratio)
    print("[10] 同 seed 重跑前沿差异 {:.4%} < 1%，墩数集合完全一致".format(
        diff_ratio))

    print("\n全部检查通过。")


if __name__ == "__main__":
    main()
