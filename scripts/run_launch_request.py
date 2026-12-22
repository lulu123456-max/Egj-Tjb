# -*- coding: utf-8 -*-
"""Run a B-side AnalysisRequest through M4 (M3 rebuild + MAPI analysis).

Example:
    D:\\python\\python.exe scripts\\run_launch_request.py ^
        --model models\\tjb_simplify\\TJB_S35_beams.mcb ^
        --request runs\\exchange\\AnalysisRequest_TASK.json

结果写入交换目录下严格的 ``AnalysisResponse_<task_id>.json`` 和
``AnalysisResponse_<task_id>.progress.json``；每案重建模型默认另存到
``runs/launch_eval/<task_id>/<case_id>/model.mcb``，可用
``--no-save-models`` 关闭。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from midas_opt.config import load_config  # noqa: E402
from midas_opt.exchange import (  # noqa: E402
    ExchangeError,
    parse_analysis_request,
)
from midas_opt.launch_eval import (  # noqa: E402
    LaunchEvalError,
    LaunchEvaluator,
    run_analysis_request,
)
from midas_opt.launch_geometry import LaunchModelError, ModelLaunchProfile  # noqa: E402
from midas_opt.mapi_client import MapiClient  # noqa: E402
from midas_opt.mapi_model import HttpMapiGateway  # noqa: E402


def _description() -> str:
    return """A 侧 M4 批处理：逐案重建模型、MIDAS 求解并回填六项应力。"""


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
        "--analysis-timeout", type=float, default=3600.0,
        help="每案 MIDAS /doc/Anal 超时时间（秒）",
    )
    parser.add_argument(
        "--table-timeout", type=float, default=600.0,
        help="每案 BeamStress 导表超时时间（秒）",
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

    try:
        client = MapiClient(load_config())
        gateway = HttpMapiGateway(client)
        evaluator = LaunchEvaluator(
            gateway,
            base_model,
            profile=profile,
            run_dir=args.run_dir,
            save_models=args.save_models,
            analysis_timeout_s=args.analysis_timeout,
            table_timeout_s=args.table_timeout,
        )

        def on_progress(index: int, total: int, result) -> None:
            case = request.cases[index - 1]
            state = "ok" if result.ok else (result.error_code or result.status.value)
            print(
                f"[{index}/{total}] {case.case_id}: {state} "
                f"({result.elapsed_s:.1f}s)",
                flush=True,
            )

        outcome = run_analysis_request(
            request,
            evaluator,
            exchange_dir=args.exchange_dir,
            on_progress=on_progress,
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
    return 0 if status in ("completed", "partial_completed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
