# -*- coding: utf-8 -*-
"""MetricTrace v1.0 旁路契约的离线测试（不连 MIDAS）。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import (  # noqa: E402
    REQUIRED_METRICS,
    EvalResult,
    MetricValue,
    Status,
)
from src.midas_opt.exchange import (  # noqa: E402
    build_analysis_request,
    metric_trace_filename,
    parse_analysis_request,
)
from src.midas_opt.metric_trace import (  # noqa: E402
    TRACE_METRIC_KEYS,
    MetricTraceError,
    append_trace_line,
    build_trace_line,
    pier_numbers,
    reset_trace_file,
    trace_exceeds_main,
    trace_metadata_from_planning,
)
from src.midas_opt.launch_state import request_fingerprint  # noqa: E402

INTERNAL = dict((b_key, internal) for b_key, internal in TRACE_METRIC_KEYS)


def _request():
    return parse_analysis_request(build_analysis_request(
        "TASK-TRACE",
        "PROJECT-TRACE",
        [{
            "case_id": "C1",
            "generation": 3,
            "individual_id": 7,
            "piers": [
                {"pier_id": "P02", "x": 20.0, "y": 15.8},
                {"pier_id": "F01", "x": 40.0, "y": -15.8, "pier_type": "permanent"},
                {"pier_id": "P01", "x": 20.0, "y": -15.8},
            ],
        }],
    ))


def _planning():
    stages = (
        SimpleNamespace(name="顶推10", kind="before", event_group_index=0),
        SimpleNamespace(name="顶推10-上墩", kind="after_up", event_group_index=0),
        SimpleNamespace(name="顶推30-上墩+脱离", kind="after_mixed",
                        event_group_index=1),
        SimpleNamespace(name="最终状态", kind="final", event_group_index=None),
    )
    events = (
        SimpleNamespace(events=(
            SimpleNamespace(support_index=2, kind="up", distance=10.0),
        )),
        SimpleNamespace(events=(
            SimpleNamespace(support_index=1, kind="up", distance=30.0),
            SimpleNamespace(support_index=0, kind="release", distance=30.0),
        )),
    )
    return SimpleNamespace(launch_end=50.0, stages=stages, events=events)


def _stage_metrics():
    return {
        "顶推10-上墩": {
            INTERNAL["guide_combined"]: MetricValue(value=120.152),
            INTERNAL["guide_shear"]: MetricValue(value=55.2),
            INTERNAL["arch_combined"]: MetricValue(value=168.4),
            INTERNAL["arch_shear"]: MetricValue(value=99.8),
            INTERNAL["tie_combined"]: MetricValue(value=150.2),
            INTERNAL["tie_shear"]: MetricValue(value=71.3),
        },
        "顶推30-上墩+脱离": {
            INTERNAL["arch_combined"]: MetricValue(value=130.25),
            INTERNAL["arch_shear"]: MetricValue(value=88.4),
            INTERNAL["tie_combined"]: MetricValue(value=132.7),
            INTERNAL["tie_shear"]: MetricValue(value=64.15),
        },
    }


class TestPierNumbers(unittest.TestCase):
    def test_sorted_by_x_then_y_then_pier_id(self):
        request = _request()
        numbers = pier_numbers(request.cases[0])
        # 请求顺序：P02(20,15.8) → F01(40,-15.8) → P01(20,-15.8)
        self.assertEqual(numbers, {2: 1, 1: 3, 0: 2})

    def test_same_position_uses_pier_id_tiebreak(self):
        request = parse_analysis_request(build_analysis_request(
            "T", "P", [{
                "case_id": "C1",
                "piers": [
                    {"pier_id": "B", "x": 1.0, "y": 2.0},
                    {"pier_id": "A", "x": 1.0, "y": 2.0},
                ],
            }],
        ))
        numbers = pier_numbers(request.cases[0])
        self.assertEqual(numbers, {1: 1, 0: 2})


class TestTraceMetadata(unittest.TestCase):
    def test_planning_metadata(self):
        meta = trace_metadata_from_planning(_planning())
        self.assertEqual(meta["launch_end"], 50.0)
        self.assertEqual(len(meta["events"]), 3)
        self.assertEqual(meta["events"][0], {
            "support_index": 2, "event": "on", "distance": 10.0,
            "stage_name": "顶推10-上墩",
        })
        self.assertEqual(meta["events"][1]["event"], "on")
        self.assertEqual(meta["events"][1]["stage_name"], "顶推30-上墩+脱离")
        self.assertEqual(meta["events"][2]["event"], "off")

    def test_missing_after_stage_rejected(self):
        planning = _planning()
        planning.stages = tuple(
            stage for stage in planning.stages if stage.kind != "after_mixed"
        )
        with self.assertRaises(MetricTraceError):
            trace_metadata_from_planning(planning)

    def test_unknown_event_kind_rejected(self):
        planning = _planning()
        planning.events[0].events[0].kind = "bogus"
        with self.assertRaises(MetricTraceError):
            trace_metadata_from_planning(planning)


class TestTraceLine(unittest.TestCase):
    def _line(self):
        request = _request()
        case = request.cases[0]
        meta = trace_metadata_from_planning(_planning())
        return build_trace_line(request.task_id, case, meta, _stage_metrics())

    def test_fields_and_ordering(self):
        line = self._line()
        self.assertEqual(line["trace_version"], "1.0")
        self.assertEqual(line["task_id"], "TASK-TRACE")
        self.assertEqual(line["case_id"], "C1")
        self.assertEqual(line["status"], "success")
        self.assertEqual(line["units"], {"distance": "m", "stress": "MPa"})
        self.assertEqual(line["launch"], {"launch_end": 50.0})
        self.assertIsNone(line["error"])
        self.assertEqual(line["generation"], 3)
        self.assertEqual(line["individual_id"], 7)

        events = line["events"]
        self.assertEqual([event["seq"] for event in events], [1, 2, 3])
        self.assertEqual(
            [(event["distance"], event["pier_no"]) for event in events],
            [(10.0, 1), (30.0, 2), (30.0, 3)],
        )
        self.assertEqual(events[0]["pier_id"], "P01")
        self.assertEqual(events[0]["pier_type"], "temporary")
        self.assertEqual(events[0]["event"], "on")
        self.assertEqual(events[0]["stage_name"], "顶推10-上墩")
        self.assertEqual(events[1]["pier_id"], "P02")
        self.assertEqual(events[1]["event"], "off")
        self.assertEqual(events[2]["pier_id"], "F01")
        self.assertEqual(events[2]["pier_type"], "permanent")
        self.assertEqual(events[2]["event"], "on")

    def test_metrics_and_nulls(self):
        line = self._line()
        first = line["events"][0]["metrics"]
        self.assertEqual(set(first), set(INTERNAL))
        self.assertEqual(first["guide_combined"], 120.152)
        self.assertEqual(first["guide_shear"], 55.2)
        # 第二个 after 工况没有导梁结果 → null，不能写 0
        second = line["events"][1]["metrics"]
        self.assertIsNone(second["guide_combined"])
        self.assertIsNone(second["guide_shear"])
        self.assertEqual(second["arch_combined"], 130.25)

    def test_envelope_only_from_events(self):
        line = self._line()
        env = line["envelope"]
        self.assertEqual(env["guide_combined"], 120.152)
        self.assertEqual(env["arch_combined"], 168.4)
        self.assertEqual(env["tie_combined"], 150.2)
        self.assertEqual(env["tie_shear"], 71.3)

    def test_no_events_returns_none(self):
        request = _request()
        meta = trace_metadata_from_planning(_planning())
        meta["events"] = []
        self.assertIsNone(build_trace_line(
            request.task_id, request.cases[0], meta, _stage_metrics()
        ))

    def test_distance_outside_window_rejected(self):
        request = _request()
        meta = trace_metadata_from_planning(_planning())
        meta["events"][0]["distance"] = 60.0
        with self.assertRaises(MetricTraceError):
            build_trace_line(request.task_id, request.cases[0], meta,
                             _stage_metrics())

    def test_exceeds_main_detection(self):
        line = self._line()
        main_metrics = {}
        for b_key, internal_key in TRACE_METRIC_KEYS:
            value = line["envelope"][b_key]
            if value is None:
                value = 0.0
            if b_key == "guide_combined":
                value = 100.0  # 轨迹 120.152 > 主响应 100 + 0.001
            main_metrics[internal_key] = MetricValue(value=value)
        violations = trace_exceeds_main(line, main_metrics)
        self.assertEqual(violations, [("guide_combined", 120.152, 100.0)])

    def test_exceeds_main_not_triggered_when_lower(self):
        line = self._line()
        main_metrics = {
            internal: MetricValue(value=200.0)
            for _b_key, internal in TRACE_METRIC_KEYS
        }
        self.assertEqual(trace_exceeds_main(line, main_metrics), [])


class TestTraceFiles(unittest.TestCase):
    def test_filename(self):
        self.assertEqual(metric_trace_filename("TASK-1"),
                         "MetricTrace_TASK-1.jsonl")

    def test_reset_and_append_jsonl(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / metric_trace_filename("TASK-1")
            path.write_text("stale\n", encoding="utf-8")
            reset_trace_file(path)
            self.assertEqual(path.read_text(encoding="utf-8"), "")
            append_trace_line(path, {"case_id": "C1", "events": []})
            append_trace_line(path, {"case_id": "C2", "events": []})
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            self.assertEqual(json.loads(lines[0])["case_id"], "C1")
            self.assertEqual(json.loads(lines[1])["case_id"], "C2")


class TestRequestPierId(unittest.TestCase):
    def test_parsed_request_keeps_pier_id(self):
        case = _request().cases[0]
        self.assertEqual([pier.pier_id for pier in case.piers],
                         ["P02", "F01", "P01"])

    def test_fingerprint_includes_pier_id(self):
        def make(pier_id):
            return parse_analysis_request(build_analysis_request(
                "T", "P", [{
                    "case_id": "C1",
                    "piers": [{"pier_id": pier_id, "x": 1.0, "y": 2.0}],
                }],
            ))
        self.assertNotEqual(
            request_fingerprint(make("P01")),
            request_fingerprint(make("P99")),
        )

    def test_eval_result_round_trip_keeps_metric_trace(self):
        trace = {"trace_version": "1.0", "case_id": "C1", "events": []}
        result = EvalResult(
            layout_id="x",
            status=Status.OK,
            metrics={
                key: MetricValue(value=1.0) for key in REQUIRED_METRICS
            },
            metric_trace=trace,
        )
        restored = EvalResult.from_dict(result.to_dict(), layout_id="x")
        self.assertEqual(restored.metric_trace, trace)


if __name__ == "__main__":
    unittest.main()
