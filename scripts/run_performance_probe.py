#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI: 快速估算或深度探测本机可并行的 MIDAS 实例数。

示例：
    D:\\python\\python.exe scripts\\run_performance_probe.py ^
        --mode quick
    D:\\python\\python.exe scripts\\run_performance_probe.py ^
        --mode deep --model models\\tjb_simplify\\TJB_S35_beams.mcb ^
        --max-workers 4 --rounds 1

默认 ``quick`` 只读 CPU/内存指标，秒级完成，不启动 MIDAS；``deep``
才真实启动实例逐级求解。M4 计算默认会自动做快速估算；本 CLI 用于
手动查看/刷新。结果写入 ``runs/probe/performance_probe_latest.json``。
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
    run_quick_probe,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="探测本机可稳定并行的 MIDAS 实例数"
    )
    parser.add_argument(
        "--mode", choices=("quick", "deep"), default="quick",
        help="quick=CPU/内存快速估算（默认，约1秒）；deep=真实启动实例逐级求解",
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

    if args.mode == "quick":
        print(
            f"开始快速性能估算：最大并发 {args.max_workers}，"
            "只读取 CPU/内存指标",
            flush=True,
        )
    else:
        print(
            f"开始深度性能探测：模型 {args.model}，最大并发 {args.max_workers}，"
            f"每层 {args.rounds} 轮",
            flush=True,
        )
    try:
        if args.mode == "quick":
            result = run_quick_probe(
                args.model,
                max_workers=args.max_workers,
                reserve_workers=args.reserve_workers,
                output_dir=args.output_dir,
                progress=lambda message: print(message, flush=True),
            )
        else:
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

    if result.get("mode") == "quick":
        print(
            f"status={result['status']} mode=quick "
            f"recommended_workers={result['recommended_workers']}",
            flush=True,
        )
    else:
        print(
            f"status={result['status']} mode=deep "
            f"max_stable_n={result['max_stable_n']} "
            f"recommended_workers={result['recommended_workers']}",
            flush=True,
        )
    if result.get("result_path"):
        print(f"result={result['result_path']}", flush=True)
        print(f"latest={result['latest_path']}", flush=True)
        print(
            "M4 默认会自动做快速估算；显式传 --workers N 可跳过",
            flush=True,
        )
    if result["status"] == "failed":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
