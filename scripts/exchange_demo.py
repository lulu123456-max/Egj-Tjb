#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Spec v1.0 JSON 联调演示：B 发 AnalysisRequest → A 回 AnalysisResponse → B 读结果。

    python scripts/exchange_demo.py
产物在 runs/exchange/（已 gitignore），可直接打开看格式。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import (  # noqa: E402
    METRIC_SPEC,
    REQUIRED_METRICS,
    EvalResult,
    Layout,
    Status,
)
from src.midas_opt.exchange import (  # noqa: E402
    build_analysis_request,
    build_analysis_response,
    parse_analysis_request,
    parse_analysis_response,
    read_json,
    request_filename,
    response_filename,
    write_json,
)
from src.midas_opt.mock import MockEvaluator  # noqa: E402

TASK_ID = "TASK-20261215-0001"
PROJECT_ID = "TiedArchBridge_Push_01"


def main() -> int:
    out_dir = ROOT / "runs" / "exchange"
    evaluator = MockEvaluator()

    # ---------- 1. B 侧：构造并保存 AnalysisRequest ----------
    request = build_analysis_request(
        TASK_ID,
        PROJECT_ID,
        cases=[
            {
                "case_id": "G0012_I001", "generation": 12, "individual_id": 1,
                "piers": [{"x": 12.0, "y": 3.0, "section_id": "Q235"},
                          {"x": 36.0, "y": 3.0}],
            },
            {
                "case_id": "G0012_I002", "generation": 12, "individual_id": 2,
                "piers": [{"x": 12.0, "y": 3.0, "section_id": "Q345"},
                          {"x": 36.0, "y": 3.0},
                          {"x": 60.0, "y": 3.0}],
            },
            {
                "case_id": "G0012_I003", "generation": 12, "individual_id": 3,
                "piers": [{"x": 12.0, "y": 3.0}],
            },
        ],
    )
    request_path = write_json(out_dir / request_filename(TASK_ID), request)
    print(f"B 提交 AnalysisRequest  -> {request_path}")

    # ---------- 2. A 侧：解析请求 → 逐个方案评价 → 回填 AnalysisResponse ----------
    parsed_request = parse_analysis_request(read_json(request_path))
    results = {
        case.case_id: evaluator.evaluate(Layout(piers=case.piers))
        for case in parsed_request.cases[:2]
    }
    # 第三个方案演示失败回填：求解不收敛
    failed_case = parsed_request.cases[2]
    results[failed_case.case_id] = EvalResult.failed(
        parsed_request.layout_of(failed_case).layout_id(),
        Status.FEA_FAILED, error_code="SOLVER_FAILED", reason="演示：求解不收敛",
    )
    response = build_analysis_response(parsed_request, results)
    response_path = write_json(out_dir / response_filename(TASK_ID), response)
    print(f"A 回填 AnalysisResponse -> {response_path}")

    # ---------- 3. B 侧：按 case_id 取结果 ----------
    parsed_response = parse_analysis_response(read_json(response_path))
    index = parsed_response.by_case_id()
    print(f"\n任务状态：{parsed_response.status}   失败方案：{list(parsed_response.failed_case_ids)}")
    header = f"{'case_id':<12}{'状态':<8}" + "".join(
        f"{METRIC_SPEC[key]['name']:>12}" for key in REQUIRED_METRICS
    )
    print(header)
    for case in parsed_request.cases:
        item = index[case.case_id]
        if item.status == "success":
            values = "".join(f"{item.metrics[key].value:>12.1f}" for key in REQUIRED_METRICS)
            print(f"{case.case_id:<12}{item.status:<8}{values}")
        else:
            print(f"{case.case_id:<12}{item.status:<8}{item.error['code']}: {item.error['message']}")

    print("\n响应报文片段（runs/exchange/AnalysisResponse_TASK-20261215-0001.json）：")
    print(json.dumps(response, ensure_ascii=False, indent=2)[:900])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
