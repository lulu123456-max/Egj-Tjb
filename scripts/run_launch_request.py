# -*- coding: utf-8 -*-
"""Run a B-side AnalysisRequest through M4 (M3 rebuild + MAPI analysis).

Example:
    D:\\python\\python.exe scripts\\run_launch_request.py ^
        --model models\\tjb_simplify\\TJB_S35_beams.mcb ^
        --request runs\\exchange\\AnalysisRequest_TASK.json

结果写入交换目录下严格的 ``AnalysisResponse_<task_id>.json``、
``AnalysisResponse_<task_id>.progress.json`` 和
``MetricTrace_<task_id>.jsonl``（逐事件六项指标旁路契约）；每案重建
模型默认另存到 ``runs/launch_eval/<task_id>/<case_id>/model.mcb``，
可用 ``--no-save-models`` 关闭。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from midas_opt.exchange import (  # noqa: E402
    ExchangeError,
    metric_trace_filename,
    parse_analysis_request,
)
from midas_opt.launch_eval import (  # noqa: E402
    DEFAULT_ANALYSIS_STALL_TIMEOUT_S,
    DEFAULT_ANALYSIS_TIMEOUT_S,
    LaunchEvalError,
)
from midas_opt.launch_geometry import LaunchModelError, ModelLaunchProfile  # noqa: E402
from midas_opt.launch_parallel import (  # noqa: E402
    DEFAULT_CASE_ATTEMPTS,
    DEFAULT_START_ATTEMPTS,
    run_request_with_dedicated_workers,
)
from midas_opt.performance_probe import probe_workers_for_run  # noqa: E402


def _description() -> str:
    return """A 侧 M4 批处理：逐案重建模型、MIDAS 求解并回填六项应力。"""


def _worker_count(value: str) -> int | None:
    text = str(value).strip().lower()
    if text == "auto":
        return None
    try:
        count = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("workers 必须是正整数或 auto") from exc
    if count < 1:
        raise argparse.ArgumentTypeError("workers 必须大于 0")
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=_description())
    parser.add_argument("--model", required=True, help="基础 .mcb 模型")
    parser.add_argument("--request", required=True, help="AnalysisRequest JSON 文件")
    parser.add_argument("--profile", help="可选的 *.launch_profile.json")
    parser.add_argument(
        "--exchange-dir", default="runs/exchange",
        help="交换目录，默认 runs/exchange",
    )
    parser.add_argument(
        "--run-dir", default="runs/launch_eval",
        help="逐案模型与复查文件目录，默认 runs/launch_eval",
    )
    parser.add_argument(
        "--analysis-timeout", type=float, default=DEFAULT_ANALYSIS_TIMEOUT_S,
        help="每案 MIDAS /doc/Anal 最长等待上限（秒），默认 14400",
    )
    parser.add_argument(
        "--analysis-stall-timeout", type=float,
        default=DEFAULT_ANALYSIS_STALL_TIMEOUT_S,
        help="每案 MIDAS /doc/Anal 连续无输出进展的判定时间（秒），默认 1800",
    )
    parser.add_argument(
        "--table-timeout", type=float, default=600.0,
        help="每案 BeamStress 导表超时时间（秒）",
    )
    parser.add_argument(
        "--workers", type=_worker_count, default=None,
        metavar="N|auto",
        help="并行专用 MIDAS 实例数；不传或 auto 时自动做快速性能估算，"
             "显式传正整数则跳过探测",
    )
    parser.add_argument(
        "--start-attempts", type=int, default=DEFAULT_START_ATTEMPTS,
        help="单个专用实例启动/预检失败后的最多尝试次数",
    )
    parser.add_argument(
        "--case-attempts", type=int, default=DEFAULT_CASE_ATTEMPTS,
        help="单个 case 抛异常后的最多尝试次数",
    )
    parser.add_argument(
        "--no-save-models", dest="save_models", action="store_false",
        default=True, help="不保存逐案重建的 .mcb（默认保存）",
    )
    args = parser.parse_args(argv)

    try:
        request = parse_analysis_request(Path(args.request))
        base_model = Path(args.model)
        profile = ModelLaunchProfile.load(base_model, explicit=args.profile)
    except (ExchangeError, LaunchModelError, OSError, ValueError) as exc:
        print(f"请求/模型配置错误：{exc}", file=sys.stderr, flush=True)
        return 2

    workers = args.workers
    if workers is None:
        print("未显式指定并行实例数，开始自动快速性能估算...", flush=True)
        try:
            workers = probe_workers_for_run(
                base_model,
                progress=lambda message: print(message, flush=True),
            )
        except Exception as exc:  # noqa: BLE001 - 自动探测失败要阻止批处理继续
            print(
                f"自动性能估算失败：{type(exc).__name__}: {exc}",
                file=sys.stderr, flush=True,
            )
            return 2
        print(f"自动性能估算推荐 {workers} 个并行实例", flush=True)

    try:
        def on_progress(index: int, total: int, result) -> None:
            case = request.cases[index - 1]
            state = "ok" if result.ok else (result.error_code or result.status.value)
            print(
                f"[{index}/{total}] {case.case_id}: {state} "
                f"({result.elapsed_s:.1f}s)",
                flush=True,
            )

        def on_log(message: str) -> None:
            print(message, flush=True)

        outcome = run_request_with_dedicated_workers(
            request,
            base_model,
            profile=profile,
            workers=workers,
            exchange_dir=args.exchange_dir,
            run_dir=args.run_dir,
            save_models=args.save_models,
            analysis_timeout_s=args.analysis_timeout,
            analysis_stall_timeout_s=args.analysis_stall_timeout,
            table_timeout_s=args.table_timeout,
            start_attempts=args.start_attempts,
            case_attempts=args.case_attempts,
            on_progress=on_progress,
            log=on_log,
        )
    except LaunchEvalError as exc:
        print(f"运行错误：{exc}", file=sys.stderr, flush=True)
        return 2
    except Exception as exc:
        print(f"运行失败：{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1

    status = outcome.response["status"]
    print(f"status={status}", flush=True)
    print(f"response={outcome.response_path}", flush=True)
    print(f"progress={outcome.progress_path}", flush=True)
    print(f"trace={Path(args.exchange_dir) / metric_trace_filename(request.task_id)}", flush=True)
    return 0 if status in ("completed", "partial_completed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
