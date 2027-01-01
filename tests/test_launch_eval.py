# -*- coding: utf-8 -*-
"""M4 批量评价与 B 侧回填格式测试。"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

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
    ExchangeError,
    build_analysis_request,
    metric_trace_filename,
    parse_analysis_request,
    parse_analysis_response,
    progress_filename,
    response_filename,
)
from src.midas_opt.launch_eval import (  # noqa: E402
    _analysis_completion_probe,
    _analysis_progress_probe,
    LaunchEvalError,
    LaunchEvaluator,
    run_analysis_request,
)
from src.midas_opt.launch_geometry import LaunchModelError  # noqa: E402
from src.midas_opt.mapi_client import (  # noqa: E402
    ClientAbsent,
    MapiError,
    MapiProgressTimeout,
)
from src.midas_opt.mapi_model import MapiRawModel  # noqa: E402


STAGES = {
    "1": {"NAME": "拼主拱", "NO": 1},
    "2": {"NAME": "顶推1", "NO": 5},
    "3": {"NAME": "拆导梁", "NO": 9},
}
STAGE_NAMES = ("拼主拱", "顶推1", "拆导梁")
GROUPS = {
    "1": {"NAME": "导梁", "E_LIST": [11]},
    "2": {"NAME": "主拱", "E_LIST": [21]},
    "3": {"NAME": "系梁", "E_LIST": [31]},
}

HEAD = [
    "Index", "Elem", "Load", "Stage", "Step", "Part",
    "Axial", "Shear-y", "Shear-z",
    "Bend(+y)", "Bend(-y)", "Bend(+z)", "Bend(-z)",
    "Cb(min/max)", "Cb1(-y+z)", "Cb2(+y+z)", "Cb3(+y-z)", "Cb4(-y-z)",
]


def _beam_table(element: int, values: dict[str, tuple[float, float, float]]) -> dict:
    rows = []
    for index, (stage, (cb, shear_y, shear_z)) in enumerate(values.items(), 1):
        rows.append([
            str(index), str(element), "合计", stage, "001(最后)", "I",
            "900000", str(shear_y), str(shear_z),
            "800000", "800000", "800000", "800000",
            str(cb), "0", "0", "0", "0",
        ])
    rows.append([
        "99", str(element), "合计", "最小/最大", "001(最后)", "I",
        "999999", "999999", "999999",
        "999999", "999999", "999999", "999999",
        "999999", "999999", "999999", "999999", "999999",
    ])
    return {"BeamStress": {"HEAD": HEAD, "DATA": rows}}


TABLES = {
    (11,): _beam_table(11, {
        "拼主拱": (1000, 50, 0),
        "顶推1": (-2000, 0, -60),
        "拆导梁": (100, 10, 0),
    }),
    (21,): _beam_table(21, {
        "拼主拱": (1500, 0, 0),
        "顶推1": (200, 20, 0),
        "拆导梁": (1200, 0, 0),
    }),
    (31,): _beam_table(31, {
        "拼主拱": (1000, 0, 0),
        "顶推1": (500, 0, 70),
        "拆导梁": (3000, 0, 0),
    }),
}


class FakeAnalysisGateway:
    """Enough MAPI surface for M4 evaluator tests (M3 is patched)."""

    def __init__(
        self,
        *,
        tables: dict | None = None,
        analysis_payload=None,
        analyse_error: BaseException | None = None,
        table_error: BaseException | None = None,
    ) -> None:
        self.tables = copy.deepcopy(TABLES if tables is None else tables)
        self.analysis_payload = (
            {"message": "MIDAS CIVIL NX command complete"}
            if analysis_payload is None else analysis_payload
        )
        self.analyse_error = analyse_error
        self.table_error = table_error
        self.analyse_calls = 0
        self.analyse_timeout_s = None
        self.analyse_stall_timeout_s = None
        self.analyse_progress_probe = None
        self.analyse_completion_probe = None
        self.analyse_completion_settle_s = None
        self.table_calls: list[dict] = []
        self.opened: list[str] = []
        self.current = {
            "NODE": {}, "ELEM": {}, "GRUP": copy.deepcopy(GROUPS),
            "CONS": {}, "BNGR": {}, "STAG": copy.deepcopy(STAGES),
            "BMLD": {},
        }

    def get_db(self, code: str) -> dict:
        return {code: copy.deepcopy(self.current.get(code, {}))}

    def analyse(self, timeout=None, *, progress_probe=None, stall_timeout_s=None,
                completion_probe=None, completion_settle_s=0.0):
        self.analyse_calls += 1
        self.analyse_timeout_s = timeout
        self.analyse_progress_probe = progress_probe
        self.analyse_stall_timeout_s = stall_timeout_s
        self.analyse_completion_probe = completion_probe
        self.analyse_completion_settle_s = completion_settle_s
        if self.analyse_error is not None:
            raise self.analyse_error
        return self.analysis_payload

    def open_model(self, path: str):
        self.opened.append(str(path))
        return {"message": "MIDAS CIVIL NX command complete"}

    def post_table(self, argument: dict, *, timeout=None):
        self.table_calls.append(copy.deepcopy(argument))
        if self.table_error is not None:
            raise self.table_error
        keys = tuple(argument.get("NODE_ELEMS", {}).get("KEYS", []))
        return self.tables.get(keys, {})


class FlakyTableGateway(FakeAnalysisGateway):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.failed_once = False

    def post_table(self, argument: dict, *, timeout=None):
        if not self.failed_once:
            self.failed_once = True
            raise MapiError(
                "HTTP 400: [BeamStress] Cannot generate table data as there "
                "is no analysis result."
            )
        return super().post_table(argument, timeout=timeout)


def _request(case_ids: tuple[str, ...] = ("C1", "C2")):
    return parse_analysis_request(build_analysis_request(
        "TASK-M4",
        "PROJECT-M4",
        [
            {
                "case_id": case_id,
                "piers": [
                    {"x": 0.0, "y": -15.8},
                    {"x": 20.0, "y": 15.8},
                ],
            }
            for case_id in case_ids
        ],
    ))


def _trace_planning():
    return SimpleNamespace(
        launch_end=2.0,
        stages=(
            SimpleNamespace(name="顶推1", kind="after_up",
                            event_group_index=0),
        ),
        events=(
            SimpleNamespace(events=(
                SimpleNamespace(support_index=0, kind="up", distance=1.0),
            )),
        ),
    )


def _ok_result(request, case):
    return EvalResult(
        layout_id=request.layout_of(case).layout_id(),
        status=Status.OK,
        metrics={
            key: MetricValue(
                value=10.0, critical_stage=1, critical_section="E1"
            )
            for key in REQUIRED_METRICS
        },
        elapsed_s=1.25,
        stage_count=3,
        model_rebuild_success=True,
        solver="MIDAS Civil NX",
    )


def _failed_result(request, case):
    return EvalResult.failed(
        request.layout_of(case).layout_id(),
        Status.INVALID_GEOMETRY,
        elapsed_s=0.5,
        error_code="INVALID_COORDINATE",
        reason="模拟支墩越界",
    )


def _ok_with_trace(request, case):
    base = _ok_result(request, case)
    return EvalResult(
        layout_id=base.layout_id,
        status=base.status,
        metrics=base.metrics,
        elapsed_s=base.elapsed_s,
        stage_count=base.stage_count,
        model_rebuild_success=base.model_rebuild_success,
        solver=base.solver,
        metric_trace={
            "trace_version": "1.0",
            "task_id": request.task_id,
            "case_id": case.case_id,
            "status": "success",
            "units": {"distance": "m", "stress": "MPa"},
            "launch": {"launch_end": 2.0},
            "events": [],
            "envelope": {},
            "error": None,
        },
    )


class StubEvaluator:
    def __init__(self, outcomes: dict, *, preflight_error: BaseException | None = None):
        self.outcomes = outcomes
        self.preflight_error = preflight_error

    def preflight(self) -> None:
        if self.preflight_error is not None:
            raise self.preflight_error

    def evaluate_case(self, request, case):
        outcome = self.outcomes[case.case_id]
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(request, case)
        return outcome


class TestLaunchEvaluator(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls._base = Path(cls._tmp.name) / "base.mcb"
        cls._base.write_bytes(b"base model")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _evaluator(self, gateway: FakeAnalysisGateway) -> LaunchEvaluator:
        return LaunchEvaluator(
            gateway,
            self._base,
            save_models=False,
            run_dir=Path(self._tmp.name) / "run",
        )

    def test_default_analysis_timeout_is_progress_aware(self) -> None:
        evaluator = self._evaluator(FakeAnalysisGateway())
        self.assertEqual(evaluator.analysis_timeout_s, 14400.0)
        self.assertEqual(evaluator.analysis_stall_timeout_s, 1800.0)
        self.assertEqual(evaluator.analysis_completion_settle_s, 20.0)

    def test_progress_probe_detects_output_growth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp) / "case"
            case_dir.mkdir()
            model_path = case_dir / "model.mcb"
            model_path.write_bytes(b"model")
            probe = _analysis_progress_probe(model_path)
            self.assertEqual(probe(), ())
            output = case_dir / "model.OUT"
            output.write_bytes(b"a" * 10)
            first = probe()
            output.write_bytes(b"a" * 20)
            second = probe()

        self.assertNotEqual(first, second)
        self.assertTrue(second and second[0][0] == "model.OUT")
        self.assertEqual(second[0][1], 20)

    def test_completion_probe_requires_new_finished_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case_dir = Path(tmp) / "case"
            case_dir.mkdir()
            model_path = case_dir / "model.mcb"
            model_path.write_bytes(b"model")
            progress = _analysis_progress_probe(model_path)
            probe = _analysis_completion_probe(model_path, progress())

            output = case_dir / "model.OUT"
            output.write_text(
                "analysis finished\nTOTAL ELAPSED TIME ..... 36.70\n",
                encoding="utf-8",
            )
            self.assertFalse(probe())  # CA6 尚未生成
            ca6 = case_dir / "model.CA6"
            ca6.write_bytes(b"result")
            self.assertTrue(probe())

            stale = _analysis_completion_probe(model_path, progress())
            self.assertFalse(stale())  # 与请求前相同，可能是上一案残留
            output.write_text("analysis still running\n", encoding="utf-8")
            self.assertFalse(probe())  # 新一轮输出还没写完成标记

    def test_completion_probe_is_passed_to_analysis(self) -> None:
        gateway = FakeAnalysisGateway(
            analyse_error=MapiProgressTimeout("MIDAS 连续无输出")
        )
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            return_value=SimpleNamespace(stage_names=STAGE_NAMES),
        ):
            with self.assertRaises(MapiProgressTimeout):
                evaluator.evaluate_case(request, request.cases[0])
        self.assertTrue(callable(gateway.analyse_completion_probe))
        self.assertEqual(gateway.analyse_completion_settle_s, 20.0)

    def test_progress_timeout_propagates_to_batch(self) -> None:
        gateway = FakeAnalysisGateway(
            analyse_error=MapiProgressTimeout("MIDAS 连续无输出")
        )
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            return_value=SimpleNamespace(stage_names=STAGE_NAMES),
        ):
            with self.assertRaises(MapiProgressTimeout):
                evaluator.evaluate_case(request, request.cases[0])
        self.assertEqual(gateway.analyse_timeout_s, 14400.0)
        self.assertEqual(gateway.analyse_stall_timeout_s, 1800.0)
        self.assertTrue(callable(gateway.analyse_progress_probe))

    def test_success_extracts_all_stages_and_converts_to_mpa(self) -> None:
        gateway = FakeAnalysisGateway()
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            return_value=SimpleNamespace(stage_names=STAGE_NAMES),
        ):
            result = evaluator.evaluate_case(request, request.cases[0])

        self.assertTrue(result.ok)
        self.assertEqual(result.stage_count, 3)
        self.assertTrue(result.model_rebuild_success)
        self.assertEqual(result.solver, "MIDAS Civil NX")
        self.assertEqual(set(result.metrics), set(REQUIRED_METRICS))
        self.assertEqual(
            result.metrics["guide_beam.combined_stress_max_abs_mpa"].value, 2.0
        )
        self.assertEqual(
            result.metrics["guide_beam.combined_stress_max_abs_mpa"].critical_stage, 5
        )
        self.assertEqual(
            result.metrics["guide_beam.combined_stress_max_abs_mpa"].critical_section,
            "11",
        )
        self.assertEqual(
            result.metrics["guide_beam.shear_stress_max_abs_mpa"].value, 0.06
        )
        self.assertEqual(
            result.metrics["main_girder.main_arch.combined_stress_max_abs_mpa"].value,
            1.5,
        )
        self.assertEqual(
            result.metrics["main_girder.main_arch.combined_stress_max_abs_mpa"].critical_stage,
            1,
        )
        self.assertEqual(
            result.metrics["main_girder.tie_beam.combined_stress_max_abs_mpa"].value,
            3.0,
        )
        self.assertEqual(
            result.metrics["main_girder.tie_beam.combined_stress_max_abs_mpa"].critical_stage,
            9,
        )
        self.assertEqual(
            result.metrics["main_girder.tie_beam.shear_stress_max_abs_mpa"].value,
            0.07,
        )
        self.assertEqual(gateway.analyse_calls, 1)
        self.assertEqual(len(gateway.table_calls), 3)
        for argument in gateway.table_calls:
            self.assertEqual(argument["LOAD_CASE_NAMES"], ["合计(CS)"])
            self.assertTrue(argument["OPT_CS"])

    def test_case_uses_an_isolated_base_copy(self) -> None:
        gateway = FakeAnalysisGateway()
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            return_value=SimpleNamespace(stage_names=STAGE_NAMES),
        ) as rebuild:
            result = evaluator.evaluate_case(request, request.cases[0])

        self.assertTrue(result.ok)
        opened_base = Path(rebuild.call_args.args[1])
        self.assertNotEqual(opened_base.resolve(), self._base.resolve())
        self.assertEqual(opened_base.read_bytes(), self._base.read_bytes())
        self.assertEqual(self._base.read_bytes(), b"base model")

    def test_relative_run_dir_is_resolved_for_midas_file_open(self) -> None:
        evaluator = LaunchEvaluator(
            FakeAnalysisGateway(), self._base, run_dir="relative-run",
            save_models=False,
        )
        self.assertTrue(evaluator.run_dir.is_absolute())

    def test_waits_for_async_analysis_result(self) -> None:
        gateway = FlakyTableGateway()
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            return_value=SimpleNamespace(stage_names=STAGE_NAMES),
        ), patch("src.midas_opt.launch_eval.time.sleep"):
            result = evaluator.evaluate_case(request, request.cases[0])

        self.assertTrue(result.ok)
        self.assertTrue(gateway.failed_once)

    def test_invalid_geometry_becomes_failed_result(self) -> None:
        gateway = FakeAnalysisGateway()
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            side_effect=LaunchModelError("支墩超出范围", code="INVALID_COORDINATE"),
        ):
            result = evaluator.evaluate_case(request, request.cases[0])

        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "INVALID_COORDINATE")
        self.assertFalse(result.model_rebuild_success)
        self.assertEqual(result.metrics, {})
        self.assertEqual(gateway.analyse_calls, 0)

    def test_analysis_timeout_is_solver_failed(self) -> None:
        gateway = FakeAnalysisGateway(
            analyse_error=MapiError("ReadTimeout: request timed out")
        )
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            return_value=SimpleNamespace(stage_names=STAGE_NAMES),
        ):
            result = evaluator.evaluate_case(request, request.cases[0])

        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "SOLVER_FAILED")
        self.assertEqual(result.status, Status.TIMEOUT)
        self.assertTrue(result.model_rebuild_success)
        self.assertEqual(result.stage_count, 3)

    def test_missing_group_result_marks_extract_failure(self) -> None:
        tables = dict(TABLES)
        tables.pop((31,))
        gateway = FakeAnalysisGateway(tables=tables)
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            return_value=SimpleNamespace(stage_names=STAGE_NAMES),
        ):
            result = evaluator.evaluate_case(request, request.cases[0])

        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "RESULT_EXTRACT_FAILED")
        self.assertTrue(result.model_rebuild_success)
        self.assertEqual(result.metrics, {})

    def test_client_absent_is_not_swallowed(self) -> None:
        gateway = FakeAnalysisGateway()
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            side_effect=ClientAbsent("no client"),
        ):
            with self.assertRaises(ClientAbsent):
                evaluator.evaluate_case(request, request.cases[0])

    def test_success_case_carries_metric_trace(self) -> None:
        gateway = FakeAnalysisGateway()
        evaluator = self._evaluator(gateway)
        request = _request(("C1",))
        with patch(
            "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
            return_value=SimpleNamespace(
                stage_names=STAGE_NAMES, planning=_trace_planning()
            ),
        ):
            result = evaluator.evaluate_case(request, request.cases[0])

        self.assertTrue(result.ok)
        trace = result.metric_trace
        self.assertIsNotNone(trace)
        self.assertEqual(trace["trace_version"], "1.0")
        self.assertEqual(trace["case_id"], "C1")
        self.assertEqual(trace["launch"], {"launch_end": 2.0})
        self.assertEqual(len(trace["events"]), 1)
        event = trace["events"][0]
        self.assertEqual(event["pier_id"], "P01")
        self.assertEqual(event["pier_no"], 1)
        self.assertEqual(event["event"], "on")
        self.assertEqual(event["distance"], 1.0)
        self.assertEqual(event["stage_name"], "顶推1")
        self.assertEqual(event["metrics"]["guide_combined"], 2.0)
        self.assertEqual(event["metrics"]["arch_shear"], 0.02)
        self.assertEqual(event["metrics"]["tie_shear"], 0.07)
        self.assertEqual(trace["envelope"]["guide_combined"], 2.0)

    def test_reuses_saved_analysis_for_extraction(self) -> None:
        request = _request(("C1",))
        with tempfile.TemporaryDirectory() as directory:
            case_root = Path(directory) / "cases"
            first_gateway = FakeAnalysisGateway(
                table_error=MapiError(
                    "HTTP 404: {'error': {'message': 'Client Disconnected'}}"
                )
            )
            first = LaunchEvaluator(
                first_gateway,
                self._base,
                case_root=case_root,
                run_dir=Path(directory) / "worker_1",
            )
            rebuilt: list[Path] = []

            def rebuild(_gateway, _working_base, _piers, **kwargs):
                output = Path(kwargs["output_model"])
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(b"analyzed model")
                output.with_suffix(".CA6").write_bytes(b"analysis result")
                rebuilt.append(output)
                return SimpleNamespace(
                    stage_names=STAGE_NAMES, planning=_trace_planning()
                )

            with patch(
                "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
                side_effect=rebuild,
            ):
                failed = first.evaluate_case(request, request.cases[0])

            self.assertFalse(failed.ok)
            self.assertEqual(failed.error_code, "RESULT_EXTRACT_FAILED")
            marker_path = (
                case_root / request.task_id / request.cases[0].case_id
                / "analysis.json"
            )
            self.assertTrue(marker_path.is_file())

            second_gateway = FakeAnalysisGateway()
            second = LaunchEvaluator(
                second_gateway,
                self._base,
                case_root=case_root,
                run_dir=Path(directory) / "worker_2",
            )
            with patch(
                "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
                side_effect=AssertionError("不应重新构建或重新分析"),
            ):
                reused = second.evaluate_case(request, request.cases[0])

            self.assertTrue(reused.ok)
            self.assertEqual(second_gateway.analyse_calls, 0)
            self.assertEqual(len(second_gateway.opened), 1)
            self.assertTrue(second_gateway.opened[0].endswith("model.mcb"))
            self.assertEqual(
                reused.metrics["guide_beam.combined_stress_max_abs_mpa"].value,
                2.0,
            )
            self.assertTrue(reused.diagnostics.get("reused_analysis"))
            self.assertIsNotNone(reused.metric_trace)
            self.assertEqual(reused.metric_trace["events"][0]["event"], "on")

    def test_missing_ca6_falls_back_to_full_case(self) -> None:
        request = _request(("C1",))
        with tempfile.TemporaryDirectory() as directory:
            case_root = Path(directory) / "cases"
            probe = LaunchEvaluator(
                FakeAnalysisGateway(),
                self._base,
                case_root=case_root,
                run_dir=Path(directory) / "worker_1",
            )
            model_path = probe._case_model_path(
                request.task_id, request.cases[0].case_id
            )
            model_path.parent.mkdir(parents=True, exist_ok=True)
            model_path.write_bytes(b"analyzed model")
            model_path.with_suffix(".CA6").write_bytes(b"analysis result")
            probe._write_analysis_marker(
                request, request.cases[0], model_path,
                STAGE_NAMES, "MIDAS Civil NX",
            )
            model_path.with_suffix(".CA6").unlink()

            gateway = FakeAnalysisGateway()
            evaluator = LaunchEvaluator(
                gateway,
                self._base,
                case_root=case_root,
                run_dir=Path(directory) / "worker_2",
            )
            calls: list[Path] = []

            def rebuild(_gateway, _working_base, _piers, **kwargs):
                output = Path(kwargs["output_model"])
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(b"rebuilt model")
                output.with_suffix(".CA6").write_bytes(b"analysis result")
                calls.append(output)
                return SimpleNamespace(stage_names=STAGE_NAMES)

            with patch(
                "src.midas_opt.launch_eval.rebuild_launch_model_via_api",
                side_effect=rebuild,
            ):
                result = evaluator.evaluate_case(request, request.cases[0])

            self.assertTrue(result.ok)
            self.assertEqual(len(calls), 1)
            self.assertEqual(gateway.analyse_calls, 1)


class TestPreflight(unittest.TestCase):
    def test_rejects_missing_base_file(self) -> None:
        evaluator = LaunchEvaluator(
            FakeAnalysisGateway(), "missing.mcb", save_models=False
        )
        with self.assertRaises(LaunchEvalError) as ctx:
            evaluator.preflight()
        self.assertEqual(ctx.exception.code, "MODEL_REBUILD_FAILED")

    def test_rejects_missing_monitoring_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base.mcb"
            base.write_bytes(b"")
            raw = MapiRawModel(groups={
                "1": {"NAME": "导梁", "E_LIST": [11]},
                "2": {"NAME": "系梁", "E_LIST": [31]},
            })
            evaluator = LaunchEvaluator(
                FakeAnalysisGateway(), base, save_models=False
            )
            with patch(
                "src.midas_opt.launch_eval.read_api_model",
                return_value=(raw, None),
            ):
                with self.assertRaises(LaunchEvalError) as ctx:
                    evaluator.preflight()
        self.assertIn("主拱", str(ctx.exception))
        self.assertEqual(ctx.exception.code, "MODEL_REBUILD_FAILED")


class TestBatchFiles(unittest.TestCase):
    def test_all_success_writes_b_side_format(self) -> None:
        request = _request(("C1", "C2"))
        evaluator = StubEvaluator({"C1": _ok_result, "C2": _ok_result})
        with tempfile.TemporaryDirectory() as tmp:
            outcome = run_analysis_request(
                request, evaluator, exchange_dir=tmp
            )
            response_path = Path(tmp) / response_filename("TASK-M4")
            progress_path = Path(tmp) / progress_filename("TASK-M4")
            self.assertEqual(outcome.response_path, response_path)
            self.assertEqual(outcome.progress_path, progress_path)
            self.assertTrue(response_path.is_file())
            self.assertTrue(progress_path.is_file())

            raw = json.loads(response_path.read_text(encoding="utf-8"))
            progress = json.loads(progress_path.read_text(encoding="utf-8"))
            text = response_path.read_text(encoding="utf-8")

        self.assertEqual(raw["schema_version"], "1.1")
        self.assertEqual(raw["message_type"], "AnalysisResponse")
        self.assertEqual(raw["sender"], "A")
        self.assertEqual(raw["receiver"], "B")
        self.assertEqual(raw["task_id"], "TASK-M4")
        self.assertEqual(raw["project_id"], "PROJECT-M4")
        self.assertEqual(raw["status"], "completed")
        self.assertEqual(raw["units"]["stress"], "MPa")
        self.assertIsNone(raw["error"])
        self.assertEqual(raw["failed_case_ids"], [])
        self.assertEqual([item["case_id"] for item in raw["results"]], ["C1", "C2"])
        for item in raw["results"]:
            self.assertEqual(item["status"], "success")
            self.assertIsNone(item["error"])
            self.assertIsNotNone(item["mechanics"])
            self.assertEqual(
                set(parse_analysis_response(raw).by_case_id()),
                {"C1", "C2"},
            )
            info = item["analysis_info"]
            self.assertEqual(info["runtime_seconds"], 1.25)
            self.assertEqual(info["stage_count"], 3)
            self.assertTrue(info["model_rebuild_success"])
            self.assertEqual(info["solver"], "MIDAS Civil NX")
        for economic_key in ("cost", "price", "steel_weight"):
            self.assertNotIn(economic_key, text)

        self.assertEqual(progress["task_id"], "TASK-M4")
        self.assertIn("updated_at", progress)
        self.assertEqual(
            [(item["case_id"], item["status"]) for item in progress["cases"]],
            [("C1", "success"), ("C2", "success")],
        )
        for item in progress["cases"]:
            self.assertIsInstance(item["elapsed_s"], (int, float))

    def test_completed_task_removes_only_ca6_scratch(self) -> None:
        request = _request(("C1", "C2"))
        evaluator = StubEvaluator({"C1": _ok_result, "C2": _ok_result})
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp) / "run"
            evaluator.run_dir = run_root
            task_root = run_root / request.task_id
            for case in request.cases:
                case_dir = task_root / case.case_id
                case_dir.mkdir(parents=True)
                (case_dir / "model.CA6").write_bytes(b"scratch" * 512)
                (case_dir / "model.mcb").write_bytes(b"model")
                (case_dir / "model.OUT").write_text("solver output", encoding="utf-8")
                (case_dir / "analysis.json").write_text("{}", encoding="utf-8")
            other_case = task_root / "KEEP" / "model.CA6"
            other_case.parent.mkdir(parents=True)
            other_case.write_bytes(b"not requested")

            outcome = run_analysis_request(
                request, evaluator, exchange_dir=tmp
            )
            self.assertEqual(outcome.response["status"], "completed")
            self.assertTrue(outcome.response_path.is_file())
            for case in request.cases:
                case_dir = task_root / case.case_id
                self.assertFalse((case_dir / "model.CA6").exists())
                self.assertTrue((case_dir / "model.mcb").is_file())
                self.assertTrue((case_dir / "model.OUT").is_file())
                self.assertTrue((case_dir / "analysis.json").is_file())
            self.assertTrue(other_case.is_file())

    def test_partial_failure_terminal_response_still_removes_ca6(self) -> None:
        request = _request(("C1", "C2"))
        evaluator = StubEvaluator({
            "C1": _ok_result, "C2": _failed_result,
        })
        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp) / "run"
            evaluator.run_dir = run_root
            scratches = []
            for case in request.cases:
                case_dir = run_root / request.task_id / case.case_id
                case_dir.mkdir(parents=True)
                scratch = case_dir / "model.CA6"
                scratch.write_bytes(b"scratch")
                scratches.append(scratch)

            outcome = run_analysis_request(
                request, evaluator, exchange_dir=tmp
            )
            remaining = [scratch.exists() for scratch in scratches]

        self.assertEqual(outcome.response["status"], "partial_completed")
        self.assertFalse(any(remaining))

    def test_scratch_cleanup_failure_does_not_block_final_response(self) -> None:
        request = _request(("C1",))
        evaluator = StubEvaluator({"C1": _ok_result})
        original_unlink = Path.unlink

        def deny_ca6_unlink(path: Path, *args, **kwargs):
            if path.name == "model.CA6":
                raise PermissionError("scratch is still locked")
            return original_unlink(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            run_root = Path(tmp) / "run"
            evaluator.run_dir = run_root
            case_dir = run_root / request.task_id / "C1"
            case_dir.mkdir(parents=True)
            scratch = case_dir / "model.CA6"
            scratch.write_bytes(b"locked")
            with patch.object(Path, "unlink", deny_ca6_unlink):
                outcome = run_analysis_request(
                    request, evaluator, exchange_dir=tmp
                )
            self.assertEqual(outcome.response["status"], "completed")
            self.assertTrue(outcome.response_path.is_file())
            self.assertTrue(scratch.is_file())

    def test_partial_failure_keeps_all_cases(self) -> None:
        request = _request(("C1", "C2"))
        evaluator = StubEvaluator({"C1": _ok_result, "C2": _failed_result})
        with tempfile.TemporaryDirectory() as tmp:
            outcome = run_analysis_request(request, evaluator, exchange_dir=tmp)
            raw = outcome.response
            progress = json.loads(
                outcome.progress_path.read_text(encoding="utf-8")
            )

        self.assertEqual(raw["status"], "partial_completed")
        self.assertEqual(raw["failed_case_ids"], ["C2"])
        by_id = {item["case_id"]: item for item in raw["results"]}
        self.assertEqual(set(by_id), {"C1", "C2"})
        failure = by_id["C2"]
        self.assertEqual(failure["status"], "failed")
        self.assertIsNone(failure["mechanics"])
        self.assertEqual(failure["error"]["code"], "INVALID_COORDINATE")
        self.assertEqual(progress["cases"][1]["status"], "failed")

    def test_preflight_client_absent_writes_task_error(self) -> None:
        request = _request(("C1", "C2"))
        evaluator = StubEvaluator({}, preflight_error=ClientAbsent("no client"))
        with tempfile.TemporaryDirectory() as tmp:
            outcome = run_analysis_request(request, evaluator, exchange_dir=tmp)
            raw = outcome.response
            progress = json.loads(
                outcome.progress_path.read_text(encoding="utf-8")
            )

        self.assertEqual(raw["status"], "failed")
        self.assertEqual(raw["error"]["code"], "MODEL_REBUILD_FAILED")
        self.assertEqual(raw["failed_case_ids"], ["C1", "C2"])
        self.assertEqual(len(raw["results"]), 2)
        for item in raw["results"]:
            self.assertEqual(item["status"], "failed")
            self.assertIsNone(item["mechanics"])
            self.assertEqual(item["error"]["code"], "MODEL_REBUILD_FAILED")
        self.assertEqual([item["status"] for item in progress["cases"]],
                         ["failed", "failed"])

    def test_mid_run_client_absent_stops_and_reports_remaining(self) -> None:
        request = _request(("C1", "C2", "C3"))
        evaluator = StubEvaluator({
            "C1": _ok_result,
            "C2": ClientAbsent("connection lost"),
            "C3": _ok_result,
        })
        with tempfile.TemporaryDirectory() as tmp:
            outcome = run_analysis_request(request, evaluator, exchange_dir=tmp)
            raw = outcome.response
            progress = json.loads(
                outcome.progress_path.read_text(encoding="utf-8")
            )

        self.assertEqual(raw["status"], "failed")
        self.assertEqual(raw["error"]["code"], "MODEL_REBUILD_FAILED")
        self.assertEqual(raw["failed_case_ids"], ["C2", "C3"])
        by_id = {item["case_id"]: item for item in raw["results"]}
        self.assertEqual(by_id["C1"]["status"], "success")
        self.assertEqual(by_id["C2"]["status"], "failed")
        self.assertEqual(by_id["C3"]["status"], "failed")
        self.assertEqual([item["status"] for item in progress["cases"]],
                         ["success", "failed", "failed"])

    def test_no_progress_abort_stops_serial_task_as_solver_failure(self) -> None:
        request = _request(("C1", "C2"))
        evaluator = StubEvaluator({
            "C1": MapiProgressTimeout(
                "MAPI 等待中止：连续 1800 秒未见 MIDAS 输出变化，判定无进展"
            ),
            "C2": _ok_result,
        })
        with tempfile.TemporaryDirectory() as tmp:
            outcome = run_analysis_request(
                request, evaluator, exchange_dir=tmp
            )

        self.assertEqual(outcome.response["status"], "failed")
        self.assertEqual(outcome.response["error"]["code"], "SOLVER_FAILED")
        self.assertIn("判定无进展", outcome.response["error"]["message"])
        self.assertEqual(
            outcome.response["failed_case_ids"], ["C1", "C2"]
        )
        self.assertTrue(
            all(not result.ok for result in outcome.results.values())
        )

    def test_final_response_is_never_overwritten(self) -> None:
        request = _request(("C1",))
        evaluator = StubEvaluator({"C1": _ok_result})
        with tempfile.TemporaryDirectory() as tmp:
            final = Path(tmp) / response_filename("TASK-M4")
            final.write_text("sentinel", encoding="utf-8")
            with self.assertRaises(LaunchEvalError) as ctx:
                run_analysis_request(request, evaluator, exchange_dir=tmp)
            self.assertEqual(ctx.exception.code, "FINAL_RESPONSE_EXISTS")
            self.assertEqual(final.read_text(encoding="utf-8"), "sentinel")
            self.assertFalse(
                (Path(tmp) / progress_filename("TASK-M4")).exists()
            )

    def test_metric_trace_written_per_success_case(self) -> None:
        request = _request(("C1", "C2"))

        evaluator = StubEvaluator({
            "C1": _ok_with_trace, "C2": _failed_result,
        })
        with tempfile.TemporaryDirectory() as tmp:
            trace_path = Path(tmp) / metric_trace_filename("TASK-M4")
            trace_path.write_text("stale line\n", encoding="utf-8")
            run_analysis_request(request, evaluator, exchange_dir=tmp)
            lines = trace_path.read_text(encoding="utf-8").splitlines()

        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["case_id"], "C1")

    def test_metric_trace_write_failure_does_not_break_response(self) -> None:
        request = _request(("C1",))
        evaluator = StubEvaluator({"C1": _ok_with_trace})
        with tempfile.TemporaryDirectory() as tmp:
            with patch(
                "src.midas_opt.launch_eval.append_trace_line",
                side_effect=OSError("disk full"),
            ):
                outcome = run_analysis_request(
                    request, evaluator, exchange_dir=tmp
                )
            response_path = Path(tmp) / response_filename("TASK-M4")
            self.assertTrue(response_path.is_file())
            self.assertEqual(outcome.response["status"], "completed")

    def test_invalid_request_is_not_written(self) -> None:
        request = _request(("C1",))
        evaluator = StubEvaluator({"C1": _ok_result})
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ExchangeError):
                run_analysis_request(
                    {"schema_version": "1.1", "message_type": "AnalysisRequest"},
                    evaluator,
                    exchange_dir=tmp,
                )
            self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
