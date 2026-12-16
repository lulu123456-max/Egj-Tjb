# -*- coding: utf-8 -*-
"""适应度配置。

当前版本只使用 MIDAS 回传的六个力学指标，不包含任何经济指标。
限值和权重为占位值，正式计算前应由设计条件或规范限值确认后替换。
"""

import copy
import json


DEFAULT_FITNESS_CONFIG = {
    "type": "fitness_config",
    "schema_version": "1.0",
    "objective": "minimize_weighted_utilization",
    "penalty_big": 10000.0,
    "metrics": [
        {
            "key": "guide_combined",
            "name": "导梁组合应力",
            "path": "mechanics.guide_beam.combined_stress_max_abs_mpa.value",
            "limit_mpa": 275.0,
            "weight": 1.0 / 6.0,
            "limit_source": "placeholder",
        },
        {
            "key": "guide_shear",
            "name": "导梁剪应力",
            "path": "mechanics.guide_beam.shear_stress_max_abs_mpa.value",
            "limit_mpa": 160.0,
            "weight": 1.0 / 6.0,
            "limit_source": "placeholder",
        },
        {
            "key": "arch_combined",
            "name": "主拱组合应力",
            "path": "mechanics.main_girder.main_arch.combined_stress_max_abs_mpa.value",
            "limit_mpa": 275.0,
            "weight": 1.0 / 6.0,
            "limit_source": "placeholder",
        },
        {
            "key": "arch_shear",
            "name": "主拱剪应力",
            "path": "mechanics.main_girder.main_arch.shear_stress_max_abs_mpa.value",
            "limit_mpa": 160.0,
            "weight": 1.0 / 6.0,
            "limit_source": "placeholder",
        },
        {
            "key": "tie_combined",
            "name": "系梁组合应力",
            "path": "mechanics.main_girder.tie_beam.combined_stress_max_abs_mpa.value",
            "limit_mpa": 275.0,
            "weight": 1.0 / 6.0,
            "limit_source": "placeholder",
        },
        {
            "key": "tie_shear",
            "name": "系梁剪应力",
            "path": "mechanics.main_girder.tie_beam.shear_stress_max_abs_mpa.value",
            "limit_mpa": 160.0,
            "weight": 1.0 / 6.0,
            "limit_source": "placeholder",
        },
    ],
    "soft": {
        "min_spacing": 10.0,
        "max_angle_dev": 5.0,
        "lambda1": 5.0,
        "lambda2": 3.0,
        "note": "软约束由 B 端基于坐标计算，不来自 MIDAS JSON",
    },
}


def default_fitness_config():
    return copy.deepcopy(DEFAULT_FITNESS_CONFIG)


def save_fitness_config(config, path):
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(config, fp, ensure_ascii=False, indent=2)
    return path


def load_fitness_config(path):
    with open(path, "r", encoding="utf-8") as fp:
        return json.load(fp)
