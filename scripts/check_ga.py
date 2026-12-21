# -*- coding: utf-8 -*-
"""遗传算法核心流程验证（无需 MIDAS / GUI，纯离线）。

检查项：
1. 初始种群生成：每个个体都满足 y 对称、x 等间距、不落禁区；
2. 变异算子：变异后仍满足全部硬约束；
3. 交叉算子：子代仍满足全部硬约束；
4. 六指标适应度：用样例 AnalysisResponse 回填，仅力学指标、无经济指标；
5. 初始种群 JSON 导出：包含多个方案（case），且 case 只含坐标；
6. 完整一代进化：导出 -> 回填适应度 -> step。
"""

import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.grid_modeling.grid_model import GridModel  # noqa: E402
from src.CoordinateGeneration.optimization.ga import (  # noqa: E402
    GeneticSolver, check_layout,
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

    print("\n全部检查通过。")


if __name__ == "__main__":
    main()
