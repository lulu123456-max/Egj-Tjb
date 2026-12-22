from __future__ import annotations

import importlib.util
import argparse
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src.midas_opt import performance_probe as probe_module
from src.midas_opt.performance_probe import (
    LATEST_RESULT_NAME,
    load_latest_probe_result,
    probe_workers_for_run,
    recommended_workers_from_latest,
    run_performance_probe,
    run_quick_probe,
)


class _FakeMonitor:
    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def summary(self) -> dict:
        return {
            "samples": 2,
            "cpu_percent_peak": 12.5,
            "memory_percent_peak": 34.5,
            "memory_available_mb_min": 4096.0,
        }


class _FakeSession:
    def __init__(self, env: "_FakeEnvironment") -> None:
        self.env = env
        self.pid = 2000 + len(env.sessions)
        self.launch_number = 0
        env.sessions.append(self)

    def launch_dedicated(self, timeout_s: float = 90.0):
        self.env.launch_count += 1
        self.launch_number = self.env.launch_count
        if self.env.fail_launch_at == self.launch_number:
            raise RuntimeError("license busy")
        return {"instance": self.launch_number}

    def shutdown(self) -> None:
        self.env.shutdown_count += 1


class _FakeEnvironment:
    def __init__(
        self,
        *,
        fail_launch_at: int | None = None,
        fail_solve_instances: set[int] | None = None,
        cancel_on_instance: int | None = None,
        existing: list[dict] | None = None,
    ) -> None:
        self.fail_launch_at = fail_launch_at
        self.fail_solve_instances = fail_solve_instances or set()
        self.cancel_on_instance = cancel_on_instance
        self.existing = existing if existing is not None else [
            {"pid": 999, "name": "CVLw.exe"}
        ]
        self.cancel_event = threading.Event()
        self.sessions: list[_FakeSession] = []
        self.launch_count = 0
        self.shutdown_count = 0
        self.solve_calls: list[tuple[int, Path]] = []
        self.solve_paths: list[Path] = []
        self.solve_rounds: list[int] = []
        self.max_concurrent = 0
        self._active = 0
        self._lock = threading.Lock()

    def session_factory(self):
        return _FakeSession(self)

    def solve(self, config, model_path: Path, timeout_s: float) -> None:
        number = int(config["instance"])
        self.solve_calls.append((number, Path(model_path)))
        self.solve_paths.append(Path(model_path))
        with self._lock:
            self._active += 1
            self.max_concurrent = max(self.max_concurrent, self._active)
        try:
            if self.cancel_on_instance == number:
                self.cancel_event.set()
            time.sleep(0.005)
            if number in self.fail_solve_instances:
                raise RuntimeError("solver failed for probe")
        finally:
            with self._lock:
                self._active -= 1

    def list_processes(self) -> list[dict]:
        return list(self.existing)


def _run_probe(
    env: _FakeEnvironment,
    base: Path,
    *,
    max_workers: int = 3,
    rounds: int = 1,
    reserve_workers: int = 0,
    output_dir: Path | None = None,
    run_dir: Path | None = None,
) -> dict:
    return run_performance_probe(
        base,
        max_workers=max_workers,
        rounds=rounds,
        reserve_workers=reserve_workers,
        output_dir=output_dir or base.parent / "probe-out",
        run_dir=run_dir or base.parent / "probe-run",
        session_factory=env.session_factory,
        solver=env.solve,
        process_lister=env.list_processes,
        resource_monitor_factory=_FakeMonitor,
        cancel_event=env.cancel_event,
    )


class TestPerformanceProbe(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name) / "base.mcb"
        self.base.write_bytes(b"base model")

    def test_incremental_probe_records_all_levels_and_cleans_up(self) -> None:
        env = _FakeEnvironment()
        result = _run_probe(env, self.base, max_workers=3)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["max_stable_n"], 3)
        self.assertEqual(result["recommended_workers"], 3)
        self.assertTrue(result["reached_max_workers"])
        self.assertEqual([level["instances"] for level in result["levels"]], [1, 2, 3])
        self.assertTrue(all(level["status"] == "passed" for level in result["levels"]))
        self.assertEqual(env.max_concurrent, 3)
        self.assertEqual(env.shutdown_count, 3)
        self.assertEqual(result["cleanup"]["instances_started"], 3)
        self.assertEqual(result["cleanup"]["leftover_owned_pids"], [])
        self.assertEqual(result["existing_midas_before"], [{"pid": 999, "name": "CVLw.exe"}])
        self.assertEqual(result["existing_midas_after"], result["existing_midas_before"])
        self.assertEqual(result["levels"][0]["resources"]["cpu_percent_peak"], 12.5)
        self.assertEqual(self.base.read_bytes(), b"base model")
        self.assertEqual(len(set(env.solve_paths)), 3)
        for path in env.solve_paths:
            self.assertTrue(path.is_file())
            self.assertNotEqual(path.resolve(), self.base.resolve())

    def test_two_rounds_require_all_rounds_to_pass(self) -> None:
        env = _FakeEnvironment()
        result = _run_probe(env, self.base, max_workers=2, rounds=2)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["max_stable_n"], 2)
        self.assertEqual(result["rounds_requested"], 2)
        self.assertEqual(len(env.solve_calls), 6)
        self.assertTrue(all(
            level["rounds_completed"] == 2 and level["status"] == "passed"
            for level in result["levels"]
        ))
        self.assertEqual(result["levels"][1]["success_count"], 4)
        self.assertEqual(result["levels"][1]["failure_count"], 0)
        self.assertEqual(result["levels"][1]["success_rate"], 1.0)

    def test_launch_failure_sets_max_stable_and_cleans_up(self) -> None:
        env = _FakeEnvironment(fail_launch_at=3)
        result = _run_probe(env, self.base, max_workers=4)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["max_stable_n"], 2)
        self.assertEqual(result["recommended_workers"], 2)
        self.assertFalse(result["reached_max_workers"])
        self.assertEqual(result["levels"][-1]["instances"], 3)
        self.assertEqual(result["levels"][-1]["status"], "failed")
        self.assertEqual(result["levels"][-1]["errors"][0]["kind"], "license")
        self.assertEqual(result["cleanup"]["instances_started"], 3)

    def test_solve_failure_reports_partial_success_rate(self) -> None:
        env = _FakeEnvironment(fail_solve_instances={2})
        result = _run_probe(env, self.base, max_workers=3)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["max_stable_n"], 1)
        self.assertEqual(result["recommended_workers"], 1)
        failed_level = result["levels"][-1]
        self.assertEqual(failed_level["instances"], 2)
        self.assertEqual(failed_level["status"], "failed")
        self.assertEqual(failed_level["success_count"], 1)
        self.assertEqual(failed_level["failure_count"], 1)
        self.assertEqual(failed_level["success_rate"], 0.5)
        self.assertEqual(result["cleanup"]["instances_started"], 2)

    def test_cancel_stops_probe_and_cleans_instances(self) -> None:
        env = _FakeEnvironment(cancel_on_instance=2)
        result = _run_probe(env, self.base, max_workers=3)

        self.assertEqual(result["status"], "cancelled")
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["max_stable_n"], 1)
        self.assertEqual(result["recommended_workers"], 1)
        self.assertEqual(result["levels"][-1]["status"], "cancelled")
        self.assertGreaterEqual(env.shutdown_count, 2)
        self.assertEqual(result["cleanup"]["instances_started"], 2)

    def test_reserve_workers_reduces_recommendation(self) -> None:
        env = _FakeEnvironment()
        result = _run_probe(env, self.base, max_workers=3, reserve_workers=1)

        self.assertEqual(result["max_stable_n"], 3)
        self.assertEqual(result["recommended_workers"], 2)
        self.assertEqual(result["reserve_workers"], 1)

    def test_latest_file_can_feed_worker_count(self) -> None:
        env = _FakeEnvironment()
        output_dir = self.base.parent / "latest-out"
        result = _run_probe(env, self.base, max_workers=2, output_dir=output_dir)
        self.assertEqual(result["recommended_workers"], 2)
        loaded = load_latest_probe_result(output_dir)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["recommended_workers"], 2)
        self.assertEqual(recommended_workers_from_latest(output_dir), 2)

    def test_invalid_model_is_rejected(self) -> None:
        env = _FakeEnvironment()
        wrong_suffix = self.base.with_suffix(".mct")
        wrong_suffix.write_bytes(b"not a model")
        with self.assertRaises(ValueError):
            _run_probe(env, wrong_suffix)
        with self.assertRaises(FileNotFoundError):
            run_performance_probe(
                self.base.parent / "missing.mcb",
                session_factory=env.session_factory,
                solver=env.solve,
                process_lister=env.list_processes,
            )

    def test_m4_cli_accepts_fixed_and_auto_worker_counts(self) -> None:
        script = Path(__file__).resolve().parents[1] / "scripts" / "run_launch_request.py"
        spec = importlib.util.spec_from_file_location("probe_pr_launch_cli", script)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)

        self.assertEqual(module._worker_count("3"), 3)
        with self.assertRaises(argparse.ArgumentTypeError):
            module._worker_count("0")
        self.assertIsNone(module._worker_count("auto"))

    def test_probe_workers_for_run_returns_or_raises(self) -> None:
        other = self.base.with_name("other.mcb")
        other.write_bytes(b"other model")
        with patch.object(
            probe_module,
            "run_quick_probe",
            return_value={"recommended_workers": 2, "latest_path": "latest.json"},
        ):
            self.assertEqual(probe_workers_for_run(self.base), 2)
        with patch.object(
            probe_module,
            "run_quick_probe",
            return_value={
                "recommended_workers": 0, "status": "failed",
                "result_path": "probe.json",
            },
        ):
            with self.assertRaises(RuntimeError):
                probe_workers_for_run(other)

    def test_probe_worker_cache_reused_and_manual_result_adopted(self) -> None:
        latest = self.base.parent / LATEST_RESULT_NAME
        resolved = self.base.resolve()

        def fake_run(*_args, **_kwargs):
            latest.write_text(
                json.dumps({
                    "model_path": str(resolved),
                    "recommended_workers": 2,
                    "latest_path": str(latest),
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            return {
                "model_path": str(resolved),
                "recommended_workers": 2,
                "latest_path": str(latest),
            }

        with patch.object(
            probe_module, "run_quick_probe", side_effect=fake_run
        ) as run:
            self.assertEqual(probe_workers_for_run(self.base), 2)
            self.assertEqual(probe_workers_for_run(self.base), 2)
            self.assertEqual(run.call_count, 1)

            latest.write_text(
                json.dumps({
                    "model_path": str(resolved),
                    "recommended_workers": 3,
                    "latest_path": str(latest),
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            info = latest.stat()
            os.utime(
                latest,
                ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000),
            )
            self.assertEqual(probe_workers_for_run(self.base), 3)
            self.assertEqual(run.call_count, 1)

    def test_quick_probe_uses_cpu_and_memory_metrics_without_midas(self) -> None:
        class FakeVM:
            total = 32 * 1024 ** 3
            available = 13 * 1024 ** 3
            percent = 59.4

        class FakePsutil:
            @staticmethod
            def cpu_count(logical=True):
                return 16 if logical else 10

            @staticmethod
            def virtual_memory():
                return FakeVM()

            @staticmethod
            def cpu_percent(interval=None):
                return 12.3

        output_dir = self.base.parent / "quick-out"
        progress: list[str] = []
        with patch.object(probe_module, "_psutil", return_value=FakePsutil()), \
                patch.object(
                    probe_module, "detect_midas_processes",
                    return_value=[{"pid": 123, "name": "CVLw.exe"}],
                ), patch.object(
                    probe_module, "run_performance_probe",
                    side_effect=AssertionError("quick mode must not solve"),
                ):
            result = run_quick_probe(
                self.base, max_workers=4, output_dir=output_dir,
                progress=progress.append,
            )

        self.assertEqual(result["mode"], "quick")
        self.assertEqual(result["metrics"]["cpu_physical_cores"], 10)
        self.assertEqual(result["metrics"]["cpu_logical_cores"], 16)
        self.assertAlmostEqual(result["metrics"]["memory_available_gb"], 13.0)
        self.assertEqual(result["metrics"]["existing_midas_count"], 1)
        self.assertIsNone(result["max_stable_n"])
        self.assertEqual(result["recommended_workers"], 2)
        self.assertEqual(result["levels"], [])
        self.assertTrue(progress)
        self.assertTrue((output_dir / LATEST_RESULT_NAME).is_file())


if __name__ == "__main__":
    unittest.main()
