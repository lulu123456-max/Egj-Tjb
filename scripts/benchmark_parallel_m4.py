#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对比 M4 串行与多实例并行的真实耗时。

并行路径使用生产用的 ``run_parallel_analysis_request``；串行路径用同一个
专用实例逐个调用 ``evaluate_case``。两者都不复用用户已有 MIDAS 实例，
批处理结束只关闭本脚本启动的专用实例。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from midas_opt.exchange import parse_analysis_request  # noqa: E402
from midas_opt.launch_parallel import (  # noqa: E402
    launch_dedicated_evaluators,
    run_parallel_analysis_request,
)

DEFAULT_REQUEST = ROOT / "runs" / "exchange" / "AnalysisRequest_TASK-GA-INIT-20261218-102002.json"
DEFAULT_MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mcb"
DEFAULT_OUT = ROOT / "runs" / "parallel_bench" / "result.json"


def _metric_snapshot(result) -> dict:
    return {
        key: {
            "value": metric.value,
            "critical_stage": metric.critical_stage,
            "critical_section": metric.critical_section,
        }
        for key, metric in result.metrics.items()
    }


def _compare_results(parallel: dict, serial: dict, cases) -> dict:
    """逐案比较状态、错误码和六项指标，返回容差内是否一致。"""
    mismatches: list[str] = []
    max_abs_diff = 0.0
    for case in cases:
        left = parallel[case.case_id]
        right = serial[case.case_id]
        if left.status is not right.status:
            mismatches.append(
                f"{case.case_id}: status {left.status.value} != {right.status.value}"
            )
        if left.error_code != right.error_code:
            mismatches.append(
                f"{case.case_id}: error {left.error_code} != {right.error_code}"
            )
        if set(left.metrics) != set(right.metrics):
            mismatches.append(f"{case.case_id}: metrics keys differ")
            continue
        for key, left_metric in left.metrics.items():
            right_metric = right.metrics[key]
            diff = abs(float(left_metric.value) - float(right_metric.value))
            max_abs_diff = max(max_abs_diff, diff)
            if not math.isfinite(diff) or diff > 1e-9:
                mismatches.append(
                    f"{case.case_id}.{key}: value diff {diff:.3e}"
                )
            if left_metric.critical_stage != right_metric.critical_stage:
                mismatches.append(
                    f"{case.case_id}.{key}: critical_stage differs"
                )
            if left_metric.critical_section != right_metric.critical_section:
                mismatches.append(
                    f"{case.case_id}.{key}: critical_section differs"
                )
    return {
        "tolerance_abs_mpa": 1e-9,
        "max_abs_difference_mpa": max_abs_diff,
        "mismatches": mismatches,
        "consistent": not mismatches,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=str(DEFAULT_MODEL))
    parser.add_argument("--request", default=str(DEFAULT_REQUEST))
    parser.add_argument(
        "--case-id", action="append", dest="case_ids",
        help="只测指定 case，可重复；缺省使用请求中的全部 case",
    )
    parser.add_argument(
        "--workers", type=int, default=2,
        help="并行专用 MIDAS 实例数（默认 2）",
    )
    parser.add_argument("--run-dir", default=str(ROOT / "runs" / "parallel_bench"))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument(
        "--start-attempts", type=int, default=2,
        help="单个专用实例启动/预检失败后的最多尝试次数",
    )
    parser.add_argument(
        "--case-attempts", type=int, default=2,
        help="单个 case 抛异常后的最多尝试次数",
    )
    parser.add_argument(
        "--no-save-models", action="store_true",
        help="不保存逐案 .mcb（默认保存；关闭时部分结果可能无法取数）",
    )
    args = parser.parse_args(argv)

    model = Path(args.model).expanduser().resolve()
    request_path = Path(args.request).expanduser().resolve()
    request = parse_analysis_request(request_path)
    if args.case_ids:
        wanted = set(args.case_ids)
        missing = [cid for cid in wanted if cid not in {
            case.case_id for case in request.cases
        }]
        if missing:
            parser.error(f"请求中找不到 case：{missing}")
        cases = tuple(case for case in request.cases if case.case_id in wanted)
    else:
        cases = request.cases
    if not cases:
        parser.error("没有可测试的 case")
    if args.workers < 1:
        parser.error("--workers 必须至少为 1")
    bench_request = replace(request, cases=cases)

    base_dir = Path(args.run_dir).expanduser().resolve()
    out_path = Path(args.out).expanduser().resolve()
    report: dict = {
        "model": str(model),
        "request": str(request_path),
        "task_id": request.task_id,
        "case_ids": [case.case_id for case in cases],
        "workers_requested": args.workers,
        "start_attempts": args.start_attempts,
        "case_attempts": args.case_attempts,
        "save_models": not args.no_save_models,
    }
    workers_set = None
    try:
        # 专用实例启动和预检；整个批次结束会只关闭这些实例。
        workers_set = launch_dedicated_evaluators(
            min(args.workers, len(cases)),
            model,
            start_attempts=args.start_attempts,
            run_dir=base_dir,
            save_models=not args.no_save_models,
            log=lambda message: print(message, flush=True),
        )
        report["launch_wall_s"] = workers_set.launch_wall_s
        report["preflight_wall_s"] = workers_set.preflight_wall_s
        report["workers_started"] = len(workers_set.evaluators)
        report["worker_launch_failures"] = list(workers_set.failures)
        if not workers_set.evaluators:
            raise RuntimeError("没有可用的专用 MIDAS 实例")

        with tempfile.TemporaryDirectory(prefix="m4-parallel-bench-") as tmp:
            parallel_started = time.perf_counter()
            parallel_outcome = run_parallel_analysis_request(
                bench_request,
                workers_set.evaluators,
                exchange_dir=tmp,
                case_attempts=args.case_attempts,
            )
            parallel_wall_s = time.perf_counter() - parallel_started
            # 只保留本次样本的结果；请求可能比样本大。
            parallel_results = {
                case.case_id: parallel_outcome.results[case.case_id]
                for case in cases
            }

        # 串行使用第一个已预检实例；不计预检，结果用于逐案对照。
        serial_started = time.perf_counter()
        serial_results = {
            case.case_id: workers_set.evaluators[0].evaluate_case(bench_request, case)
            for case in cases
        }
        serial_wall_s = time.perf_counter() - serial_started

        report["parallel_wall_s"] = parallel_wall_s
        report["sequential_wall_s"] = serial_wall_s
        report["speedup_wall"] = (
            serial_wall_s / parallel_wall_s if parallel_wall_s else None
        )
        report["all_parallel_ok"] = all(
            result.ok for result in parallel_results.values()
        )
        report["all_serial_ok"] = all(result.ok for result in serial_results.values())
        report["parallel_results"] = [
            {
                "case_id": case.case_id,
                "ok": parallel_results[case.case_id].ok,
                "status": parallel_results[case.case_id].status.value,
                "error_code": parallel_results[case.case_id].error_code,
                "error_reason": parallel_results[case.case_id].diagnostics.get("reason"),
                "elapsed_s": parallel_results[case.case_id].elapsed_s,
                "metrics": _metric_snapshot(parallel_results[case.case_id]),
            }
            for case in cases
        ]
        report["serial_results"] = [
            {
                "case_id": case.case_id,
                "ok": serial_results[case.case_id].ok,
                "status": serial_results[case.case_id].status.value,
                "error_code": serial_results[case.case_id].error_code,
                "error_reason": serial_results[case.case_id].diagnostics.get("reason"),
                "elapsed_s": serial_results[case.case_id].elapsed_s,
                "metrics": _metric_snapshot(serial_results[case.case_id]),
            }
            for case in cases
        ]
        report["comparison"] = _compare_results(
            parallel_results, serial_results, cases
        )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        print(
            f"并行基准完成：parallel={parallel_wall_s:.1f}s "
            f"serial={serial_wall_s:.1f}s "
            f"speedup={report['speedup_wall'] or 0.0:.2f}x "
            f"consistent={report['comparison']['consistent']}",
            flush=True,
        )
        return 0 if report["all_parallel_ok"] and report["all_serial_ok"] else 1
    except Exception as exc:  # noqa: BLE001 - 基准失败保留完整原因
        print(f"基准失败：{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 2
    finally:
        if workers_set is not None:
            workers_set.close()


if __name__ == "__main__":
    raise SystemExit(main())
