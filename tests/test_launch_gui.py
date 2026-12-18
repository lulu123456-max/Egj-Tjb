# -*- coding: utf-8 -*-
"""联调界面的模型校验、后台执行器与自动启动链路测试。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.midas_opt import launch_gui  # noqa: E402
from src.midas_opt.exchange import (  # noqa: E402
    request_filename,
    response_filename,
)
from src.midas_opt.launch_gui import (  # noqa: E402
    M4RunWorker,
    execute_m4_task,
    resolve_model_path,
)

SAMPLE_REQUEST = ROOT / "examples" / "analysis_request_sample.json"


def _sample_payload() -> dict:
    return json.loads(SAMPLE_REQUEST.read_text(encoding="utf-8"))


def _write_request(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


class TestModelInputs(unittest.TestCase):
    def test_model_path_requires_existing_mcb(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            model = base / "bridge.mcb"
            model.write_bytes(b"not-a-real-model")
            self.assertEqual(resolve_model_path(f'"{model}"'), model.resolve())
            self.assertEqual(resolve_model_path(model), model.resolve())

            wrong_suffix = base / "bridge.mct"
            wrong_suffix.write_text("text", encoding="utf-8")
            with self.assertRaises(ValueError):
                resolve_model_path(wrong_suffix)
            with self.assertRaises(ValueError):
                resolve_model_path(base / "missing.mcb")
            with self.assertRaises(ValueError):
                resolve_model_path("   ")


class _FakeEvaluator:
    def __init__(self, *args, **kwargs):
        pass

    def preflight(self) -> None:
        raise RuntimeError("MIDAS 未连接")


class TestExecuteM4Preflight(unittest.TestCase):
    def test_preflight_failure_does_not_write_final_response(self):
        payload = _sample_payload()
        task_id = payload["task_id"]
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            exchange = base / "exchange"
            exchange.mkdir()
            _write_request(exchange / request_filename(task_id), payload)
            model = base / "bridge.mcb"
            model.write_bytes(b"not-a-real-model")
            runner = Mock()

            with patch.object(launch_gui, "load_config", return_value=object()), \
                    patch.object(launch_gui, "MapiClient", return_value=object()), \
                    patch.object(launch_gui, "HttpMapiGateway", return_value=object()), \
                    patch.object(launch_gui, "ModelLaunchProfile") as profile, \
                    patch.object(launch_gui, "LaunchEvaluator", _FakeEvaluator), \
                    patch.object(launch_gui, "run_analysis_request", runner):
                profile.load.return_value = object()
                with self.assertRaises(RuntimeError):
                    execute_m4_task(task_id, model, exchange)

            runner.assert_not_called()
            self.assertFalse(
                (exchange / response_filename(task_id)).exists()
            )


class TestM4RunWorker(unittest.TestCase):
    def test_worker_logs_progress_and_completed_result(self):
        logs: list[str] = []
        completed: list[object] = []
        failed: list[str] = []
        calls: list[tuple] = []

        def fake_execute(task_id, model_path, exchange_dir, *, run_dir=None, progress=None):
            calls.append((task_id, model_path, exchange_dir, run_dir))
            if progress:
                progress("[1/1] C1: ok")
            return SimpleNamespace(
                response={"status": "partial_completed"},
                response_path=Path("AnalysisResponse_T1.json"),
                progress_path=Path("AnalysisResponse_T1.progress.json"),
            )

        worker = M4RunWorker("T1", "bridge.mcb", "exchange", run_dir="run-root")
        worker.log.connect(logs.append)
        worker.completed.connect(completed.append)
        worker.failed.connect(failed.append)
        with patch.object(launch_gui, "execute_m4_task", side_effect=fake_execute):
            worker.run()

        self.assertEqual(calls, [("T1", "bridge.mcb", "exchange", "run-root")])
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0].response["status"], "partial_completed")
        self.assertEqual(failed, [])
        self.assertIn("[1/1] C1: ok", "\n".join(logs))
        self.assertIn("M4 计算结束", "\n".join(logs))

    def test_worker_turns_exception_into_failure_signal(self):
        logs: list[str] = []
        completed: list[object] = []
        failed: list[str] = []
        worker = M4RunWorker("T1", "bridge.mcb", "exchange")
        worker.log.connect(logs.append)
        worker.completed.connect(completed.append)
        worker.failed.connect(failed.append)
        with patch.object(
            launch_gui, "execute_m4_task", side_effect=RuntimeError("模型不可读")
        ):
            worker.run()

        self.assertEqual(completed, [])
        self.assertEqual(failed, ["模型不可读"])
        self.assertIn("模型不可读", "\n".join(logs))


class TestJointWindowAutoRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_exported_population_starts_m4_with_uploaded_model(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.assertEqual(window.b_upload_model.text(), "上传模型 (.mcb)")
        self.assertTrue(window.ed_model.isReadOnly())

        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"not-a-real-model")
            window.ed_model.setText(str(model))
            calls = []

            def fake_start(task_id, exchange_dir, model_path):
                calls.append((task_id, str(exchange_dir), str(model_path)))
                return True

            window._controller.start = fake_start
            window._on_population_exported("T-JOINT", directory)
            self.assertEqual(
                calls,
                [("T-JOINT", directory, str(model.resolve()))],
            )
            self.assertIsNone(window._pending_task)

    def test_busy_state_disables_upload_and_population_export(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window._on_busy_changed(True)
        self.assertFalse(window.b_upload_model.isEnabled())
        self.assertFalse(window.grid_tab.b_ga_init.isEnabled())
        window._on_busy_changed(False)
        self.assertTrue(window.b_upload_model.isEnabled())
        self.assertTrue(window.grid_tab.b_ga_init.isEnabled())


if __name__ == "__main__":
    unittest.main(verbosity=2)
