#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI: 增量探测本机可稳定并行的 MIDAS 实例数。

示例：
    D:\\python\\python.exe scripts\\run_performance_probe.py ^
        --model models\\tjb_simplify\\TJB_S35_beams.mcb ^
        --max-workers 4 --rounds 1

探测会用当前已连接的 MAPI Key 自动申请临时 Key，只关闭本次启动的
专用 MIDAS 实例；不会关闭或复用已有 MIDAS 窗口。结果写入
``runs/probe/performance_probe_latest.json``，可被：
    scripts/run_launch_request.py --workers auto
直接使用。
"""
from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from midas_opt.performance_probe import (  # noqa: E402
    DEFAULT_LAUNCH_TIMEOUT_S,
    DEFAULT_MAX_WORKERS,
    DEFAULT_MODEL_PATH,
    DEFAULT_PROBE_DIR,
    DEFAULT_ROUNDS,
    DEFAULT_SOLVE_TIMEOUT_S,
    MAX_ROUNDS,
    MAX_WORKERS_LIMIT,
    run_performance_probe,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="探测本机可稳定并行的 MIDAS 实例数"
    )
    parser.add_argument(
        "--model", default=str(DEFAULT_MODEL_PATH),
        help="单次轻量求解用的 .mcb 探测模型（默认项目简化基础模型）",
    )
    parser.add_argument(
        "--max-workers", type=int, default=DEFAULT_MAX_WORKERS,
        help=f"最大测试并发数（默认 {DEFAULT_MAX_WORKERS}，上限 {MAX_WORKERS_LIMIT}）",
    )
    parser.add_argument(
        "--rounds", type=int, default=DEFAULT_ROUNDS,
        help=f"每个并发层级的求解轮数（默认 {DEFAULT_ROUNDS}，上限 {MAX_ROUNDS}）",
    )
    parser.add_argument(
        "--reserve-workers", type=int, default=0,
        help="推荐值预留的余量 worker 数（默认 0）",
    )
    parser.add_argument(
        "--launch-timeout", type=float, default=DEFAULT_LAUNCH_TIMEOUT_S,
        help="单个专用 MIDAS 启动/连接超时（秒）",
    )
    parser.add_argument(
        "--solve-timeout", type=float, default=DEFAULT_SOLVE_TIMEOUT_S,
        help="单个实例轻量求解超时（秒）",
    )
    parser.add_argument(
        "--output-dir", default=str(DEFAULT_PROBE_DIR),
        help="结果目录，默认 runs/probe",
    )
    parser.add_argument(
        "--run-dir", default=None,
        help="临时探测模型目录；默认 <output-dir>/run_<时间戳>",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    cancel_event = threading.Event()

    def cancel_handler(_signum, _frame) -> None:
        cancel_event.set()
        print("收到取消信号，正在关闭本批专用实例...", flush=True)

    try:
        signal.signal(signal.SIGINT, cancel_handler)
    except (ValueError, OSError):
        pass

    print(
        f"开始性能探测：模型 {args.model}，最大并发 {args.max_workers}，"
        f"每层 {args.rounds} 轮",
        flush=True,
    )
    try:
        result = run_performance_probe(
            args.model,
            max_workers=args.max_workers,
            rounds=args.rounds,
            reserve_workers=args.reserve_workers,
            launch_timeout_s=args.launch_timeout,
            solve_timeout_s=args.solve_timeout,
            output_dir=args.output_dir,
            run_dir=args.run_dir,
            cancel_event=cancel_event,
            progress=lambda message: print(message, flush=True),
        )
    except KeyboardInterrupt:
        cancel_event.set()
        print("已中断性能探测", file=sys.stderr, flush=True)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI 输出实际错误
        print(f"性能探测失败：{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1

    print(
        f"status={result['status']} max_stable_n={result['max_stable_n']} "
        f"recommended_workers={result['recommended_workers']}",
        flush=True,
    )
    if result.get("result_path"):
        print(f"result={result['result_path']}", flush=True)
        print(f"latest={result['latest_path']}", flush=True)
        print("M4 可直接使用：--workers auto", flush=True)
    if result["status"] == "failed":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
