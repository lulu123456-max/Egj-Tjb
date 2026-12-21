# -*- coding: utf-8 -*-
"""双目标适应度自检（FP-B-03-02，离线，不需要 MIDAS / GUI）。

覆盖验收标准：
1. 同一方案分别给出力学得分与临时支墩数目两个目标值；
2. 支墩数目目标随个体实际墩数变化；
3. 支墩数目只计临时墩，永久墩始终不计入；
4. 正常 / 边界 / 异常路径均有断言。
"""

import json
import math
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.optimization.fitness import (  # noqa: E402
    calculate_fitness,
    count_temporary_piers,
)
from src.CoordinateGeneration.optimization.ga import Individual  # noqa: E402
from src.midas_opt.contracts import Pier  # noqa: E402


def _check(condition, message):
    if not condition:
        raise AssertionError(message)
    print("  [OK] {}".format(message))


def main():
    with open(os.path.join(BASE_DIR, "examples", "analysis_response_sample.json"),
              "r", encoding="utf-8") as fp:
        result = json.load(fp)["results"][0]

    print("[1] 同一方案输出两个目标值")
    r4 = calculate_fitness(result, pier_count=4)
    r8 = calculate_fitness(result, pier_count=8)
    _check(r4["error"] is None and math.isfinite(r4["score"]),
           "力学得分正常计算")
    _check(r4["pier_count"] == 4 and r8["pier_count"] == 8,
           "支墩数目目标随实际墩数变化（4 vs 8）")
    _check(r4["score"] == r8["score"],
           "力学得分与墩数相互独立")

    print("[2] 边界：墩数为 0 / 省略 pier_count")
    r0 = calculate_fitness(result, pier_count=0)
    _check(r0["error"] is None and r0["pier_count"] == 0, "0 墩边界合法")
    r_no = calculate_fitness(result)
    _check(r_no["error"] is None and r_no["pier_count"] is None,
           "省略 pier_count 向后兼容")

    print("[3] 异常：非法 pier_count 拒绝")
    for bad in (-1, 2.5, "6", True):
        r_bad = calculate_fitness(result, pier_count=bad)
        _check(r_bad["score"] == math.inf and r_bad["error"],
               "非法 pier_count={!r} 被拒绝".format(bad))

    print("[4] 永久墩不计入墩数")
    piers = [
        {"pier_id": "T01", "x": 1.0, "y": 15.8, "pier_type": "temporary"},
        {"pier_id": "F01", "x": 2.0, "y": 15.8, "pier_type": "permanent"},
        {"pier_id": "P03", "x": 3.0, "y": 15.8},
        Pier(4.0, 15.8, pier_type="permanent"),
    ]
    _check(count_temporary_piers(piers) == 2,
           "2 临时 + 2 永久（含缺省类型）只计 2 个临时墩")

    print("[5] 个体墩数口径")
    ind = Individual([0.0, 10.0], 15.8)
    _check(ind.pier_count == 4 and ind.pier_count == len(ind.genes),
           "个体 pier_count = 临时墩坐标数（不含永久墩）")

    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
