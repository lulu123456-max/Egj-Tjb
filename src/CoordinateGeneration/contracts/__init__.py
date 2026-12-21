# -*- coding: utf-8 -*-
"""MIDAS JSON 接口契约模块（兼容层）。

规范实现位于 ``midas_opt.exchange``（对应 docs/MIDAS_JSON_API_Spec_v1.1.md），
B 侧统一经 ``optimization.exchange_bridge`` 访问。本模块仅保留旧导入路径的
向后兼容，不再持有独立的 JSON 实现。
"""

from ..optimization.exchange_bridge import (
    SCHEMA_VERSION,
    build_analysis_case,
    build_analysis_request,
    export_analysis_request,
    now_iso,
    parse_analysis_response,
)

__all__ = [
    "SCHEMA_VERSION",
    "build_analysis_request",
    "build_analysis_case",
    "export_analysis_request",
    "now_iso",
    "parse_analysis_response",
]
