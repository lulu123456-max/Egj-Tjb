#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JSON 交互演示：模拟 B 提交墩位、A 计算回填、B 取结果三步。

    python scripts/exchange_demo.py
产物在 runs/exchange/（已 gitignore），可直接打开看格式。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Layout, Pier  # noqa: E402
from src.midas_opt.exchange import (  # noqa: E402
    ExchangePaths,
    append_jsonl,
    build_request,
    build_result,
    collect,
    parse_request,
    parse_result,
    pending,
    read_json,
    read_jsonl,
    submit,
    write_json,
)
from src.midas_opt.mock import MockEvaluator  # noqa: E402


def main() -> int:
    paths = ExchangePaths(root=ROOT / "runs" / "exchange")
    evaluator = MockEvaluator()
    model_fp = evaluator.capabilities().model_fingerprint

    # ---------- 1. B 侧：提交三套墩位 ----------
    layouts = {
        "r-001": Layout(piers=(Pier(12.0, 3.0, "Q235"),)),
        "r-002": Layout(piers=(Pier(12.0, 3.0, "Q235"), Pier(36.0, 3.0, "Q235"))),
        "r-003": Layout(piers=(Pier(12.0, 3.0, "Q345"), Pier(36.0, 3.0, "Q345"),
                               Pier(60.0, 3.0, "Q345"))),
    }
    for request_id, layout in layouts.items():
        record = build_request(layout, model_fingerprint=model_fp, request_id=request_id)
        submit(record, paths)
        write_json(paths.single_request(request_id), record)
    print(f"B 提交 {len(layouts)} 条请求 -> {paths.requests}")

    # ---------- 2. A 侧：处理待办 ----------
    for request_id in pending(paths):
        record = next(r for r in read_jsonl(paths.requests) if r["request_id"] == request_id)
        parsed = parse_request(record)
        result = evaluator.evaluate(parsed.layout)
        append_jsonl(paths.results,
                     build_result(result, request_id=request_id, model_fingerprint=model_fp))
        write_json(paths.single_result(request_id),
                   build_result(result, request_id=request_id, model_fingerprint=model_fp))
    print(f"A 已回填 -> {paths.results}")

    # ---------- 3. B 侧：取结果 ----------
    index = collect(read_jsonl(paths.results))
    print(f"\n{'请求':<8}{'状态':<18}{'造价':>10}{'挠度 mm':>10}{'反力 kN':>10}")
    print("-" * 58)
    for request_id in layouts:
        result = parse_result(index[request_id])
        print(f"{request_id:<8}{result.status.value:<18}{result.cost:>10.0f}"
              f"{result.metrics['defl_z'].value:>10.1f}"
              f"{result.metrics['pier_reaction'].value:>10.0f}")

    sample = read_json(paths.single_request("r-001"))
    print("\n单条请求文件示例（runs/exchange/single/r-001.request.json）：")
    import json as _json
    print(_json.dumps(sample, ensure_ascii=False, indent=2)[:600])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
