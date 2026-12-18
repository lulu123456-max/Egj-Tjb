#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用两个独立 MIDAS API 实例对比 M4 串行与并行的实际耗时。

不是生产入口，只用于验证多实例许可与批处理收益。会启动两个临时
MIDAS API 实例（各自使用临时 MAPI Key），运行结束后主动关闭。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from midas_opt.exchange import parse_analysis_request  # noqa: E402
from midas_opt.launch_eval import LaunchEvaluator  # noqa: E402
from midas_opt.launch_geometry import ModelLaunchProfile  # noqa: E402
from midas_opt.mapi_client import MapiClient  # noqa: E402
from midas_opt.mapi_model import HttpMapiGateway  # noqa: E402
from midas_opt.midas_session import MidasSession, log_event  # noqa: E402

DEFAULT_REQUEST = ROOT / "runs" / "exchange" / "AnalysisRequest_TASK-GA-INIT-20261218-102002.json"
DEFAULT_MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mcb"
DEFAULT_CASES = ("G0000_I003", "G0000_I004")
DEFAULT_OUT = ROOT / "runs" / "parallel_bench" / "result.json"


def _evaluator(config, model: Path, *, run_dir: Path, save_models: bool) -> LaunchEvaluator:
    profile = ModelLaunchProfile.load(model)
    return LaunchEvaluator(
        HttpMapiGateway(MapiClient(config)),
        model,
        profile=profile,
        run_dir=run_dir,
        save_models=save_models,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=str(DEFAULT_MODEL))
    parser.add_argument("--request", default=str(DEFAULT_REQUEST))
    parser.add_argument(
        "--case-id", action="append", dest="case_ids",
        help="要测的 case，可重复；默认 I003/I004",
    )
    parser.add_argument(
        "--workers", type=int, default=2,
        help="并行 MIDAS 实例数；必须与 case 数相同（默认 2）",
    )
    parser.add_argument("--run-dir", default=str(ROOT / "runs" / "parallel_bench"))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument(
        "--no-save-models", action="store_true",
        help="不保存逐案 mcb，仅测求解/取数",
    )
    args = parser.parse_args(argv)

    case_ids = list(args.case_ids or DEFAULT_CASES)
    if len(case_ids) != args.workers:
        parser.error("当前基准要求 --workers 等于 --case-id 数量")
    if args.workers < 2:
        parser.error("并行基准至少需要 2 个实例")

    model = Path(args.model).expanduser().resolve()
    request = parse_analysis_request(Path(args.request).expanduser().resolve())
    by_id = {case.case_id: case for case in request.cases}
    missing = [case_id for case_id in case_ids if case_id not in by_id]
    if missing:
        parser.error(f"请求中找不到 case：{missing}")
    cases = [by_id[case_id] for case_id in case_ids]

    base_dir = Path(args.run_dir).expanduser().resolve()
    out_path = Path(args.out).expanduser().resolve()
    sessions: list[MidasSession] = []
    report: dict = {
        "model": str(model),
        "request": str(args.request),
        "case_ids": case_ids,
        "workers": args.workers,
        "save_models": not args.no_save_models,
    }
    try:
        # 先把专用实例和基础模型都准备好，计时不包含 MIDAS 启动时间。
        launch_started = time.perf_counter()
        configs = []
        for index in range(args.workers):
            session = MidasSession()
            sessions.append(session)
            config = session.launch_dedicated()
            configs.append(config)
            log_event(f"基准实例 {index + 1} 已连接")
        report["launch_wall_s"] = time.perf_counter() - launch_started

        evaluators = []
        preflight_started = time.perf_counter()
        for index, config in enumerate(configs):
            evaluator = _evaluator(
                config,
                model,
                run_dir=base_dir / f"instance_{index + 1}",
                save_models=not args.no_save_models,
            )
            evaluator.preflight()
            evaluators.append(evaluator)
        report["preflight_wall_s"] = time.perf_counter() - preflight_started

        # 先跑并行，再跑串行；串行受益于已预热的系统缓存，结果更保守。
        parallel_started = time.perf_counter()
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            parallel_results = list(
                pool.map(
                    lambda pair: pair[0].evaluate_case(request, pair[1]),
                    zip(evaluators, cases),
                )
            )
        report["parallel_wall_s"] = time.perf_counter() - parallel_started
        report["parallel_results"] = [
            {
                "case_id": case.case_id,
                "ok": result.ok,
                "status": result.status.value,
                "error_code": result.error_code,
                "elapsed_s": result.elapsed_s,
                "stage_count": result.stage_count,
            }
            for case, result in zip(cases, parallel_results)
        ]

        sequential_started = time.perf_counter()
        sequential_results = [evaluators[0].evaluate_case(request, case) for case in cases]
        report["sequential_wall_s"] = time.perf_counter() - sequential_started
        report["sequential_results"] = [
            {
                "case_id": case.case_id,
                "ok": result.ok,
                "status": result.status.value,
                "error_code": result.error_code,
                "elapsed_s": result.elapsed_s,
                "stage_count": result.stage_count,
            }
            for case, result in zip(cases, sequential_results)
        ]
        report["speedup_wall"] = (
            report["sequential_wall_s"] / report["parallel_wall_s"]
            if report["parallel_wall_s"]
            else None
        )
        report["all_ok"] = all(
            result.ok for result in parallel_results + sequential_results
        )

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        log_event(
            "并行基准完成：parallel={:.1f}s sequential={:.1f}s speedup={:.2f}x".format(
                report["parallel_wall_s"],
                report["sequential_wall_s"],
                report["speedup_wall"] or 0.0,
            )
        )
        return 0 if report["all_ok"] else 1
    except Exception as exc:  # noqa: BLE001 - 基准失败要保留完整原因
        print(f"基准失败：{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        log_event(f"并行基准失败：{type(exc).__name__}: {exc}")
        return 2
    finally:
        for session in sessions:
            try:
                session.shutdown()
            except Exception as exc:  # noqa: BLE001
                print(f"关闭基准实例失败：{exc}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
