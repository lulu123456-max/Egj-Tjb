# -*- coding: utf-8 -*-
"""检查组合生成：X 点数应保持随机，Y 取值应恒为输入的 ±幅值。"""

import os
import sys
from collections import Counter

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.grid_modeling.grid_model import GridModel  # noqa: E402


def main():
    # 场地横跨 y=0，支持生成互为相反数的两排 y。
    grid = GridModel(0.0, -30.0, 60.0, 60.0, grid_size=1.0)
    y_amp = 15.8
    expected_y = (-y_amp, y_amp)
    x_count_counter = Counter()
    y_samples = []
    for _ in range(100):
        points = grid.combination_candidate_points(
            y_amp=y_amp, min_spacing=4.0)
        x_count = len({round(x, 6) for x, _ in points})
        x_count_counter[x_count] += 1
        y_samples.append(tuple(sorted({round(y, 3) for _, y in points})))

    print("X point-count distribution over 100 runs:",
          dict(sorted(x_count_counter.items())))
    assert len(x_count_counter) > 1, "X 点数没有随机性"
    assert set(y_samples) == {expected_y}, \
        "Y 取值应恒为输入的 ±{}: {}".format(y_amp, set(y_samples))
    print("Y value fixed at {} over 100 runs".format(expected_y))


if __name__ == "__main__":
    main()
