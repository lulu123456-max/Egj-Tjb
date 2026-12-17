# -*- coding: utf-8 -*-
"""验证“X 等间距点 × Y 两个相反数”组合生成规则。

规则：
- X 方向生成若干点，相邻 X 间距完全相同；
- Y 方向生成两个互为相反数的值 ±a（关于 y=0 对称）；
- 两者笛卡尔积得到临时墩坐标；
- X 间距与 Y 间距均 >= 最小间距，且避开禁布栅格。
"""

import math
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.grid_modeling.grid_model import GridModel  # noqa: E402


MIN_SPACING = 4.0
Y_AMP = 15.8


def build_grid():
    # 场地横跨 y=0（y ∈ [-30, 30]），才能生成互为相反数的两排 y。
    grid = GridModel(0.0, -30.0, 60.0, 60.0, grid_size=1.0)
    # 人为设置少量禁区，验证生成点仍避开禁布栅格。
    for j in range(10, 30):
        grid.set_cell(20, j, True)
    return grid


def verify(points, grid):
    assert points, "未生成任何点位"

    xs = sorted({round(x, 6) for x, _ in points})
    ys = sorted({round(y, 6) for _, y in points})

    assert len(ys) == 2, "Y 取值应恰好为 2 个: {}".format(ys)
    assert len(xs) >= 2, "X 取值应至少为 2 个: {}".format(xs)
    assert len(points) == len(xs) * len(ys), "点数应为 X×Y 笛卡尔积"

    # X 等间距（浮点乘法会有 ~1e-6 微差，用容差判断）
    steps = [b - a for a, b in zip(xs, xs[1:])]
    assert max(steps) - min(steps) < 1e-5, "X 间距不完全相同: {}".format(steps)
    assert steps[0] >= MIN_SPACING - 1e-9, "X 间距小于最小间距"

    # Y 两值为用户输入的 ±Y_AMP，互为相反数且等于输入幅值
    assert abs(ys[0] + ys[1]) < 1e-9, "Y 两值不互为相反数: {}".format(ys)
    assert abs(ys[0] + Y_AMP) < 1e-9 and abs(ys[1] - Y_AMP) < 1e-9, \
        "Y 两值不等于输入的 ±{}: {}".format(Y_AMP, ys)
    assert ys[1] - ys[0] >= MIN_SPACING - 1e-9, "Y 间距小于最小间距"

    # 全部点避开禁区，且任意两点距离满足最小间距
    for x, y in points:
        assert not grid.is_world_forbidden(x, y), (x, y)
    for a_idx, (ax, ay) in enumerate(points):
        for bx, by in points[a_idx + 1:]:
            dist = math.hypot(ax - bx, ay - by)
            assert dist >= MIN_SPACING - 1e-9, (ax, ay, bx, by, dist)

    return xs, ys


def main():
    grid = build_grid()
    points = grid.combination_candidate_points(
        y_amp=Y_AMP, min_spacing=MIN_SPACING)
    xs, ys = verify(points, grid)
    print("combination points ok")
    print("  X (等间距): {}".format([round(v, 2) for v in xs]))
    print("  X 间距: {:.2f} m".format(xs[1] - xs[0]))
    print("  Y (输入幅值 ±{}): {}".format(Y_AMP, [round(v, 2) for v in ys]))
    print("  组合点数: {}".format(len(points)))

    # 极小场地 + 过大间距 -> 无法生成
    tiny = GridModel(0.0, 0.0, 3.0, 3.0, grid_size=0.5)
    assert tiny.combination_candidate_points(min_spacing=20.0) == []
    print("min spacing guard ok")


if __name__ == "__main__":
    main()
