# -*- coding: utf-8 -*-
"""基于 MIDAS JSON 六项力学指标的适应度计算。

适应度定义（越小越优）：
    score = Σ(w_i * value_i / limit_i) + exceed_penalty + soft_penalty

其中：
- value_i 从 AnalysisResponse 的六个 `value` 字段读取；
- limit_i 来自 fitness_config，为占位值，后续按规范或设计条件确认；
- exceed_penalty 对超限指标按超限比例施加惩罚；
- soft_penalty 由 B 端根据支墩坐标计算，如最小间距、平行度等；
- 当前版本不包含造价、钢材用量等经济指标。
"""

import math

from .config import default_fitness_config


INF = float("inf")


def _get_by_path(data, dotted_path):
    node = data
    for key in dotted_path.split("."):
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _as_finite_float(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def metric_value_from_result(result_item, path):
    """从单个 case 的响应结果中读取一个指标值。"""
    if not isinstance(result_item, dict):
        return None

    # 标准 AnalysisResponse.results[i]：顶层已有 mechanics 字段，直接用完整路径读取。
    if "mechanics" in result_item:
        node = result_item
    # 兼容直接传入 mechanics 对象本体的情况：补一层 mechanics 根节点。
    elif "guide_beam" in result_item or "main_girder" in result_item:
        node = {"mechanics": result_item}
    else:
        node = result_item

    return _get_by_path(node, path)


def extract_six_metrics(result_item):
    """提取六个力学指标的扁平字典。"""
    config = default_fitness_config()
    out = {}
    for metric in config["metrics"]:
        out[metric["key"]] = metric_value_from_result(result_item, metric["path"])
    return out


def _failed_result(reason, soft_penalty=0.0):
    return {
        "score": INF,
        "feasible": False,
        "penalty": INF,
        "exceed_penalty": INF,
        "soft_penalty": soft_penalty if math.isfinite(soft_penalty) else INF,
        "base_score": INF,
        "utilizations": {},
        "values": {},
        "exceeded_metrics": [],
        "error": reason,
    }


def calculate_fitness(result_item, config=None, soft_penalty=0.0):
    """计算一套坐标方案的适应度。

    result_item 可以是：
    - AnalysisResponse.results 中的单个结果对象；
    - 仅包含 mechanics 字段的对象；
    - 直接包含六个指标路径的对象。

    soft_penalty 为 B 端基于坐标计算的软约束惩罚，不属于 MIDAS 返回数据。
    """
    cfg = config or default_fitness_config()
    metrics = cfg.get("metrics", [])
    penalty_big = float(cfg.get("penalty_big", 10000.0))

    try:
        soft_penalty = float(soft_penalty or 0.0)
    except (TypeError, ValueError):
        return _failed_result("soft_penalty 不是有效数值")

    if not math.isfinite(soft_penalty):
        return _failed_result("soft_penalty 必须是有限数值")

    if not isinstance(result_item, dict):
        return _failed_result("result_item 不是对象", soft_penalty)

    status = result_item.get("status")
    if status is not None and str(status).lower() != "success":
        return _failed_result("MIDAS 分析状态为 {}".format(status), soft_penalty)

    base_score = 0.0
    exceed_penalty = 0.0
    values = {}
    utilizations = {}
    exceeded = []

    for metric in metrics:
        key = metric["key"]
        path = metric["path"]
        limit = _as_finite_float(metric.get("limit_mpa"))
        weight = _as_finite_float(metric.get("weight"))

        if limit is None or limit <= 0:
            return _failed_result("指标 {} 的限值无效".format(key), soft_penalty)
        if weight is None or weight < 0:
            return _failed_result("指标 {} 的权重无效".format(key), soft_penalty)

        raw = metric_value_from_result(result_item, path)
        value = _as_finite_float(raw)
        if value is None:
            return _failed_result("指标 {} 缺失或非有限数值".format(key), soft_penalty)

        utilization = value / limit
        values[key] = value
        utilizations[key] = utilization
        base_score += weight * utilization

        if utilization > 1.0:
            exceeded.append(key)
            exceed_penalty += penalty_big * (utilization - 1.0)

    total_penalty = exceed_penalty + soft_penalty
    score = base_score + total_penalty

    return {
        "score": score,
        "feasible": len(exceeded) == 0,
        "penalty": total_penalty,
        "exceed_penalty": exceed_penalty,
        "soft_penalty": soft_penalty,
        "base_score": base_score,
        "utilizations": utilizations,
        "values": values,
        "exceeded_metrics": exceeded,
        "error": None,
    }
