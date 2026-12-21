# -*- coding: utf-8 -*-
"""B 侧 JSON 数据交互薄适配层（复用 midas_opt.exchange 完整实现）。

设计原则
--------
1. **唯一实现**：报文构造 / 校验 / 解析全部委托给 ``midas_opt.exchange``，
   它严格对应 ``docs/MIDAS_JSON_API_Spec_v1.1.md``（schema、错误码、
   case_id 匹配、六指标嵌套转换都已实现并有测试）。
2. **薄适配**：本模块只做两件事——
   - 把简版 ``contracts.analysis_json`` 的函数名映射过来，让调用方零成本迁移；
   - 把完整版 ``results_by_case_id`` 返回的 ``CaseResult`` 对象转回
     ``fitness.calculate_fitness`` 能消费的原始 dict（含 mechanics 嵌套）。
3. **不碰业务**：不跑模型、不算适应度、不含经济指标；case_id 规则由 GA 决定，
   这里只保证它满足 Spec（非空、任务内唯一）。

失败 / 缺失 case：``results_by_case_id`` 统一转成带 ``status != success``
的 dict，fitness 会据此返回 INF、判定不可行。
"""
from __future__ import annotations

from typing import Any

# midas_opt 与 CoordinateGeneration 同属 src 包；兼容仓库版与单独脚本导入。
try:
    from ...midas_opt import exchange as _ex
except (ImportError, ValueError):  # pragma: no cover - 取决于导入方式
    from src.midas_opt import exchange as _ex

SCHEMA_VERSION = _ex.SCHEMA_VERSION
MESSAGE_REQUEST = _ex.MESSAGE_REQUEST
MESSAGE_RESPONSE = _ex.MESSAGE_RESPONSE

# 直接转发的纯函数：调用方无需关心底层来自哪个模块。
now_iso = _ex.now_iso
write_json = _ex.write_json
read_json = _ex.read_json
request_filename = _ex.request_filename
response_filename = _ex.response_filename
build_analysis_request = _ex.build_analysis_request
build_analysis_response = _ex.build_analysis_response
parse_analysis_request = _ex.parse_analysis_request
parse_analysis_response = _ex.parse_analysis_response
mechanics_from_metrics = _ex.mechanics_from_metrics
metrics_from_mechanics = _ex.metrics_from_mechanics


def build_analysis_case(case_id, piers, generation=None, individual_id=None):
    """构造单个 case（保留简版签名，交给完整版 build_analysis_request 校验）。

    完整版没有独立 case 构造函数，这里薄封装一层兼容旧调用方；返回值就是
    普通 dict，piers 可为 ``(x, y)`` 序列或含 x/y/网格行列的对象，交给下游
    ``_normalize_piers`` 统一规范化。
    """
    case = {"case_id": case_id, "piers": piers}
    if generation is not None:
        case["generation"] = int(generation)
    if individual_id is not None:
        case["individual_id"] = int(individual_id)
    return case


def export_analysis_request(path, request):
    """把 AnalysisRequest 原子写入 JSON 文件（原简版函数名的兼容别名）。"""
    return _ex.write_json(path, request)


def case_result_to_fitness_item(result) -> dict[str, Any]:
    """把完整版 ``CaseResult`` 还原成 fitness 可消费的原始 dict。

    ``CaseResult.metrics`` 是扁平的 ``{点分路径: MetricValue}``，
    这里用 ``mechanics_from_metrics`` 还原成 Spec 的嵌套 ``mechanics``，
    使得 ``calculate_fitness`` 的点分路径（如
    ``mechanics.guide_beam.combined_stress_max_abs_mpa.value``）可直接取值。

    非 success 的 case 不带 mechanics，fitness 读到 ``status != success``
    会返回 INF、判定不可行。
    """
    item: dict[str, Any] = {
        "case_id": result.case_id,
        "status": result.status,
        "error": dict(result.error) if result.error else None,
        "analysis_info": dict(result.analysis_info) if result.analysis_info else None,
    }
    if result.status == "success" and result.metrics:
        item["mechanics"] = _ex.mechanics_from_metrics(result.metrics)
    else:
        item["mechanics"] = None
    return item


def results_by_case_id(response) -> dict[str, dict[str, Any]]:
    """解析 AnalysisResponse，返回 ``{case_id: fitness_item_dict}``。

    与简版同签名、同返回类型（dict of dict），但内部走完整版解析，
    享受 schema / 错误码 / 六指标齐备校验；按 case_id 索引而非数组顺序。
    """
    parsed = _ex.parse_analysis_response(response)
    return {case.case_id: case_result_to_fitness_item(case) for case in parsed.results}


__all__ = [
    "SCHEMA_VERSION",
    "MESSAGE_REQUEST",
    "MESSAGE_RESPONSE",
    "now_iso",
    "write_json",
    "read_json",
    "request_filename",
    "response_filename",
    "build_analysis_case",
    "build_analysis_request",
    "build_analysis_response",
    "parse_analysis_request",
    "parse_analysis_response",
    "export_analysis_request",
    "results_by_case_id",
    "case_result_to_fitness_item",
    "mechanics_from_metrics",
    "metrics_from_mechanics",
]
