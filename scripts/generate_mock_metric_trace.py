# -*- coding: utf-8 -*-
"""生成 MetricTrace v1.0 模拟轨迹数据，便于无 MIDAS 时预览「查看方案细节」界面。

数据来源为固定快照 ``examples/metric_trace_mock_recommendation.json`` 的三套模拟方案，
按契约 ``docs/MetricTrace_JSON_Contract_v1.0.md`` 生成合法 JSONL：
  - G0000_I002（推荐方案）
      -> runs/exchange/MetricTrace_TASK-GA-INIT-MOCK-SNAPSHOT.jsonl
  - G0004_I001（力学最优）、G0004_I002（支墩最少）
      -> runs/exchange/MetricTrace_TASK-GA-INIT-MOCK-SNAPSHOT-G004.jsonl
使用固定快照，与运行中的程序写出的 exports/Recommended_TASK-GA-INIT-MOCK.json 隔离。

用法："E:\\00_工作\\8.课题\\5下承式钢箱系杆拱桥整体顶推施工关键技术研究\\临时支墩生成软件\\.venv\\Scripts\\python.exe" scripts/generate_mock_metric_trace.py
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.monitoring import metric_trace as mt  # noqa: E402

RECO_PATH = ROOT / "examples" / "metric_trace_mock_recommendation.json"
EXCHANGE_DIR = ROOT / "runs" / "exchange"
LAUNCH_END = 222.172
ON_LEAD = 22.0
OFF_LAG = 30.0


def _shape(distance: float, metric_index: int, seed: float) -> float:
    """确定性的起伏曲线，保证不同指标/方案形态可区分。"""
    phase = (distance / LAUNCH_END) * 2.0 * math.pi
    offset = seed + metric_index * 0.63
    raw = (0.55 + 0.28 * math.sin(phase + offset)
           + 0.17 * math.sin(2.2 * phase + 1.4 * offset))
    return max(0.12, min(1.0, raw))


def _metrics_at(distance: float, indicators: dict, seed: float) -> dict:
    """同距离共用一组 after 工况指标；包络不超过主响应全过程最大值。"""
    values = {}
    for index, key in enumerate(mt.METRIC_KEYS):
        main_value = float(indicators.get(key) or 0.0)
        ratio = _shape(distance, index, seed)
        values[key] = min(round(main_value * ratio, 3), round(main_value, 3))
    return values


def build_trace(scheme: dict, task_id: str) -> dict:
    case_id = str(scheme["case_id"])
    generation = mt.generation_from_case_id(case_id)
    seed = (generation or 0) * 0.9 + len(scheme.get("piers", [])) * 0.05
    indicators = scheme.get("indicators") or {}

    pier_events = []
    for index, pier in enumerate(scheme.get("piers", []), start=1):
        x = float(pier["x"])
        pier_id = "P{:02d}".format(index)
        pier_events.append({
            "pier_id": pier_id, "pier_no": index,
            "pier_type": pier.get("pier_type") or "temporary",
            "event": "on", "distance": round(max(0.5, x - ON_LEAD), 3),
        })
        pier_events.append({
            "pier_id": pier_id, "pier_no": index,
            "pier_type": pier.get("pier_type") or "temporary",
            "event": "off", "distance": round(min(LAUNCH_END - 0.5, x + OFF_LAG), 3),
        })

    # 按距离升序，同距离按墩序升序（契约 §6）
    pier_events.sort(key=lambda item: (item["distance"], item["pier_no"]))
    events = []
    for seq, item in enumerate(pier_events, start=1):
        distance = item["distance"]
        kind = item["event"]
        events.append({
            "seq": seq,
            "pier_id": item["pier_id"],
            "pier_no": item["pier_no"],
            "pier_type": item["pier_type"],
            "event": kind,
            "distance": distance,
            "stage_name": "顶推{:.3f}-{}".format(
                distance, "上墩" if kind == "on" else "脱离"),
            "metrics": _metrics_at(distance, indicators, seed),
        })

    envelope = {}
    for key in mt.METRIC_KEYS:
        peak = max((e["metrics"][key] for e in events), default=None)
        main_value = indicators.get(key)
        envelope[key] = min(peak, float(main_value)) if (
            peak is not None and main_value is not None) else peak

    return {
        "trace_version": mt.TRACE_VERSION,
        "task_id": task_id,
        "case_id": case_id,
        "status": "success",
        "units": {"distance": "m", "stress": "MPa"},
        "launch": {"launch_end": LAUNCH_END},
        "events": events,
        "envelope": envelope,
        "error": None,
        "generation": generation,
        "individual_id": int(case_id.split("_I")[-1]) if "_I" in case_id else None,
    }


def main() -> int:
    payload = json.loads(RECO_PATH.read_text(encoding="utf-8"))
    batch = payload["batch_id"]
    EXCHANGE_DIR.mkdir(parents=True, exist_ok=True)

    by_file: dict[str, list[dict]] = {}
    for scheme in payload["schemes"]:
        case_id = str(scheme.get("case_id") or "")
        gen = mt.generation_from_case_id(case_id)
        if gen is None:
            continue
        path = mt.trace_path_for_case(EXCHANGE_DIR, batch, case_id)
        task_id = batch if gen == 0 else "{}-G{:03d}".format(batch, gen)
        by_file.setdefault(str(path), []).append(build_trace(scheme, task_id))

    for filename, rows in by_file.items():
        path = Path(filename)
        path.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False, separators=(",", ":"))
                      for row in rows) + "\n",
            encoding="utf-8")
        traces, warnings = mt.parse_trace_file(path)
        assert not warnings, warnings
        for row in rows:
            trace = traces[row["case_id"]]
            scheme = next(s for s in payload["schemes"]
                          if s["case_id"] == row["case_id"])
            assert not mt.trace_exceeds_main(trace, scheme.get("indicators"))
        print("生成 {}：{} 行，{} 个事件".format(
            path.name, len(rows), sum(len(t["events"]) for t in rows)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
