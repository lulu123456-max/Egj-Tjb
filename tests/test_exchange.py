# -*- coding: utf-8 -*-
"""JSON 交互层测试：往返一致性、防篡改、批量队列。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import (  # noqa: E402
    METRIC_SPEC,
    REQUIRED_METRICS,
    EvalResult,
    Layout,
    MetricValue,
    Pier,
    Status,
)
from src.midas_opt.exchange import (  # noqa: E402
    EXCHANGE_VERSION,
    ExchangeError,
    ExchangePaths,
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


def _layout() -> Layout:
    return Layout(piers=(Pier(12.5, 3.0, "Q235"), Pier(47.0, 3.0, "Q345")))


def _result(layout: Layout, status: Status = Status.OK) -> EvalResult:
    if status is not Status.OK:
        return EvalResult.failed(layout.layout_id(), status, reason="求解不收敛")
    metrics = {
        key: MetricValue(value=float(i + 1), unit=METRIC_SPEC[key]["unit"],
                         stage="顶推 45m", entity=f"N{1000 + i}")
        for i, key in enumerate(REQUIRED_METRICS)
    }
    return EvalResult(layout_id=layout.layout_id(), status=Status.OK, metrics=metrics,
                      cost=12000.0, elapsed_s=43.2, diagnostics={"stages_used": 18})


class TestRequest(unittest.TestCase):
    def test_round_trip(self):
        layout = _layout()
        record = build_request(layout, model_fingerprint="fp123", stage_mode="key")
        parsed = parse_request(record)
        self.assertEqual(parsed.layout.layout_id(), layout.layout_id())
        self.assertEqual(parsed.model_fingerprint, "fp123")
        self.assertEqual(parsed.stage_mode, "key")
        self.assertEqual(parsed.coordinates, "continuous")

    def test_payload_is_plain_json(self):
        record = build_request(_layout(), model_fingerprint="fp")
        text = json.dumps(record, ensure_ascii=False)
        self.assertIn("layout_id", json.loads(text))
        self.assertEqual(record["v"], EXCHANGE_VERSION)

    def test_tampered_layout_id_rejected(self):
        record = build_request(_layout(), model_fingerprint="fp")
        record["layout_id"] = "deadbeefdeadbeef"
        with self.assertRaises(ExchangeError):
            parse_request(record)

    def test_tampered_coordinates_rejected(self):
        record = build_request(_layout(), model_fingerprint="fp")
        record["layout"]["piers"][0]["x"] = 99.9
        with self.assertRaises(ExchangeError):
            parse_request(record)

    def test_version_mismatch(self):
        record = build_request(_layout(), model_fingerprint="fp")
        record["v"] = "2.0.0"
        with self.assertRaises(ExchangeError):
            parse_request(record)

    def test_wrong_kind(self):
        record = build_request(_layout(), model_fingerprint="fp")
        record["kind"] = "result"
        with self.assertRaises(ExchangeError):
            parse_request(record)

    def test_bad_spec(self):
        record = build_request(_layout(), model_fingerprint="fp")
        record["layout"]["piers"][0]["spec"] = "Q999"
        with self.assertRaises(ExchangeError):
            parse_request(record)

    def test_bad_stage_mode(self):
        with self.assertRaises(ExchangeError):
            build_request(_layout(), model_fingerprint="fp", stage_mode="nope")


class TestResult(unittest.TestCase):
    def test_round_trip(self):
        layout = _layout()
        original = _result(layout)
        record = build_result(original, model_fingerprint="fp123")
        restored = parse_result(record)
        self.assertEqual(restored.status, Status.OK)
        self.assertEqual(restored.cost, 12000.0)
        self.assertEqual(
            {k: v.value for k, v in restored.metrics.items()},
            {k: v.value for k, v in original.metrics.items()},
        )
        self.assertEqual(restored.metrics["defl_z"].stage, "顶推 45m")

    def test_failure_round_trip(self):
        layout = _layout()
        record = build_result(EvalResult.failed(layout.layout_id(), Status.TIMEOUT, reason="超 900s"))
        self.assertEqual(record["error"]["code"], "timeout")
        restored = parse_result(record)
        self.assertEqual(restored.status, Status.TIMEOUT)
        self.assertIn("超 900s", str(restored.diagnostics.get("error")))

    def test_unknown_metric_rejected(self):
        record = build_result(_result(_layout()))
        record["metrics"]["bogus"] = {"value": 1.0, "unit": "MPa"}
        with self.assertRaises(ExchangeError):
            parse_result(record)

    def test_wrong_unit_rejected(self):
        record = build_result(_result(_layout()))
        record["metrics"]["defl_z"]["unit"] = "m"
        with self.assertRaises(ExchangeError):
            parse_result(record)

    def test_missing_metric_with_ok_rejected(self):
        record = build_result(_result(_layout()))
        record["metrics"].pop("defl_z")
        with self.assertRaises(ExchangeError):
            parse_result(record)


class TestStressDetails(unittest.TestCase):
    def _detail(self) -> dict:
        return {
            "component": "Cb(max)", "unit": "MPa",
            "series": [{"stage": "顶推45m", "max": 168.2, "min": -142.0},
                       {"stage": "顶推52m", "max": 180.5, "min": -150.1}],
            "top": [{"element": "E1024", "part": "I", "value": 180.5,
                     "stage": "顶推52m", "sign": "tension"}],
        }

    def test_details_round_trip(self):
        layout = _layout()
        base = _result(layout)
        with_details = EvalResult(layout_id=base.layout_id, status=Status.OK,
                                  metrics=base.metrics, details={"main_stress": self._detail(),
                                                                 "guide_stress": self._detail()})
        record = build_result(with_details)
        self.assertIn("main_stress", record["details"])
        restored = parse_result(record)
        self.assertEqual(restored.details["main_stress"]["series"][1]["max"], 180.5)
        self.assertEqual(restored.details["guide_stress"]["top"][0]["element"], "E1024")

    def test_unknown_detail_group_rejected(self):
        record = build_result(_result(_layout()))
        record["details"]["bogus"] = {"series": [], "top": []}
        with self.assertRaises(ExchangeError):
            parse_result(record)

    def test_request_declares_need(self):
        record = build_request(_layout(), model_fingerprint="fp",
                               need_details=("guide_stress",))
        self.assertEqual(record["need"]["details"], ["guide_stress"])
        self.assertIn("max_pos_stress", record["need"]["metrics"])
        parsed = parse_request(record)
        self.assertEqual(parsed.details, ("guide_stress",))

    def test_request_rejects_unknown_detail(self):
        with self.assertRaises(ExchangeError):
            build_request(_layout(), model_fingerprint="fp", need_details=("bogus",))

    def test_bad_series_type_rejected(self):
        record = build_result(_result(_layout()))
        record["details"]["main_stress"] = {"series": "不是数组"}
        with self.assertRaises(ExchangeError):
            parse_result(record)


class TestFiles(unittest.TestCase):
    def test_write_and_read_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_json(Path(tmp) / "a.json", {"x": "中文"})
            self.assertEqual(read_json(path), {"x": "中文"})
            self.assertFalse(list(Path(tmp).glob("*.tmp")))

    def test_queue_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = ExchangePaths(root=Path(tmp))
            layout = _layout()
            submit(build_request(layout, model_fingerprint="fp", request_id="r1"), paths)
            self.assertEqual(pending(paths), ["r1"])

            result = _result(layout)
            with open(paths.results, "a", encoding="utf-8") as stream:
                stream.write(json.dumps(build_result(result, request_id="r1"),
                                        ensure_ascii=False) + "\n")
            self.assertEqual(pending(paths), [])

            records = list(read_jsonl(paths.results))
            index = collect(records)
            self.assertIn("r1", index)
            self.assertEqual(index["r1"]["status"], "ok")

    def test_bad_jsonl_line_reports_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.jsonl"
            path.write_text('{"a":1}\nnot json\n', encoding="utf-8")
            with self.assertRaises(ExchangeError) as ctx:
                list(read_jsonl(path))
            self.assertIn("第 2 行", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
