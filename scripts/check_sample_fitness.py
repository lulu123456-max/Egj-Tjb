# -*- coding: utf-8 -*-
"""用样例 A -> B 响应验证适应度函数。"""

import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.optimization.fitness import calculate_fitness  # noqa: E402


def main():
    response_path = os.path.join(BASE_DIR, "examples", "analysis_response_sample.json")
    with open(response_path, "r", encoding="utf-8") as fp:
        response = json.load(fp)

    result = response["results"][0]
    fitness = calculate_fitness(result, soft_penalty=0.0)

    print("case_id:", result["case_id"])
    print("score:", fitness["score"])
    print("feasible:", fitness["feasible"])
    print("utilizations:", json.dumps(fitness["utilizations"], ensure_ascii=False))
    print("exceeded_metrics:", fitness["exceeded_metrics"])


if __name__ == "__main__":
    main()
