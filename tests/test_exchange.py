# -*- coding: utf-8 -*-
"""Spec v1.0 JSON 收发层测试：AnalysisRequest / AnalysisResponse 的往返与防误用。"""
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
    REQUIRED_METRICS,
    EvalResult,
    Layout,
    MetricValue,
    Pier,
    Status,
)
from src.midas_opt.exchange import (  # noqa: E402
    MESSAGE_REQUEST,
    MESSAGE_RESPONSE,
    ExchangeError,
    build_analysis_request,
    build_analysis_response,
    mechanics_from_metrics,
    metrics_from_mechanics,
    parse_analysis_request,
    parse_analysis_response,
    read_json,
    request_filename,
    response_filename,
    results_by_case_id,
    write_json,
)
from src.midas_opt.mock import MockEvaluator  # noqa: E402

TASK = "TASK-20261215-0001"
PROJECT = "TiedArchBridge_Push_01"


def _cases() -> list[dict]:
    return [
        {
            "case_id": "G0012_I001",
            "generation": 12,
            "individual_id": 1,
            "piers": [
                {"pier_id": "P01", "x": 12.0, "y": 3.0, "section_id": "Q235"},
                {"pier_id": "P02", "x": 36.0, "y": 3.0},
            ],
        },
        {"case_id": "G0012_I002", "piers": [(50.0, 3.0, "Q345"), (80.0, 3.0)]},
    ]


def _request() -> dict:
    return build_analysis_request(TASK, PROJECT, _cases())


def _result(layout: Layout, status: Status = Status.OK) -> EvalResult:
    if status is not Status.OK:
        return EvalResult.failed(layout.layout_id(), status, error_code="SOLVER_FAILED",
                                 reason="求解不收敛", stage=23)
    metrics = {
        key: MetricValue(value=float(i + 1), critical_stage=10 + i,
                         critical_section=f"GB-S{i + 1}")
        for i, key in enumerate(REQUIRED_METRICS)
    }
    return EvalResult(
        layout_id=layout.layout_id(), status=Status.OK, metrics=metrics,
        elapsed_s=43.2, stage_count=36, model_rebuild_success=True, solver="MIDAS/Civil",
    )


class TestRequest(unittest.TestCase):
    def test_spec_fields(self):
        record = _request()
        self.assertEqual(record["schema_version"], "1.1")
        self.assertEqual(record["message_type"], MESSAGE_REQUEST)
        self.assertEqual(record["task_id"], TASK)
        self.assertEqual(record["project_id"], PROJECT)
        self.assertEqual(record["sender"], "B")
        self.assertEqual(record["receiver"], "A")
        self.assertEqual(record["units"], {"coordinate": "m", "stress": "MPa"})
        self.assertEqual(record["coordinate_system"], "PROJECT_XY")
        self.assertEqual(record["model_config"]["midas_model_version"], "MIDAS_V1.0")
        self.assertEqual(record["model_config"]["launch_direction"], {"x": 1.0, "y": 0.0})
        self.assertEqual(record["result_definition"]["stress_value"],
                         "max_absolute_over_all_stages")
        self.assertEqual(len(record["cases"]), 2)

    def test_piers_normalized(self):
        record = _request()
        p0 = record["cases"][0]["piers"][0]
        self.assertEqual(p0, {"pier_id": "P01", "x": 12.0, "y": 3.0,
                              "pier_type": "temporary", "section_id": "Q235"})
        p1 = record["cases"][0]["piers"][1]
        self.assertEqual(p1["pier_id"], "P02")
        self.assertNotIn("section_id", p1)
        p2 = record["cases"][1]["piers"][0]
        self.assertEqual(p2, {"pier_id": "P01", "x": 50.0, "y": 3.0,
                              "pier_type": "temporary", "section_id": "Q345"})

    def test_round_trip(self):
        parsed = parse_analysis_request(_request())
        self.assertEqual(parsed.task_id, TASK)
        self.assertEqual(parsed.project_id, PROJECT)
        self.assertEqual([c.case_id for c in parsed.cases], ["G0012_I001", "G0012_I002"])
        first = parsed.cases[0]
        self.assertEqual(first.generation, 12)
        self.assertEqual(first.individual_id, 1)
        self.assertEqual(len(first.piers), 2)
        self.assertIsInstance(first.piers[0], Pier)
        self.assertEqual(first.piers[0].x, 12.0)
        self.assertEqual(first.piers[0].section_id, "Q235")
        self.assertEqual(first.piers[1].section_id, None)

    def test_direction_normalized(self):
        record = build_analysis_request(TASK, PROJECT, _cases(), launch_direction=(3.0, 4.0))
        self.assertAlmostEqual(record["model_config"]["launch_direction"]["x"], 0.6)
        self.assertAlmostEqual(record["model_config"]["launch_direction"]["y"], 0.8)
        self.assertAlmostEqual(
            sum(v * v for v in parse_analysis_request(record).launch_direction), 1.0
        )

    def test_wrong_schema_version(self):
        record = _request()
        record["schema_version"] = "2.0"
        with self.assertRaises(ExchangeError) as ctx:
            parse_analysis_request(record)
        self.assertEqual(ctx.exception.code, "INVALID_SCHEMA_VERSION")

    def test_wrong_message_type(self):
        record = _request()
        record["message_type"] = MESSAGE_RESPONSE
        with self.assertRaises(ExchangeError) as ctx:
            parse_analysis_request(record)
        self.assertEqual(ctx.exception.code, "INVALID_JSON")

    def test_missing_task_id(self):
        record = _request()
        record.pop("task_id")
        with self.assertRaises(ExchangeError) as ctx:
            parse_analysis_request(record)
        self.assertEqual(ctx.exception.code, "INVALID_TASK_ID")

    def test_duplicate_case_id(self):
        with self.assertRaises(ExchangeError) as ctx:
            build_analysis_request(TASK, PROJECT, [
                {"case_id": "C1", "piers": [(1.0, 2.0)]},
                {"case_id": "C1", "piers": [(3.0, 4.0)]},
            ])
        self.assertEqual(ctx.exception.code, "DUPLICATE_CASE_ID")

    def test_empty_piers_rejected(self):
        with self.assertRaises(ExchangeError) as ctx:
            build_analysis_request(TASK, PROJECT, [{"case_id": "C1", "piers": []}])
        self.assertEqual(ctx.exception.code, "EMPTY_PIERS")

    def test_bad_coordinate_rejected(self):
        record = _request()
        record["cases"][0]["piers"][0]["x"] = "abc"
        with self.assertRaises(ExchangeError) as ctx:
            parse_analysis_request(record)
        self.assertEqual(ctx.exception.code, "INVALID_COORDINATE")

    def test_empty_cases_rejected(self):
        with self.assertRaises(ExchangeError):
            build_analysis_request(TASK, PROJECT, [])

    def test_zero_direction_rejected(self):
        with self.assertRaises(ExchangeError):
            build_analysis_request(TASK, PROJECT, _cases(), launch_direction=(0.0, 0.0))


class TestPierType(unittest.TestCase):
    """Spec v1.1 墩位类型：缺省 temporary、显式 permanent、非法报错、往返保留。"""

    def test_default_pier_type_is_temporary(self):
        record = _request()
        for case in record["cases"]:
            for pier in case["piers"]:
                self.assertEqual(pier["pier_type"], "temporary")
        parsed = parse_analysis_request(record)
        self.assertTrue(all(p.pier_type == "temporary"
                            for c in parsed.cases for p in c.piers))

    def test_omitted_pier_type_in_v11_defaults_temporary(self):
        """省略 pier_type 的 v1.1 报文解析后默认 temporary。"""
        record = _request()
        for case in record["cases"]:
            for pier in case["piers"]:
                pier.pop("pier_type", None)
        parsed = parse_analysis_request(record)
        self.assertTrue(all(p.pier_type == "temporary"
                            for c in parsed.cases for p in c.piers))

    def test_explicit_permanent_round_trips(self):
        cases = [{
            "case_id": "C1",
            "piers": [
                {"pier_id": "P01", "x": 1.0, "y": 2.0, "pier_type": "permanent"},
                {"pier_id": "P02", "x": 3.0, "y": 4.0, "pier_type": "temporary"},
            ],
        }]
        record = build_analysis_request(TASK, PROJECT, cases)
        self.assertEqual(record["cases"][0]["piers"][0]["pier_type"], "permanent")
        parsed = parse_analysis_request(record)
        self.assertEqual(parsed.cases[0].piers[0].pier_type, "permanent")
        self.assertEqual(parsed.cases[0].piers[1].pier_type, "temporary")

    def test_tuple_input_pier_type(self):
        cases = [{"case_id": "C1", "piers": [(1.0, 2.0), (3.0, 4.0, "Q235", "permanent")]}]
        record = build_analysis_request(TASK, PROJECT, cases)
        piers = record["cases"][0]["piers"]
        self.assertEqual(piers[0]["pier_type"], "temporary")
        self.assertEqual(piers[1]["pier_type"], "permanent")
        self.assertEqual(piers[1]["section_id"], "Q235")

    def test_illegal_pier_type_rejected_on_build(self):
        cases = [{"case_id": "C1", "piers": [{"x": 1.0, "y": 2.0, "pier_type": "bogus"}]}]
        with self.assertRaises(ExchangeError) as ctx:
            build_analysis_request(TASK, PROJECT, cases)
        self.assertEqual(ctx.exception.code, "INVALID_PIER_TYPE")

    def test_illegal_pier_type_rejected_on_parse(self):
        record = _request()
        record["cases"][0]["piers"][0]["pier_type"] = "bogus"
        with self.assertRaises(ExchangeError) as ctx:
            parse_analysis_request(record)
        self.assertEqual(ctx.exception.code, "INVALID_PIER_TYPE")

    def test_error_code_registered(self):
        from src.midas_opt.contracts import ERROR_CODES
        self.assertIn("INVALID_PIER_TYPE", ERROR_CODES)


class TestMechanics(unittest.TestCase):
    def test_nested_paths(self):
        metrics = {
            key: MetricValue(value=float(i + 1), critical_stage=18, critical_section="GB-S07")
            for i, key in enumerate(REQUIRED_METRICS)
        }
        mechanics = mechanics_from_metrics(metrics)
        self.assertEqual(mechanics["guide_beam"]["combined_stress_max_abs_mpa"]["value"], 1.0)
        self.assertEqual(mechanics["guide_beam"]["shear_stress_max_abs_mpa"]["critical_stage"], 18)
        self.assertEqual(
            mechanics["main_girder"]["main_arch"]["combined_stress_max_abs_mpa"]["critical_section"],
            "GB-S07",
        )
        self.assertEqual(
            mechanics["main_girder"]["tie_beam"]["shear_stress_max_abs_mpa"]["value"], 6.0,
        )

    def test_round_trip(self):
        metrics = {
            key: MetricValue(value=float(i + 1), critical_stage=10 + i)
            for i, key in enumerate(REQUIRED_METRICS)
        }
        restored = metrics_from_mechanics(mechanics_from_metrics(metrics))
        self.assertEqual({k: v.value for k, v in restored.items()},
                         {k: v.value for k, v in metrics.items()})
        self.assertEqual(restored[REQUIRED_METRICS[0]].critical_stage, 10)
        self.assertIsNone(restored[REQUIRED_METRICS[0]].critical_section)

    def test_missing_metric_rejected(self):
        mechanics = mechanics_from_metrics({
            key: MetricValue(value=1.0) for key in REQUIRED_METRICS
        })
        mechanics["guide_beam"].pop("shear_stress_max_abs_mpa")
        with self.assertRaises(ExchangeError):
            metrics_from_mechanics(mechanics)


class TestResponse(unittest.TestCase):
    def _build(self, results: dict | None = None) -> tuple[dict, dict]:
        request = parse_analysis_request(_request())
        if results is None:
            results = {case.case_id: _result(Layout(piers=case.piers))
                       for case in request.cases}
        return build_analysis_response(request, results, created_at="2026-12-15T12:05:30+08:00"), results

    def test_all_success(self):
        response, _ = self._build()
        self.assertEqual(response["schema_version"], "1.1")
        self.assertEqual(response["message_type"], MESSAGE_RESPONSE)
        self.assertEqual(response["task_id"], TASK)
        self.assertEqual(response["project_id"], PROJECT)
        self.assertEqual(response["sender"], "A")
        self.assertEqual(response["receiver"], "B")
        self.assertEqual(response["status"], "completed")
        self.assertEqual(response["units"], {"stress": "MPa"})
        self.assertEqual(response["failed_case_ids"], [])
        self.assertIsNone(response["error"])
        self.assertEqual(len(response["results"]), 2)
        first = response["results"][0]
        self.assertEqual(first["case_id"], "G0012_I001")
        self.assertEqual(first["status"], "success")
        self.assertIsNone(first["error"])
        self.assertEqual(first["mechanics"]["guide_beam"]["combined_stress_max_abs_mpa"],
                         {"value": 1.0, "critical_stage": 10, "critical_section": "GB-S1"})
        self.assertEqual(first["analysis_info"]["stage_count"], 36)
        self.assertEqual(first["analysis_info"]["model_rebuild_success"], True)
        self.assertEqual(first["analysis_info"]["solver"], "MIDAS/Civil")
        self.assertEqual(first["analysis_info"]["runtime_seconds"], 43.2)

    def test_partial_completed(self):
        request = parse_analysis_request(_request())
        cases = {c.case_id: c for c in request.cases}
        results = {
            "G0012_I001": _result(Layout(piers=cases["G0012_I001"].piers)),
            "G0012_I002": _result(Layout(piers=cases["G0012_I002"].piers), Status.FEA_FAILED),
        }
        response = build_analysis_response(request, results)
        self.assertEqual(response["status"], "partial_completed")
        self.assertEqual(response["failed_case_ids"], ["G0012_I002"])
        failed = response["results"][1]
        self.assertEqual(failed["status"], "failed")
        self.assertIsNone(failed["mechanics"])
        self.assertEqual(failed["error"]["code"], "SOLVER_FAILED")
        self.assertIn("求解不收敛", failed["error"]["message"])
        self.assertFalse(failed["error"]["recoverable"])

    def test_all_failed(self):
        request = parse_analysis_request(_request())
        results = {c.case_id: _result(Layout(piers=c.piers), Status.TIMEOUT)
                   for c in request.cases}
        response = build_analysis_response(request, results)
        self.assertEqual(response["status"], "failed")
        self.assertEqual(response["failed_case_ids"], ["G0012_I001", "G0012_I002"])

    def test_missing_result_marked_failed(self):
        request = parse_analysis_request(_request())
        results = {request.cases[0].case_id: _result(Layout(piers=request.cases[0].piers))}
        response = build_analysis_response(request, results)
        self.assertEqual(response["status"], "partial_completed")
        self.assertEqual(response["failed_case_ids"], ["G0012_I002"])
        self.assertEqual(response["results"][1]["error"]["code"], "UNKNOWN_ERROR")

    def test_error_code_override(self):
        request = parse_analysis_request(_request())
        results = {c.case_id: EvalResult.failed(Layout(piers=c.piers).layout_id(),
                                                 Status.INVALID_GEOMETRY,
                                                 error_code="EMPTY_PIERS", reason="零支墩")
                   for c in request.cases}
        response = build_analysis_response(request, results)
        self.assertEqual(response["results"][0]["error"]["code"], "EMPTY_PIERS")

    def test_task_level_error(self):
        request = parse_analysis_request(_request())
        results = {c.case_id: _result(Layout(piers=c.piers)) for c in request.cases}
        response = build_analysis_response(
            request, results,
            error={"code": "INVALID_TASK_ID", "message": "任务编号已存在",
                   "detail": None, "recoverable": False},
        )
        self.assertEqual(response["status"], "failed")
        self.assertEqual(response["error"]["code"], "INVALID_TASK_ID")

    def test_parse_round_trip(self):
        response, _ = self._build()
        parsed = parse_analysis_response(response)
        self.assertEqual(parsed.task_id, TASK)
        self.assertEqual(parsed.status, "completed")
        self.assertEqual(parsed.failed_case_ids, ())
        self.assertEqual(len(parsed.results), 2)
        first = parsed.by_case_id()["G0012_I001"]
        self.assertEqual(first.status, "success")
        self.assertEqual(first.metrics[REQUIRED_METRICS[0]].value, 1.0)
        self.assertEqual(first.metrics[REQUIRED_METRICS[0]].critical_stage, 10)
        self.assertEqual(first.analysis_info["solver"], "MIDAS/Civil")

    def test_parse_failed_case(self):
        request = parse_analysis_request(_request())
        results = {c.case_id: EvalResult.failed(Layout(piers=c.piers).layout_id(),
                                                Status.MODEL_NOT_READY, reason="未连接")
                   for c in request.cases}
        response = build_analysis_response(request, results)
        parsed = parse_analysis_response(response)
        case = parsed.by_case_id()["G0012_I001"]
        self.assertEqual(case.status, "failed")
        self.assertIsNotNone(case.error)
        self.assertEqual(case.error["code"], "MODEL_REBUILD_FAILED")
        self.assertEqual(case.metrics, {})
        self.assertEqual(parsed.failed_case_ids, ("G0012_I001", "G0012_I002"))

    def test_results_by_case_id(self):
        response, _ = self._build()
        index = results_by_case_id(response)
        self.assertEqual(set(index), {"G0012_I001", "G0012_I002"})

    def test_wrong_message_type_rejected(self):
        response, _ = self._build()
        response["message_type"] = MESSAGE_REQUEST
        with self.assertRaises(ExchangeError):
            parse_analysis_response(response)

    def test_bad_status_rejected(self):
        response, _ = self._build()
        response["status"] = "ok"
        with self.assertRaises(ExchangeError):
            parse_analysis_response(response)

    def test_success_without_mechanics_rejected(self):
        response, _ = self._build()
        response["results"][0]["mechanics"] = None
        with self.assertRaises(ExchangeError):
            parse_analysis_response(response)

    def test_failed_with_mechanics_rejected(self):
        response, _ = self._build()
        response["results"][1]["status"] = "failed"
        response["results"][1]["error"] = {"code": "SOLVER_FAILED", "message": "x",
                                           "detail": None, "recoverable": False}
        with self.assertRaises(ExchangeError):
            parse_analysis_response(response)

    def test_missing_failed_case_ids_rejected(self):
        response, _ = self._build()
        response.pop("failed_case_ids")
        with self.assertRaises(ExchangeError):
            parse_analysis_response(response)

    def test_wrong_stress_unit_rejected(self):
        response, _ = self._build()
        response["units"]["stress"] = "kPa"
        with self.assertRaises(ExchangeError):
            parse_analysis_response(response)


class TestFiles(unittest.TestCase):
    def test_write_and_read_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_json(Path(tmp) / "a.json", {"x": "中文"})
            self.assertEqual(read_json(path), {"x": "中文"})
            self.assertFalse(list(Path(tmp).glob("*.tmp")))

    def test_file_names(self):
        self.assertEqual(request_filename("TASK-1"), "AnalysisRequest_TASK-1.json")
        self.assertEqual(response_filename("TASK-1"), "AnalysisResponse_TASK-1.json")

    def test_parse_from_path_and_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            request = _request()
            path = write_json(Path(tmp) / request_filename(TASK), request)
            self.assertEqual(parse_analysis_request(path).task_id, TASK)
            self.assertEqual(parse_analysis_request(path.read_text(encoding="utf-8")).task_id, TASK)
            self.assertEqual(parse_analysis_request(path.read_text(encoding="utf-8")).cases[0].case_id,
                             "G0012_I001")

    def test_bad_json_text(self):
        with self.assertRaises(ExchangeError) as ctx:
            parse_analysis_request("{not json")
        self.assertEqual(ctx.exception.code, "INVALID_JSON")


class TestEndToEnd(unittest.TestCase):
    def test_mock_round_trip(self):
        request = parse_analysis_request(_request())
        evaluator = MockEvaluator()
        results = {case.case_id: evaluator.evaluate(Layout(piers=case.piers))
                   for case in request.cases}
        response = build_analysis_response(request, results)
        text = json.dumps(response, ensure_ascii=False)
        parsed = parse_analysis_response(text)
        self.assertEqual(parsed.status, "completed")
        for item in parsed.results:
            self.assertEqual(set(item.metrics), set(REQUIRED_METRICS))
            for metric in item.metrics.values():
                self.assertGreater(metric.value, 0)
                self.assertIsInstance(metric.critical_stage, int)
                self.assertTrue(metric.critical_section)


if __name__ == "__main__":
    unittest.main()
