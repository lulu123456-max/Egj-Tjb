# -*- coding: utf-8 -*-
"""多 MIDAS 实例并行 M4 批处理的离线测试。"""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt import launch_parallel  # noqa: E402
from src.midas_opt.config import MapiConfig  # noqa: E402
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
    parse_analysis_response,
    progress_filename,
    response_filename,
)
from src.midas_opt.launch_eval import LaunchEvalError  # noqa: E402
from src.midas_opt.launch_parallel import (  # noqa: E402
    WorkerSet,
    WorkerRecoveryRequired,
    launch_dedicated_evaluators,
    run_parallel_analysis_request,
    run_request_with_dedicated_workers,
)
from src.midas_opt.launch_state import (  # noqa: E402
    TaskCheckpoint,
    TaskLock,
    base_model_fingerprint,
    request_fingerprint,
    safe_component,
)
from src.midas_opt.mapi_client import (  # noqa: E402
    ClientAbsent,
    MapiProgressTimeout,
)


def _request(case_ids: tuple[str, ...], task_id: str = "TASK-PARALLEL-TEST"):
    return parse_analysis_request(build_analysis_request(
        task_id,
        "PROJECT-PARALLEL-TEST",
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


def _ok_result(request, case) -> EvalResult:
    return EvalResult(
        layout_id=request.layout_of(case).layout_id(),
        status=Status.OK,
        metrics={
            key: MetricValue(value=10.0, critical_stage=1, critical_section="E1")
            for key in REQUIRED_METRICS
        },
        elapsed_s=0.01,
        stage_count=3,
        model_rebuild_success=True,
        solver="MIDAS Civil NX",
    )


def _ok_result_with_trace(request, case) -> EvalResult:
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


def _base_file(directory: str) -> tuple[Path, Path]:
    base = Path(directory) / "base.mcb"
    base.write_bytes(b"base model")
    return base, Path(directory) / "run"


class RecordingEvaluator:
    def __init__(
        self, name: str, *, fail_once=(), fail_always=(),
        fail_result_once=(), delay: float = 0.0,
        barrier: threading.Barrier | None = None,
    ):
        self.name = name
        self.fail_once = set(fail_once)
        self.fail_always = set(fail_always)
        self.fail_result_once = set(fail_result_once)
        self.delay = delay
        self.barrier = barrier
        self._barrier_waited = False
        self.seen: list[str] = []
        self._lock = threading.Lock()

    def evaluate_case(self, request, case):
        with self._lock:
            self.seen.append(case.case_id)
            if case.case_id in self.fail_always:
                raise RuntimeError(f"{self.name} failed {case.case_id}")
            if case.case_id in self.fail_once:
                self.fail_once.remove(case.case_id)
                raise RuntimeError(f"{self.name} transient {case.case_id}")
            fail_result = case.case_id in self.fail_result_once
            if fail_result:
                self.fail_result_once.remove(case.case_id)
        if self.delay:
            time.sleep(self.delay)
        if self.barrier is not None:
            with self._lock:
                wait = not self._barrier_waited
                self._barrier_waited = True
            if wait:
                self.barrier.wait(timeout=5)
        if fail_result:
            return EvalResult.failed(
                request.layout_of(case).layout_id(),
                Status.FEA_FAILED,
                elapsed_s=0.01,
                error_code="UNKNOWN_ERROR",
                reason="recoverable test failure",
                recoverable=True,
            )
        return _ok_result(request, case)


class _FakeSession:
    def __init__(self) -> None:
        self.launch_calls = 0
        self.shutdown_calls = 0

    def launch_dedicated(self):
        self.launch_calls += 1
        return MapiConfig(key="new-key")

    def shutdown(self) -> None:
        self.shutdown_calls += 1


class _ConnectionDroppingEvaluator(RecordingEvaluator):
    """第一次处理 case 时模拟 MAPI 客户端掉线。"""

    def __init__(self, name: str, *, as_result: bool = False):
        super().__init__(name)
        self.as_result = as_result
        self.dropped = False

    def evaluate_case(self, request, case):
        if not self.dropped:
            self.dropped = True
            with self._lock:
                self.seen.append(case.case_id)
            if self.as_result:
                return EvalResult.failed(
                    request.layout_of(case).layout_id(),
                    Status.FEA_FAILED,
                    error_code="RESULT_EXTRACT_FAILED",
                    reason="HTTP 404: {'error': {'message': 'Client Disconnected'}}",
                    recoverable=True,
                )
            raise ClientAbsent("云端没有连上的 MIDAS 客户端")
        return super().evaluate_case(request, case)


class TestParallelRequest(unittest.TestCase):
    def test_distributes_cases_and_writes_expected_files(self):
        request = _request(("C1", "C2", "C3", "C4", "C5", "C6"))
        barrier = threading.Barrier(2)
        evaluators = (
            RecordingEvaluator("A", delay=0.02, barrier=barrier),
            RecordingEvaluator("B", delay=0.02, barrier=barrier),
        )
        progress: list[tuple[int, int, EvalResult]] = []
        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request, evaluators, exchange_dir=directory,
                on_progress=lambda index, total, result: progress.append(
                    (index, total, result)
                ),
            )
            response_path = Path(directory) / response_filename(request.task_id)
            progress_path = Path(directory) / progress_filename(request.task_id)
            raw = json.loads(response_path.read_text(encoding="utf-8"))
            sidecar = json.loads(progress_path.read_text(encoding="utf-8"))

        self.assertEqual(set(outcome.results), {case.case_id for case in request.cases})
        self.assertEqual(
            [item["case_id"] for item in raw["results"]],
            [case.case_id for case in request.cases],
        )
        self.assertEqual([item["status"] for item in sidecar["cases"]], ["success"] * 6)
        self.assertEqual(len(progress), 6)
        self.assertEqual(
            sorted(case_id for evaluator in evaluators for case_id in evaluator.seen),
            [f"C{index}" for index in range(1, 7)],
        )
        self.assertTrue(all(evaluator.seen for evaluator in evaluators))
        parse_analysis_response(raw)

    def test_terminal_run_removes_saved_case_ca6_scratch(self):
        request = _request(("C1", "C2"))
        evaluator = RecordingEvaluator("A")
        with tempfile.TemporaryDirectory() as directory:
            case_root = Path(directory) / "cases"
            evaluator.case_root = case_root
            task_root = case_root / request.task_id
            pairs = []
            for case in request.cases:
                case_dir = task_root / case.case_id
                case_dir.mkdir(parents=True)
                scratch = case_dir / "model.CA6"
                scratch.write_bytes(b"scratch")
                model = case_dir / "model.mcb"
                model.write_bytes(b"model")
                pairs.append((scratch, model))

            outcome = run_parallel_analysis_request(
                request, (evaluator,), exchange_dir=directory,
            )
            remaining = [
                (scratch.exists(), model.is_file()) for scratch, model in pairs
            ]
            response_exists = outcome.response_path.is_file()

        self.assertTrue(response_exists)
        self.assertTrue(all(not scratch for scratch, _model in remaining))
        self.assertTrue(all(model for _scratch, model in remaining))

    def test_retries_transient_case_exception_without_duplicate(self):
        request = _request(("C1", "C2"))
        evaluator = RecordingEvaluator("A", fail_once={"C1"})
        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request, (evaluator,), exchange_dir=directory, case_attempts=2,
            )
        self.assertEqual(evaluator.seen.count("C1"), 2)
        self.assertEqual(evaluator.seen.count("C2"), 1)
        self.assertTrue(all(result.ok for result in outcome.results.values()))
        self.assertEqual(len(outcome.response["results"]), 2)

    def test_case_failure_does_not_stop_other_cases(self):
        request = _request(("C1", "C2", "C3"))
        evaluator = RecordingEvaluator("A", fail_always={"C2"})
        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request, (evaluator,), exchange_dir=directory, case_attempts=2,
            )
        self.assertFalse(outcome.results["C2"].ok)
        self.assertTrue(outcome.results["C1"].ok)
        self.assertTrue(outcome.results["C3"].ok)
        self.assertEqual(outcome.response["status"], "partial_completed")
        self.assertEqual(outcome.response["failed_case_ids"], ["C2"])

    def test_retries_recoverable_failed_result(self):
        request = _request(("C1",))
        evaluator = RecordingEvaluator("A", fail_result_once={"C1"})
        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request, (evaluator,), exchange_dir=directory, case_attempts=2,
            )
        self.assertEqual(evaluator.seen.count("C1"), 2)
        self.assertTrue(outcome.results["C1"].ok)

    def test_worker_client_loss_restarts_and_requeues_case(self):
        request = _request(("C1", "C2"))
        failed = _ConnectionDroppingEvaluator("A")
        replacement = RecordingEvaluator("B")
        replacements = []

        def replacer(index, evaluator):
            replacements.append((index, evaluator))
            return replacement

        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request,
                (failed,),
                exchange_dir=directory,
                case_attempts=1,
                worker_replacer=replacer,
                worker_restarts=1,
            )

        self.assertEqual(replacements, [(1, failed)])
        self.assertEqual(failed.seen, ["C1"])
        self.assertEqual(replacement.seen, ["C1", "C2"])

    def test_worker_no_progress_restarts_and_requeues_case(self):
        class StalledEvaluator(RecordingEvaluator):
            def __init__(self):
                super().__init__("STALLED")
                self.stalled = False

            def evaluate_case(self, request, case):
                if not self.stalled:
                    self.stalled = True
                    with self._lock:
                        self.seen.append(case.case_id)
                    raise MapiProgressTimeout(
                        "MAPI 等待中止：连续 1800 秒未见 MIDAS 输出变化"
                    )
                return super().evaluate_case(request, case)

        request = _request(("C1",))
        stalled = StalledEvaluator()
        replacement = RecordingEvaluator("B")
        replacements: list[int] = []
        logs: list[str] = []

        def replacer(index, _evaluator):
            replacements.append(index)
            return replacement

        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request, (stalled,), exchange_dir=directory,
                worker_replacer=replacer, case_attempts=1, log=logs.append,
            )
            response_exists = outcome.response_path.is_file()

        self.assertEqual(replacements, [1])
        self.assertEqual(stalled.seen, ["C1"])
        self.assertEqual(replacement.seen, ["C1"])
        self.assertTrue(response_exists)
        self.assertTrue(all(result.ok for result in outcome.results.values()))
        self.assertTrue(
            any("长时间没有输出进展" in message for message in logs), logs
        )

    def test_no_progress_without_replacer_is_not_retried_on_same_worker(self):
        class StalledEvaluator:
            def __init__(self):
                self.calls = 0

            def evaluate_case(self, _request, _case):
                self.calls += 1
                raise MapiProgressTimeout("MAPI 等待中止：判定无进展")

        evaluator = StalledEvaluator()
        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                _request(("C1",)), (evaluator,), exchange_dir=directory,
                case_attempts=2,
            )

        self.assertEqual(evaluator.calls, 1)
        self.assertFalse(outcome.results["C1"].ok)
        self.assertEqual(outcome.results["C1"].error_code, "SOLVER_FAILED")

    def test_worker_result_disconnect_restarts_and_requeues_case(self):
        request = _request(("C1", "C2"))
        failed = _ConnectionDroppingEvaluator("A", as_result=True)
        replacement = RecordingEvaluator("B")
        replacements = []

        def replacer(index, evaluator):
            replacements.append((index, evaluator))
            return replacement

        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request,
                (failed,),
                exchange_dir=directory,
                case_attempts=1,
                worker_replacer=replacer,
                worker_restarts=1,
            )

        self.assertEqual(replacements, [(1, failed)])
        self.assertEqual(replacement.seen, ["C1", "C2"])
        self.assertTrue(all(result.ok for result in outcome.results.values()))

    def test_failed_replacement_retires_worker_and_peer_finishes_cases(self):
        request = _request(("C1", "C2"))
        failed = _ConnectionDroppingEvaluator("A")
        peer = RecordingEvaluator("B")
        replacements = []

        def replacer(index, evaluator):
            replacements.append((index, evaluator))
            return None

        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request,
                (failed, peer),
                exchange_dir=directory,
                case_attempts=1,
                worker_replacer=replacer,
                worker_restarts=1,
            )

        self.assertEqual(len(replacements), 1)
        self.assertTrue(all(result.ok for result in outcome.results.values()))

    def test_unfinished_cases_are_resumable_when_all_workers_exit(self):
        request = _request(("C1", "C2"))
        failed = _ConnectionDroppingEvaluator("A")
        replacements = []

        def replacer(index, evaluator):
            replacements.append((index, evaluator))
            return None

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(WorkerRecoveryRequired) as ctx:
                run_parallel_analysis_request(
                    request,
                    (failed,),
                    exchange_dir=directory,
                    case_attempts=1,
                    worker_replacer=replacer,
                    worker_restarts=1,
                )
            progress = json.loads(
                (Path(directory) / progress_filename(request.task_id)).read_text(
                    encoding="utf-8"
                )
            )
            response_exists = (
                Path(directory) / response_filename(request.task_id)
            ).exists()

        self.assertEqual(len(replacements), 1)
        self.assertEqual(ctx.exception.pending_case_ids, ("C1", "C2"))
        self.assertEqual(
            [item["status"] for item in progress["cases"]],
            ["queued", "queued"],
        )
        self.assertFalse(response_exists)

    def test_existing_final_response_is_not_overwritten(self):
        request = _request(("C1",))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / response_filename(request.task_id)
            path.write_text("{}", encoding="utf-8")
            with self.assertRaises(LaunchEvalError) as ctx:
                run_parallel_analysis_request(
                    request, (RecordingEvaluator("A"),), exchange_dir=directory
                )
            self.assertEqual(ctx.exception.code, "FINAL_RESPONSE_EXISTS")

    def test_preloaded_results_are_not_recomputed(self):
        request = _request(("C1", "C2"))
        evaluator = RecordingEvaluator("A")
        initial = {"C1": _ok_result(request, request.cases[0])}
        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request,
                (evaluator,),
                exchange_dir=directory,
                initial_results=initial,
            )
            progress = json.loads(
                (Path(directory) / progress_filename(request.task_id)).read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(evaluator.seen, ["C2"])
        self.assertEqual([item["status"] for item in progress["cases"]],
                         ["success", "success"])
        self.assertTrue(all(result.ok for result in outcome.results.values()))

    def test_result_recorder_receives_final_results(self):
        request = _request(("C1", "C2"))
        evaluator = RecordingEvaluator("A")
        recorded = {}

        def record(case_id, result):
            recorded[case_id] = result

        with tempfile.TemporaryDirectory() as directory:
            outcome = run_parallel_analysis_request(
                request,
                (evaluator,),
                exchange_dir=directory,
                result_recorder=record,
            )

        self.assertEqual(set(recorded), {"C1", "C2"})
        self.assertTrue(all(result.ok for result in recorded.values()))
        self.assertEqual(outcome.results["C1"].layout_id, recorded["C1"].layout_id)


class TestWorkerLaunch(unittest.TestCase):
    def test_preflight_failure_retries_and_keeps_healthy_worker(self):
        sessions: list[_FakeSession] = []

        def factory():
            session = _FakeSession()
            sessions.append(session)
            return session

        healthy = Mock()
        healthy.preflight = Mock()
        with patch.object(
            launch_parallel,
            "_new_evaluator",
            side_effect=[
                RuntimeError("preflight failed"),
                RuntimeError("preflight failed"),
                healthy,
            ],
        ), patch.object(launch_parallel.time, "sleep"):
            workers = launch_dedicated_evaluators(
                2, "bridge.mcb", profile=object(), session_factory=factory,
                start_attempts=2,
            )

        self.assertEqual(len(workers.evaluators), 1)
        self.assertEqual(len(workers.sessions), 1)
        self.assertEqual(len(workers.failures), 1)
        self.assertEqual([session.shutdown_calls for session in sessions], [1, 1, 0])
        workers.close()
        self.assertEqual(sessions[-1].shutdown_calls, 1)

    def test_transient_preflight_failure_retries_on_same_session(self):
        sessions: list[_FakeSession] = []

        def factory():
            session = _FakeSession()
            sessions.append(session)
            return session

        evaluator = Mock()
        evaluator.preflight = Mock(side_effect=[RuntimeError("project not opened"), None])
        with patch.object(
            launch_parallel, "_new_evaluator", return_value=evaluator
        ), patch.object(launch_parallel.time, "sleep"):
            workers = launch_dedicated_evaluators(
                1, "bridge.mcb", profile=object(), session_factory=factory,
                start_attempts=1,
            )
        self.assertEqual(evaluator.preflight.call_count, 2)
        self.assertEqual(len(sessions), 1)
        self.assertEqual(len(workers.sessions), 1)
        workers.close()
        self.assertEqual(sessions[0].shutdown_calls, 1)

    def test_workers_have_isolated_model_directories(self):
        run_dirs: list[Path] = []

        def new_evaluator(config, base_model, profile, *, run_dir, **kwargs):
            run_dirs.append(Path(run_dir))
            evaluator = Mock()
            evaluator.preflight = Mock()
            return evaluator

        with patch.object(
            launch_parallel, "_new_evaluator", side_effect=new_evaluator
        ), patch.object(launch_parallel.time, "sleep"):
            workers = launch_dedicated_evaluators(
                2, "bridge.mcb", profile=object(),
                run_dir="isolated-run", session_factory=_FakeSession,
            )
        try:
            self.assertEqual(len(run_dirs), 2)
            self.assertNotEqual(run_dirs[0], run_dirs[1])
            self.assertEqual(
                [path.name for path in run_dirs], ["worker_1", "worker_2"]
            )
        finally:
            workers.close()

    def test_worker_mapi_events_reach_batch_log_with_instance_prefix(self):
        captured: dict[str, object] = {}
        logs: list[str] = []

        def new_evaluator(*_args, **kwargs):
            captured.update(kwargs)
            evaluator = Mock()
            evaluator.preflight = Mock()
            return evaluator

        with patch.object(
            launch_parallel, "_new_evaluator", side_effect=new_evaluator
        ), patch.object(launch_parallel.time, "sleep"), patch.object(
            launch_parallel, "log_event"
        ):
            workers = launch_dedicated_evaluators(
                1, "bridge.mcb", profile=object(),
                session_factory=_FakeSession, log=logs.append,
            )
        try:
            self.assertEqual(captured["analysis_timeout_s"], 14400.0)
            self.assertEqual(captured["analysis_stall_timeout_s"], 1800.0)
            callback = captured["event_log"]
            self.assertTrue(callable(callback))
            callback("MAPI 等待中：测试")
            self.assertIn("[实例1] MAPI 等待中：测试", logs)
        finally:
            workers.close()

    def test_all_instance_launches_fail_returns_no_evaluators(self):
        class BrokenSession(_FakeSession):
            def launch_dedicated(self):
                raise RuntimeError("license busy")

        workers = launch_dedicated_evaluators(
            2, "bridge.mcb", profile=object(),
            session_factory=BrokenSession, start_attempts=2,
        )
        self.assertEqual(workers.evaluators, ())
        self.assertEqual(workers.sessions, ())
        self.assertEqual(len(workers.failures), 2)


class TestHighLevelRunner(unittest.TestCase):
    def test_starts_requested_workers_and_closes_them(self):
        request = _request(("C1", "C2"))
        session = Mock()
        evaluator = RecordingEvaluator("A")
        workers = WorkerSet(evaluators=(evaluator,), sessions=(session,))
        sentinel = object()
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            with patch.object(
                launch_parallel, "launch_dedicated_evaluators", return_value=workers
            ) as launch, patch.object(
                launch_parallel, "run_parallel_analysis_request", return_value=sentinel
            ) as run:
                outcome = run_request_with_dedicated_workers(
                    request, base, workers=2, exchange_dir=directory,
                    run_dir=run_dir,
                )

        self.assertIs(outcome, sentinel)
        launch.assert_called_once()
        run.assert_called_once()
        session.shutdown.assert_called_once()

    def test_completed_run_closes_workers_before_removing_ca6(self):
        request = _request(("C1", "C2"))
        evaluator = RecordingEvaluator("A")
        events: list[str] = []
        session = Mock()
        session.shutdown.side_effect = lambda: events.append("shutdown")
        workers = WorkerSet(evaluators=(evaluator,), sessions=(session,))
        original_cleanup = launch_parallel._cleanup_task_scratch

        def record_cleanup(*args, **kwargs):
            events.append("cleanup")
            return original_cleanup(*args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            task_root = (
                run_dir / "m4_state" / "cases" / request.task_id
            )
            pairs = []
            for case in request.cases:
                case_dir = task_root / case.case_id
                case_dir.mkdir(parents=True)
                scratch = case_dir / "model.CA6"
                scratch.write_bytes(b"scratch")
                model = case_dir / "model.mcb"
                model.write_bytes(b"model")
                pairs.append((scratch, model))
            with patch.object(
                launch_parallel,
                "launch_dedicated_evaluators",
                return_value=workers,
            ), patch.object(
                launch_parallel,
                "_cleanup_task_scratch",
                side_effect=record_cleanup,
            ) as cleanup:
                outcome = run_request_with_dedicated_workers(
                    request, base, workers=1, exchange_dir=directory,
                    run_dir=run_dir,
                )
            remaining = [
                (scratch.exists(), model.is_file()) for scratch, model in pairs
            ]
            response_exists = outcome.response_path.is_file()

        self.assertTrue(response_exists)
        self.assertEqual(events, ["shutdown", "cleanup"])
        cleanup.assert_called_once()
        self.assertTrue(all(not scratch for scratch, _model in remaining))
        self.assertTrue(all(model for _scratch, model in remaining))

    def test_keeps_system_awake_for_the_whole_batch(self):
        request = _request(("C1", "C2"))
        workers = WorkerSet(
            evaluators=(RecordingEvaluator("A"),), sessions=(Mock(),)
        )
        idle_guard = Mock()
        sentinel = object()
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            with patch.object(
                launch_parallel,
                "prevent_idle_sleep",
                return_value=idle_guard,
            ) as guard_factory, patch.object(
                launch_parallel,
                "launch_dedicated_evaluators",
                return_value=workers,
            ), patch.object(
                launch_parallel,
                "run_parallel_analysis_request",
                return_value=sentinel,
            ):
                outcome = run_request_with_dedicated_workers(
                    request,
                    base,
                    workers=1,
                    exchange_dir=directory,
                    run_dir=run_dir,
                )

        self.assertIs(outcome, sentinel)
        guard_factory.assert_called_once_with()
        idle_guard.start.assert_called_once_with()
        idle_guard.close.assert_called_once_with()

    def test_worker_count_is_capped_to_case_count(self):
        request = _request(("C1",))
        workers = WorkerSet(
            evaluators=(RecordingEvaluator("A"),), sessions=(Mock(),)
        )
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            with patch.object(
                launch_parallel, "launch_dedicated_evaluators", return_value=workers
            ) as launch, patch.object(
                launch_parallel, "run_parallel_analysis_request", return_value=object()
            ):
                run_request_with_dedicated_workers(
                    request, base, workers=4, exchange_dir=directory,
                    run_dir=run_dir,
                )

        self.assertEqual(launch.call_args.args[0], 1)

    def test_connection_loss_replaces_worker_and_closes_both_sessions(self):
        request = _request(("C1",))
        old_session = Mock()
        new_session = Mock()
        old_evaluator = RecordingEvaluator("A")
        new_evaluator = RecordingEvaluator("B")
        initial = WorkerSet(
            evaluators=(old_evaluator,), sessions=(old_session,)
        )
        replacement = WorkerSet(
            evaluators=(new_evaluator,), sessions=(new_session,)
        )
        sentinel = object()
        seen_restarts = []

        def fake_run(_parsed, evaluators, **kwargs):
            self.assertEqual(evaluators, (old_evaluator,))
            seen_restarts.append(kwargs["worker_restarts"])
            restarted = kwargs["worker_replacer"](1, evaluators[0])
            self.assertIs(restarted, new_evaluator)
            return sentinel

        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            with patch.object(
                launch_parallel,
                "launch_dedicated_evaluators",
                side_effect=[initial, replacement],
            ) as launch, patch.object(
                launch_parallel,
                "run_parallel_analysis_request",
                side_effect=fake_run,
            ):
                outcome = run_request_with_dedicated_workers(
                    request,
                    base,
                    workers=1,
                    exchange_dir=directory,
                    run_dir=run_dir,
                    worker_restarts=2,
                )

        self.assertIs(outcome, sentinel)
        self.assertEqual(seen_restarts, [2])
        self.assertEqual(launch.call_count, 2)
        self.assertEqual(launch.call_args_list[1].kwargs["first_worker_index"], 1)
        old_session.shutdown.assert_called_once()
        new_session.shutdown.assert_called_once()

    def test_resumes_completed_cases_from_checkpoint(self):
        request = _request(("C1", "C2"))
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            checkpoint = TaskCheckpoint(
                path=run_dir / "m4_state" / "tasks"
                / f"{safe_component(request.task_id)}.json",
                task_id=request.task_id,
                request_fingerprint=request_fingerprint(request),
                base_model_fingerprint=base_model_fingerprint(base),
            )
            checkpoint.record("C1", _ok_result(request, request.cases[0]))
            evaluator = RecordingEvaluator("A")
            workers = WorkerSet(evaluators=(evaluator,), sessions=(Mock(),))
            with patch.object(
                launch_parallel,
                "launch_dedicated_evaluators",
                return_value=workers,
            ) as launch:
                outcome = run_request_with_dedicated_workers(
                    request,
                    base,
                    workers=1,
                    exchange_dir=directory,
                    run_dir=run_dir,
                )
            response = json.loads(
                (Path(directory) / response_filename(request.task_id)).read_text(
                    encoding="utf-8"
                )
            )

        self.assertEqual(evaluator.seen, ["C2"])
        self.assertEqual(set(outcome.results), {"C1", "C2"})
        self.assertTrue(all(item["status"] == "success" for item in response["results"]))
        self.assertEqual(
            launch.call_args.kwargs["case_root"],
            run_dir / "m4_state" / "cases",
        )

    def test_same_task_lock_blocks_duplicate_run(self):
        request = _request(("C1", "C2"))
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            lock = TaskLock(
                run_dir / "m4_state" / "tasks"
                / f"{safe_component(request.task_id)}.lock"
            )
            lock.acquire()
            try:
                with patch.object(
                    launch_parallel, "launch_dedicated_evaluators"
                ) as launch:
                    with self.assertRaises(LaunchEvalError) as ctx:
                        run_request_with_dedicated_workers(
                            request,
                            base,
                            workers=1,
                            exchange_dir=directory,
                            run_dir=run_dir,
                        )
                launch.assert_not_called()
            finally:
                lock.release()

        self.assertIn("正在由 PID", str(ctx.exception))

    def test_resume_with_all_results_skips_worker_launch(self):
        request = _request(("C1", "C2"))
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            checkpoint = TaskCheckpoint(
                path=run_dir / "m4_state" / "tasks"
                / f"{safe_component(request.task_id)}.json",
                task_id=request.task_id,
                request_fingerprint=request_fingerprint(request),
                base_model_fingerprint=base_model_fingerprint(base),
            )
            for case in request.cases:
                checkpoint.record(case.case_id, _ok_result(request, case))
            with patch.object(
                launch_parallel, "launch_dedicated_evaluators"
            ) as launch:
                outcome = run_request_with_dedicated_workers(
                    request,
                    base,
                    workers=2,
                    exchange_dir=directory,
                    run_dir=run_dir,
                )
            response = json.loads(
                (Path(directory) / response_filename(request.task_id)).read_text(
                    encoding="utf-8"
                )
            )

        launch.assert_not_called()
        self.assertTrue(all(result.ok for result in outcome.results.values()))
        self.assertTrue(all(item["status"] == "success" for item in response["results"]))

    def test_no_available_worker_fails_without_writing_final_response(self):
        request = _request(("C1", "C2"))
        workers = WorkerSet(evaluators=(), sessions=(), failures=("license busy",))
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            with patch.object(
                launch_parallel, "launch_dedicated_evaluators", return_value=workers
            ):
                with self.assertRaises(LaunchEvalError) as ctx:
                    run_request_with_dedicated_workers(
                        request, base, workers=2, exchange_dir=directory,
                        run_dir=run_dir, recovery_window_s=0,
                    )
            self.assertFalse(
                (Path(directory) / response_filename(request.task_id)).exists()
            )
        self.assertEqual(ctx.exception.code, "MODEL_REBUILD_FAILED")
        self.assertIn("license busy", str(ctx.exception))

    def test_temporarily_unavailable_workers_then_resume(self):
        request = _request(("C1", "C2"))
        unavailable = WorkerSet(
            evaluators=(), sessions=(), failures=("HTTP 503",)
        )
        evaluator = RecordingEvaluator("RECOVERED")
        session = Mock()
        recovered = WorkerSet(evaluators=(evaluator,), sessions=(session,))
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            with patch.object(
                launch_parallel,
                "launch_dedicated_evaluators",
                side_effect=[unavailable, recovered],
            ) as launch, patch.object(launch_parallel.time, "sleep"):
                outcome = run_request_with_dedicated_workers(
                    request,
                    base,
                    workers=1,
                    exchange_dir=directory,
                    run_dir=run_dir,
                    recovery_backoff_s=1,
                )

        self.assertEqual(launch.call_count, 2)
        self.assertEqual(evaluator.seen, ["C1", "C2"])
        self.assertTrue(all(result.ok for result in outcome.results.values()))
        session.shutdown.assert_called_once()

    def test_recovers_lost_worker_pool_and_reuses_checkpoint(self):
        request = _request(("C1", "C2", "C3"))
        old_session = Mock()
        recovered_session = Mock()
        failed = _ConnectionDroppingEvaluator("OLD")
        recovered = RecordingEvaluator("RECOVERED")
        initial = WorkerSet(
            evaluators=(failed,), sessions=(old_session,)
        )
        replacement_failed = WorkerSet(
            evaluators=(), sessions=(), failures=("HTTP 503",)
        )
        replacement_ready = WorkerSet(
            evaluators=(recovered,), sessions=(recovered_session,)
        )
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            checkpoint = TaskCheckpoint(
                path=run_dir / "m4_state" / "tasks"
                / f"{safe_component(request.task_id)}.json",
                task_id=request.task_id,
                request_fingerprint=request_fingerprint(request),
                base_model_fingerprint=base_model_fingerprint(base),
            )
            checkpoint.record("C1", _ok_result(request, request.cases[0]))
            with patch.object(
                launch_parallel,
                "launch_dedicated_evaluators",
                side_effect=[initial, replacement_failed, replacement_ready],
            ) as launch, patch.object(launch_parallel.time, "sleep") as sleep:
                outcome = run_request_with_dedicated_workers(
                    request,
                    base,
                    workers=1,
                    exchange_dir=directory,
                    run_dir=run_dir,
                )

        self.assertEqual(launch.call_count, 3)
        self.assertEqual(failed.seen, ["C2"])
        self.assertEqual(recovered.seen, ["C2", "C3"])
        self.assertTrue(all(result.ok for result in outcome.results.values()))
        old_session.shutdown.assert_called_once()
        recovered_session.shutdown.assert_called_once()
        sleep.assert_called_once()


class TestMetricTraceParallel(unittest.TestCase):
    def test_parallel_run_appends_trace_for_success_cases(self) -> None:
        request = _request(("C1", "C2"))

        class TraceEvaluator:
            def evaluate_case(self, _request_obj, case):
                return _ok_result_with_trace(_request_obj, case)

        with tempfile.TemporaryDirectory() as directory:
            trace_path = Path(directory) / metric_trace_filename(request.task_id)
            trace_path.write_text("stale\n", encoding="utf-8")
            outcome = run_parallel_analysis_request(
                request, (TraceEvaluator(),), exchange_dir=directory,
            )
            lines = trace_path.read_text(encoding="utf-8").splitlines()

        self.assertEqual(sorted(outcome.results), ["C1", "C2"])
        self.assertEqual(len(lines), 2)
        self.assertEqual(
            sorted(json.loads(line)["case_id"] for line in lines),
            ["C1", "C2"],
        )

    def test_resume_from_checkpoint_replays_trace_lines(self) -> None:
        request = _request(("C1", "C2"))
        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            checkpoint = TaskCheckpoint(
                path=run_dir / "m4_state" / "tasks"
                / f"{safe_component(request.task_id)}.json",
                task_id=request.task_id,
                request_fingerprint=request_fingerprint(request),
                base_model_fingerprint=base_model_fingerprint(base),
            )
            for case in request.cases:
                checkpoint.record(
                    case.case_id, _ok_result_with_trace(request, case)
                )
            with patch.object(
                launch_parallel, "launch_dedicated_evaluators"
            ) as launch:
                run_request_with_dedicated_workers(
                    request,
                    base,
                    workers=1,
                    exchange_dir=directory,
                    run_dir=run_dir,
                )
            trace_path = Path(directory) / metric_trace_filename(request.task_id)
            lines = trace_path.read_text(encoding="utf-8").splitlines()

        launch.assert_not_called()
        self.assertEqual(len(lines), 2)
        self.assertEqual(
            sorted(json.loads(line)["case_id"] for line in lines),
            ["C1", "C2"],
        )


class TestCancellation(unittest.TestCase):
    def test_cancel_stops_new_cases_and_raises_cancelled(self):
        request = _request(("C1", "C2", "C3", "C4"))
        cancel_event = threading.Event()
        evaluator = RecordingEvaluator("A")
        recorded: list[str] = []

        def recorder(case_id, _result):
            recorded.append(case_id)
            cancel_event.set()  # 第 1 个 case 完成即要求取消

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(LaunchEvalError) as ctx:
                run_parallel_analysis_request(
                    request, (evaluator,), exchange_dir=directory,
                    result_recorder=recorder, cancel_event=cancel_event,
                )
            response_exists = (
                Path(directory) / response_filename(request.task_id)
            ).exists()

        self.assertEqual(ctx.exception.code, "CANCELLED")
        self.assertEqual(recorded, ["C1"])
        self.assertEqual(evaluator.seen, ["C1"])
        self.assertFalse(response_exists)

    def test_inflight_result_after_cancel_is_discarded(self):
        request = _request(("C1", "C2"))
        cancel_event = threading.Event()
        recorded: list[str] = []

        class CancellingEvaluator(RecordingEvaluator):
            def evaluate_case(self, request_obj, case):
                result = super().evaluate_case(request_obj, case)
                cancel_event.set()
                return result

        evaluator = CancellingEvaluator("A")
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(LaunchEvalError) as ctx:
                run_parallel_analysis_request(
                    request, (evaluator,), exchange_dir=directory,
                    result_recorder=lambda case_id, _r: recorded.append(case_id),
                    cancel_event=cancel_event,
                )

        self.assertEqual(ctx.exception.code, "CANCELLED")
        self.assertEqual(evaluator.seen, ["C1"])
        self.assertEqual(recorded, [])

    def test_launch_dedicated_evaluators_stops_between_instances_on_cancel(self):
        cancel_event = threading.Event()
        sessions: list[_FakeSession] = []

        class CancellingSession(_FakeSession):
            def launch_dedicated(self):
                result = super().launch_dedicated()
                cancel_event.set()
                return result

        def factory():
            session = CancellingSession()
            sessions.append(session)
            return session

        with patch.object(
            launch_parallel, "_new_evaluator", return_value=Mock()
        ), patch.object(launch_parallel.time, "sleep"):
            workers = launch_dedicated_evaluators(
                3, "bridge.mcb", profile=object(), session_factory=factory,
                cancel_event=cancel_event,
            )

        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0].shutdown_calls, 1)
        self.assertEqual(workers.evaluators, ())
        self.assertEqual(workers.sessions, ())
        self.assertEqual(workers.failures, ())

    def test_cancel_watcher_closes_sessions_and_interrupts_inflight(self):
        request = _request(("C1", "C2"))
        cancel_event = threading.Event()
        release = threading.Event()
        started = threading.Event()

        class BlockingSession:
            def __init__(self):
                self.shutdown_calls = 0

            def shutdown(self):
                self.shutdown_calls += 1
                release.set()

        class BlockingEvaluator:
            def evaluate_case(self, _request_obj, case):
                started.set()
                release.wait(5.0)
                raise RuntimeError("instance closed")

        session = BlockingSession()
        workers = WorkerSet(
            evaluators=(BlockingEvaluator(),), sessions=(session,)
        )
        outcome: dict = {}

        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)

            def target():
                try:
                    run_request_with_dedicated_workers(
                        request, base, workers=1, exchange_dir=directory,
                        run_dir=run_dir, cancel_event=cancel_event,
                    )
                except BaseException as exc:  # noqa: BLE001
                    outcome["error"] = exc

            with patch.object(
                launch_parallel,
                "launch_dedicated_evaluators",
                return_value=workers,
            ):
                thread = threading.Thread(target=target, daemon=True)
                thread.start()
                self.assertTrue(started.wait(3.0))
                cancel_event.set()
                thread.join(5.0)

            response_exists = (
                Path(directory) / response_filename(request.task_id)
            ).exists()

        self.assertFalse(thread.is_alive())
        self.assertIsInstance(outcome.get("error"), LaunchEvalError)
        self.assertEqual(outcome["error"].code, "CANCELLED")
        self.assertEqual(session.shutdown_calls, 1)
        self.assertFalse(response_exists)

    def test_cancelled_run_keeps_completed_cases_for_checkpoint_resume(self):
        request = _request(("C1", "C2", "C3"))
        cancel_event = threading.Event()
        first = RecordingEvaluator("A")
        progress_calls: list[int] = []

        def on_progress(index, _total, _result):
            progress_calls.append(index)
            if len(progress_calls) == 1:
                cancel_event.set()  # C1 已写入检查点后再取消

        with tempfile.TemporaryDirectory() as directory:
            base, run_dir = _base_file(directory)
            task_root = (
                run_dir / "m4_state" / "cases" / request.task_id
            )
            scratches = []
            for case in request.cases:
                case_dir = task_root / case.case_id
                case_dir.mkdir(parents=True)
                scratch = case_dir / "model.CA6"
                scratch.write_bytes(b"scratch")
                scratches.append(scratch)
            with patch.object(
                launch_parallel,
                "launch_dedicated_evaluators",
                return_value=WorkerSet(
                    evaluators=(first,), sessions=(Mock(),)),
            ):
                with self.assertRaises(LaunchEvalError) as ctx:
                    run_request_with_dedicated_workers(
                        request, base, workers=1, exchange_dir=directory,
                        run_dir=run_dir, cancel_event=cancel_event,
                        on_progress=on_progress,
                    )
                self.assertFalse(
                    (Path(directory) / response_filename(request.task_id))
                    .exists()
                )
                kept_after_cancel = [scratch.exists() for scratch in scratches]
                second = RecordingEvaluator("B")
                with patch.object(
                    launch_parallel,
                    "launch_dedicated_evaluators",
                    return_value=WorkerSet(
                        evaluators=(second,), sessions=(Mock(),)),
                ) as launch_second:
                    resumed = run_request_with_dedicated_workers(
                        request, base, workers=1, exchange_dir=directory,
                        run_dir=run_dir,
                    )
                remaining_after_resume = [
                    scratch.exists() for scratch in scratches
                ]

        self.assertEqual(ctx.exception.code, "CANCELLED")
        self.assertEqual(progress_calls, [1])
        self.assertEqual(first.seen, ["C1"])
        self.assertEqual(second.seen, ["C2", "C3"])
        self.assertEqual(sorted(resumed.results), ["C1", "C2", "C3"])
        self.assertTrue(launch_second.called)
        self.assertTrue(all(kept_after_cancel))
        self.assertFalse(any(remaining_after_resume))


if __name__ == "__main__":
    unittest.main()
