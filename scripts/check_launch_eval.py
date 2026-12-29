# -*- coding: utf-8 -*-
"""Offline M4 self-check: metric extraction and B-side response/progress files."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from midas_opt.contracts import (  # noqa: E402
    REQUIRED_METRICS,
    EvalResult,
    MetricValue,
    Status,
)
from midas_opt.exchange import (  # noqa: E402
    build_analysis_request,
    metric_trace_filename,
    metrics_from_mechanics,
    parse_analysis_request,
    parse_analysis_response,
    progress_filename,
    response_filename,
)
from midas_opt.launch_eval import run_analysis_request  # noqa: E402
from midas_opt.stress_metrics import (  # noqa: E402
    COMBINED_STRESS_COMPONENTS,
    STRESS_TO_MPA,
    aggregate_max_abs,
    beam_stress_rows,
)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def check_metric_extraction() -> None:
    head = [
        "Elem", "Stage", "Axial", "Shear-y", "Shear-z",
        "Cb(min/max)", "Cb1(-y+z)", "Cb2(+y+z)", "Cb3(+y-z)", "Cb4(-y-z)",
    ]
    payload = {"BeamStress": {"HEAD": head, "DATA": [
        ["11", "拼主拱", "900000", "50", "0", "1000", "0", "0", "0", "0"],
        ["11", "顶推1", "900000", "0", "-60", "-2000", "0", "0", "0", "0"],
        ["11", "最小/最大", "999999", "999999", "999999", "999999", "0", "0", "0", "0"],
    ]}}
    stage_index = {"拼主拱": 1, "顶推1": 5}
    rows = [
        row for row in beam_stress_rows(payload)
        if str(row.get("Stage", "")).strip() in stage_index
    ]
    value = aggregate_max_abs(
        rows,
        COMBINED_STRESS_COMPONENTS,
        stage_index=stage_index,
        scale=STRESS_TO_MPA,
    )
    _check(value is not None, "没有聚合出组合应力")
    assert value is not None
    _check(value.value == 2.0, f"组合应力应为 2.0 MPa，实际 {value.value}")
    _check(value.critical_stage == 5, f"critical_stage 应为 5，实际 {value.critical_stage}")
    _check(value.critical_section == "11", f"critical_section 应为 11，实际 {value.critical_section}")


class StubEvaluator:
    def preflight(self) -> None:
        return None

    def evaluate_case(self, request, case):
        layout_id = request.layout_of(case).layout_id()
        if case.case_id == "C2":
            return EvalResult.failed(
                layout_id, Status.INVALID_GEOMETRY,
                elapsed_s=0.5, error_code="INVALID_COORDINATE",
                reason="offline self-check",
            )
        return EvalResult(
            layout_id=layout_id,
            status=Status.OK,
            metrics={
                key: MetricValue(
                    value=10.0, critical_stage=1, critical_section="E1"
                )
                for key in REQUIRED_METRICS
            },
            elapsed_s=1.25,
            stage_count=3,
            model_rebuild_success=True,
            solver="MIDAS Civil NX",
        )


def check_batch_files() -> None:
    request = parse_analysis_request(build_analysis_request(
        "TASK-M4-SELFCHECK",
        "PROJECT-M4",
        [
            {"case_id": case_id, "piers": [
                {"x": 0.0, "y": -15.8}, {"x": 20.0, "y": 15.8},
            ]}
            for case_id in ("C1", "C2")
        ],
    ))
    with tempfile.TemporaryDirectory() as tmp:
        outcome = run_analysis_request(
            request, StubEvaluator(), exchange_dir=tmp
        )
        response_path = Path(tmp) / response_filename(request.task_id)
        progress_path = Path(tmp) / progress_filename(request.task_id)
        trace_path = Path(tmp) / metric_trace_filename(request.task_id)
        _check(response_path == outcome.response_path, "response 文件名不符合约定")
        _check(progress_path == outcome.progress_path, "progress 文件名不符合约定")
        _check(trace_path.is_file(), "MetricTrace 文件未创建")
        _check(
            sorted(path.name for path in Path(tmp).iterdir())
            == sorted([response_path.name, progress_path.name, trace_path.name]),
            "交换目录出现额外文件",
        )
        raw = json.loads(response_path.read_text(encoding="utf-8"))
        progress = json.loads(progress_path.read_text(encoding="utf-8"))

    _check(raw["schema_version"] == "1.1", "schema_version 不对")
    _check(raw["message_type"] == "AnalysisResponse", "message_type 不对")
    _check(raw["task_id"] == request.task_id, "response.task_id 与文件名不一致")
    _check(raw["project_id"] == request.project_id, "project_id 不对")
    _check(raw["sender"] == "A" and raw["receiver"] == "B", "sender/receiver 不对")
    _check(raw["status"] == "partial_completed", "partial 状态不对")
    _check(raw["units"] == {"stress": "MPa"}, "units 不对")
    _check(raw["failed_case_ids"] == ["C2"], "failed_case_ids 不对")
    _check([item["case_id"] for item in raw["results"]] == ["C1", "C2"],
           "没有逐个回填 case")
    parsed = parse_analysis_response(raw)
    _check(set(parsed.by_case_id()) == {"C1", "C2"}, "case_id 不唯一")
    raw_by_id = {item["case_id"]: item for item in raw["results"]}
    _check(raw_by_id["C1"]["mechanics"] is not None, "成功 case 缺 mechanics")
    _check(raw_by_id["C2"]["mechanics"] is None, "失败 case 的 mechanics 应为 null")
    _check(
        len(metrics_from_mechanics(raw_by_id["C1"]["mechanics"])) == 6,
        "成功 case 不是六项指标",
    )
    success = parsed.by_case_id()["C1"]
    _check(len(success.metrics) == 6, "成功 case 不是六项指标")
    _check(success.analysis_info is not None, "成功 case 缺 analysis_info")
    assert success.analysis_info is not None
    _check("runtime_seconds" in success.analysis_info, "analysis_info 缺 runtime_seconds")
    failure = parsed.by_case_id()["C2"]
    _check(failure.metrics == {}, "失败 case 不应有力学指标")
    _check(failure.error is not None, "失败 case 缺 error")
    _check(failure.error["code"] == "INVALID_COORDINATE", "失败错误码不对")
    _check(progress["task_id"] == request.task_id, "progress.task_id 不对")
    _check("updated_at" in progress, "progress 缺 updated_at")
    _check([item["status"] for item in progress["cases"]]
           == ["success", "failed"], "progress 状态不对")


def main() -> int:
    check_metric_extraction()
    check_batch_files()
    print("M4 offline self-check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
