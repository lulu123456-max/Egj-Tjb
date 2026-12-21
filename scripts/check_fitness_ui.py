# -*- coding: utf-8 -*-
"""适应度参数面板验证（offscreen，无需 MIDAS）。

检查项：
1. 面板存在六项指标，限值/权重 spinbox 与配置默认一致；
2. 权重合计默认等于 1，提示文本正确；
3. 修改权重后合计提示更新，并提示“不等于 1”；
4. _collect_fitness_config() 正确覆盖 penalty_big 与六项指标的限值/权重；
5. 收集到的 config 真正影响 calculate_fitness 的结果。
"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.CoordinateGeneration.grid_modeling.grid_widget import GridTab  # noqa: E402
from src.CoordinateGeneration.optimization.config import (  # noqa: E402
    default_fitness_config,
)
from src.CoordinateGeneration.optimization.fitness import calculate_fitness  # noqa: E402


def make_response(value):
    """构造一个六指标都等于 value (MPa) 的样例 AnalysisResponse 结果项。"""
    return {
        "status": "success",
        "mechanics": {
            "guide_beam": {
                "combined_stress_max_abs_mpa": {"value": value},
                "shear_stress_max_abs_mpa": {"value": value},
            },
            "main_girder": {
                "main_arch": {
                    "combined_stress_max_abs_mpa": {"value": value},
                    "shear_stress_max_abs_mpa": {"value": value},
                },
                "tie_beam": {
                    "combined_stress_max_abs_mpa": {"value": value},
                    "shear_stress_max_abs_mpa": {"value": value},
                },
            },
        },
    }


def main():
    app = QApplication.instance() or QApplication([])

    widget = GridTab()
    defaults = default_fitness_config()
    metrics = defaults["metrics"]

    # 1. 结构与默认值
    assert len(widget._fitness_metric_keys) == 6, "应有六项力学指标"
    assert widget._fitness_metric_keys == [m["key"] for m in metrics], \
        "指标顺序应与配置一致"
    for metric in metrics:
        key = metric["key"]
        assert abs(widget._fitness_limit_boxes[key].value()
                   - metric["limit_mpa"]) < 1e-6, \
            "[{}] 限值默认值不符".format(key)
        assert abs(widget._fitness_weight_boxes[key].value()
                   - metric["weight"]) < 1e-4, \
            "[{}] 权重默认值不符".format(key)
    assert abs(widget.sp_penalty_big.value()
               - defaults["penalty_big"]) < 1e-6, "惩罚系数默认值不符"
    print("[1/5] 面板结构与默认值 OK")

    # 2. 权重合计默认提示（1/6 按 4 位小数显示为 0.1667，合计 1.0002，容差内视为 1）
    assert "不等于" not in widget.lbl_weight_sum.text(), \
        "默认合计不应给出警告：{}".format(widget.lbl_weight_sum.text())
    total_default = sum(widget._fitness_weight_boxes[k].value()
                        for k in widget._fitness_metric_keys)
    assert abs(total_default - 1.0) < 1e-3, \
        "默认权重合计应接近 1：{:.4f}".format(total_default)
    print("[2/5] 默认权重合计提示 OK")

    # 3. 修改权重后提示更新
    first = widget._fitness_metric_keys[0]
    widget._fitness_weight_boxes[first].setValue(0.5)
    assert "不等于" in widget.lbl_weight_sum.text(), \
        "权重改为 0.5 后应提示不等于 1：{}".format(widget.lbl_weight_sum.text())
    print("[3/5] 权重合计实时提示 OK")

    # 4. 参数收集覆盖配置
    widget._fitness_limit_boxes[first].setValue(300.0)
    widget.sp_penalty_big.setValue(20000.0)
    cfg = widget._collect_fitness_config()
    assert cfg["penalty_big"] == 20000.0, "惩罚系数未写入配置"
    first_metric = next(m for m in cfg["metrics"] if m["key"] == first)
    assert first_metric["limit_mpa"] == 300.0, "限值未写入配置"
    assert abs(first_metric["weight"] - 0.5) < 1e-6, "权重未写入配置"
    # 不应改动其他指标
    second_metric = next(m for m in cfg["metrics"]
                         if m["key"] == widget._fitness_metric_keys[1])
    assert second_metric["limit_mpa"] == metrics[1]["limit_mpa"], \
        "不应改动未编辑的指标限值"
    print("[4/5] 参数收集覆盖配置 OK")

    # 5. 收集的配置真正影响适应度结果
    item = make_response(value=200.0)  # 六项均为 200 MPa，未超默认限值
    res_default = calculate_fitness(item, default_fitness_config())
    res_custom = calculate_fitness(item, cfg)
    assert res_default["score"] != res_custom["score"], \
        "自定义配置未影响适应度计算"

    # 验收第 1 条：只改一项限值，同一响应体的 base_score 应按 value/limit 变化。
    # 用未超限的样本隔离 base_score 与 exceed_penalty，确保断言的是比值项本身。
    cfg_limit_only = default_fitness_config()
    res_limit_default = calculate_fitness(item, cfg_limit_only)
    cfg_limit_only["metrics"][0]["limit_mpa"] = 400.0  # 第一项限值 275 -> 400
    res_limit_changed = calculate_fitness(item, cfg_limit_only)
    assert res_limit_changed["base_score"] < res_limit_default["base_score"], \
        "放宽限值后 base_score 应下降（value/limit 口径）"
    k0 = cfg_limit_only["metrics"][0]["key"]
    expected_first = 200.0 / 400.0
    assert abs(res_limit_changed["utilizations"][k0] - expected_first) < 1e-6, \
        "utilizations 未按新的 value/limit 计算"

    # penalty_big 从 10000 改为 20000，超限惩罚应随之放大（需超限样本）
    item_over = make_response(value=300.0)
    res_over_default = calculate_fitness(item_over, default_fitness_config())
    cfg_penalty = default_fitness_config()
    cfg_penalty["penalty_big"] = 20000.0
    res_penalty = calculate_fitness(item_over, cfg_penalty)
    assert res_penalty["exceed_penalty"] > res_over_default["exceed_penalty"], \
        "penalty_big 未接入超限惩罚计算"

    # 限值来源留痕：界面收集的配置应标记为 user_input
    assert all(m["limit_source"] == "user_input" for m in cfg["metrics"]), \
        "界面配置的 limit_source 应标记为 user_input"
    print("[5/5] 配置影响适应度计算 OK")

    widget.close()
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
