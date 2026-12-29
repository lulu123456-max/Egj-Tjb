#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MetricTrace v1.0 离线自检：不连 MIDAS。

覆盖：
1. 请求解析保留 pier_id；
2. 真实 M2 规划 → 轨迹元数据（launch_end / 逐墩事件 / after 工况名）；
3. 轨迹行字段、排序、null、envelope；
4. 文件清空 / 追加写；
5. envelope 超过主响应的日志判定。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import MetricValue, Pier  # noqa: E402
from src.midas_opt.exchange import (  # noqa: E402
    build_analysis_request,
    metric_trace_filename,
    parse_analysis_request,
)
from src.midas_opt.launch_stage_plan import plan_launch_stages  # noqa: E402
from src.midas_opt.mct_doc import MctDocument  # noqa: E402
from src.midas_opt.metric_trace import (  # noqa: E402
    TRACE_METRIC_KEYS,
    append_trace_line,
    build_trace_line,
    pier_numbers,
    reset_trace_file,
    trace_exceeds_main,
    trace_metadata_from_planning,
)

MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


def _request():
    return parse_analysis_request(build_analysis_request(
        "TASK-CHECK-TRACE", "PROJECT-CHECK-TRACE", [{
            "case_id": "C1", "generation": 1, "individual_id": 2,
            "piers": [
                {"pier_id": "P02", "x": 20.0, "y": 15.8},
                {"pier_id": "F01", "x": 240.0, "y": -15.8,
                 "pier_type": "permanent"},
                {"pier_id": "P01", "x": 20.0, "y": -15.8},
            ],
        }],
    ))


def main() -> int:
    request = _request()
    case = request.cases[0]
    assert [p.pier_id for p in case.piers] == ["P02", "F01", "P01"]
    numbers = pier_numbers(case)
    assert numbers == {2: 1, 1: 3, 0: 2}, numbers
    print("[OK] 请求保留 pier_id，pier_no 按 x→y→pier_id 排序")

    # 真实 M2 规划：用真实模型 + 演示墩位
    model = MctDocument.read(MODEL)
    piers = []
    for x in (20, 60, 100, 140, 190, 250, 300, 350):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=float(x), y=float(y)))
    for x in (200, 240):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=float(x), y=float(y)))
    planning = plan_launch_stages(model, piers, launch_direction=(1.0, 0.0))
    meta = trace_metadata_from_planning(planning)
    assert meta["events"], "规划没有关键事件"
    assert meta["launch_end"] == round(planning.launch_end, 3)
    for event in meta["events"]:
        assert event["event"] in ("on", "off")
        assert 0.0 <= event["distance"] < meta["launch_end"]
        assert event["stage_name"].startswith("顶推")
        assert 0 <= event["support_index"] < len(piers)
    print(f"[OK] 规划元数据：{len(meta['events'])} 个事件，"
          f"launch_end={meta['launch_end']}")

    # 构造每个 after 工况的六项指标（仅用于自检轨迹行）
    stage_metrics = {}
    for index, event in enumerate(meta["events"], start=1):
        block = stage_metrics.setdefault(event["stage_name"], {})
        for b_key, internal_key in TRACE_METRIC_KEYS:
            block[internal_key] = MetricValue(
                value=float(index) + 0.123, critical_stage=index,
                critical_section="E1",
            )

    # 用真实规划 + 全部墩构造一份对齐的请求 case（支撑下标对应）
    real_case = parse_analysis_request(build_analysis_request(
        "TASK-CHECK-TRACE", "PROJECT-CHECK-TRACE", [{
            "case_id": "C1",
            "piers": [
                {"pier_id": f"P{i + 1:02d}", "x": p.x, "y": p.y}
                for i, p in enumerate(piers)
            ],
        }],
    )).cases[0]
    line = build_trace_line("TASK-CHECK-TRACE", real_case, meta, stage_metrics)
    assert line is not None
    assert line["trace_version"] == "1.0"
    assert line["status"] == "success"
    assert line["units"] == {"distance": "m", "stress": "MPa"}
    assert line["launch"] == {"launch_end": meta["launch_end"]}
    assert line["error"] is None
    assert len(line["events"]) == len(meta["events"])
    assert [event["seq"] for event in line["events"]] == list(
        range(1, len(line["events"]) + 1)
    )
    keys = [(e["distance"], e["pier_no"]) for e in line["events"]]
    assert keys == sorted(keys), "events 未按 distance/pier_no 排序"
    for event in line["events"]:
        assert set(event["metrics"]) == {b_key for b_key, _ in TRACE_METRIC_KEYS}
        assert event["stage_name"].startswith("顶推")
    envelope = line["envelope"]
    for b_key, _internal in TRACE_METRIC_KEYS:
        values = [e["metrics"][b_key] for e in line["events"]
                  if e["metrics"][b_key] is not None]
        assert envelope[b_key] == (max(values) if values else None)
    print("[OK] 轨迹行字段、事件排序、envelope 自洽")

    # 文件清空 + 追加
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / metric_trace_filename("TASK-CHECK-TRACE")
        reset_trace_file(path)
        append_trace_line(path, line)
        append_trace_line(path, line)
        rows = [json.loads(text) for text in
                path.read_text(encoding="utf-8").splitlines()]
        assert len(rows) == 2 and rows[0]["case_id"] == "C1"
    print("[OK] MetricTrace 文件清空/追加写")

    # envelope 超过主响应 → 记录判定
    main_metrics = {}
    for b_key, internal_key in TRACE_METRIC_KEYS:
        value = envelope[b_key] if envelope[b_key] is not None else 0.0
        if b_key == "guide_combined":
            value = value - 1.0
        main_metrics[internal_key] = MetricValue(value=value)
    violations = trace_exceeds_main(line, main_metrics)
    assert [key for key, _, _ in violations] == ["guide_combined"]
    print("[OK] envelope 超过主响应 +0.001 的提示判定")
    print("MetricTrace self-check OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
