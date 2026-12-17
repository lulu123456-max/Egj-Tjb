# -*- coding: utf-8 -*-
"""模拟 A 侧（MIDAS）写回结果，用于本地测试监控页。

行为：
1. 读取交换目录里最新的 AnalysisRequest_<task>.json（也可用 --task-id 指定）；
2. 每 --interval 秒随机推进若干 case 的状态（queued -> running -> success/failed），
   写入 AnalysisResponse_<task>.progress.json 边车文件；
3. 全部完成后，按 Spec v1.0 写最终 AnalysisResponse_<task>.json；
4. 所有 JSON 均为原子写，监控页不会读到半截文件。

用法示例：
    python scripts/mock_a_side.py
    python scripts/mock_a_side.py --task-id TASK-GA-INIT-20261217-143000 --interval 5
    python scripts/mock_a_side.py --interval 1 --per-tick 3 --fail-rate 0.2 --seed 7
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import (  # noqa: E402
    EvalResult, MetricValue, REQUIRED_METRICS, Status,
)
from src.midas_opt.exchange import (  # noqa: E402
    build_analysis_response, parse_analysis_request, request_filename,
    response_filename,
)
from src.CoordinateGeneration.monitoring.progress_model import (  # noqa: E402
    default_exchange_dir,
)

SIDECAR_SUFFIX = ".progress.json"


def _atomic_write_json(path: Path, payload) -> None:
    """先写同目录临时文件，再 os.replace，保证读取方看不到半截 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _select_request(exchange_dir: Path, task_id: str | None) -> Path:
    if task_id:
        path = exchange_dir / request_filename(task_id)
        if not path.is_file():
            raise SystemExit("找不到请求文件：{}".format(path))
        return path
    candidates = sorted(
        exchange_dir.glob("AnalysisRequest_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise SystemExit(
            "交换目录 {} 里没有请求文件；请先用 B 侧导出一次初始种群。".format(exchange_dir)
        )
    return candidates[0]


def _metric_value(key: str, rng: random.Random) -> MetricValue:
    # 组合应力限值 275 MPa、剪应力限值 160 MPa（见 optimization/config.py）
    if "shear" in key:
        value = rng.uniform(70.0, 180.0)
    else:
        value = rng.uniform(110.0, 290.0)
    return MetricValue(
        value=round(value, 2),
        critical_stage=rng.randint(1, 36),
        critical_section="S{:02d}".format(rng.randint(1, 20)),
    )


def _make_result(case_id: str, rng: random.Random, fail_rate: float,
                 elapsed_s: float) -> EvalResult:
    if rng.random() < fail_rate:
        status = rng.choice([
            Status.FEA_FAILED, Status.INVALID_GEOMETRY, Status.TIMEOUT,
        ])
        return EvalResult.failed(
            layout_id=case_id,
            status=status,
            elapsed_s=elapsed_s,
            reason="模拟 A 侧求解失败",
        )
    metrics = {key: _metric_value(key, rng) for key in REQUIRED_METRICS}
    return EvalResult(
        layout_id=case_id,
        status=Status.OK,
        metrics=metrics,
        elapsed_s=elapsed_s,
        stage_count=36,
        model_rebuild_success=True,
        solver="MOCK-A",
    )


def _write_sidecar(path: Path, task_id: str, status: dict[str, str],
                   elapsed: dict[str, float]) -> None:
    payload = {
        "task_id": task_id,
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "cases": [
            {
                "case_id": case_id,
                "status": state,
                "elapsed_s": round(elapsed.get(case_id, 0.0), 2),
            }
            for case_id, state in status.items()
        ],
    }
    _atomic_write_json(path, payload)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="模拟 A 侧写回 AnalysisResponse")
    parser.add_argument("--exchange-dir", default=None, help="交换目录，默认 runs/exchange")
    parser.add_argument("--task-id", default=None, help="要模拟的 task_id；默认取最新请求")
    parser.add_argument("--interval", type=float, default=5.0, help="每轮间隔秒数，默认 5")
    parser.add_argument("--per-tick", type=int, default=3, help="每轮新启动的 case 数，默认 3")
    parser.add_argument("--fail-rate", type=float, default=0.15, help="模拟失败比例，默认 0.15")
    parser.add_argument("--seed", type=int, default=None, help="随机种子，便于复现")
    parser.add_argument("--keep-existing", action="store_true",
                        help="不清除已有的响应/边车文件（默认先清除）")
    args = parser.parse_args(argv)

    if args.interval <= 0:
        raise SystemExit("--interval 必须大于 0")
    if args.per_tick <= 0:
        raise SystemExit("--per-tick 必须大于 0")
    if not 0.0 <= args.fail_rate <= 1.0:
        raise SystemExit("--fail-rate 必须在 0~1 之间")

    exchange_dir = Path(args.exchange_dir) if args.exchange_dir else default_exchange_dir()
    exchange_dir.mkdir(parents=True, exist_ok=True)

    request_path = _select_request(exchange_dir, args.task_id)
    parsed = parse_analysis_request(
        json.loads(request_path.read_text(encoding="utf-8"))
    )
    case_ids = [case.case_id for case in parsed.cases]
    if not case_ids:
        raise SystemExit("请求文件里没有 case：{}".format(request_path))

    task_id = parsed.task_id
    response_path = exchange_dir / response_filename(task_id)
    sidecar_path = exchange_dir / (
        response_filename(task_id)[:-len(".json")] + SIDECAR_SUFFIX
    )

    if not args.keep_existing:
        for path in (response_path, sidecar_path):
            if path.exists():
                path.unlink()

    rng = random.Random(args.seed)
    status = {case_id: "queued" for case_id in case_ids}
    elapsed = {case_id: 0.0 for case_id in case_ids}
    results: dict[str, EvalResult] = {}

    _write_sidecar(sidecar_path, task_id, status, elapsed)
    print("A 侧模拟启动：task_id={} cases={} 间隔={}s".format(
        task_id, len(case_ids), args.interval,
    ))
    print("请求：{}".format(request_path))
    print("边车：{}".format(sidecar_path))
    print("最终：{}".format(response_path))
    print("按 Ctrl+C 可提前停止。")

    round_no = 0
    while True:
        time.sleep(args.interval)
        round_no += 1

        # 上一轮 running 的 case 本轮出结果
        for case_id in list(status):
            if status[case_id] != "running":
                continue
            elapsed[case_id] += rng.uniform(1.0, max(1.0, args.interval))
            result = _make_result(case_id, rng, args.fail_rate, elapsed[case_id])
            results[case_id] = result
            status[case_id] = "success" if result.ok else "failed"

        # 本轮再启动若干个 queued case
        pending = [cid for cid, state in status.items() if state == "queued"]
        if pending:
            count = min(len(pending), args.per_tick)
            for case_id in rng.sample(pending, count):
                status[case_id] = "running"

        _write_sidecar(sidecar_path, task_id, status, elapsed)

        done = sum(1 for s in status.values() if s in ("success", "failed"))
        running = sum(1 for s in status.values() if s == "running")
        print("第 {} 轮：完成 {}/{}，运行中 {}，排队 {}".format(
            round_no, done, len(case_ids), running, len(case_ids) - done - running,
        ))

        if done == len(case_ids):
            response = build_analysis_response(parsed, results)
            _atomic_write_json(response_path, response)
            print("已写最终响应：{}".format(response_path))
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
