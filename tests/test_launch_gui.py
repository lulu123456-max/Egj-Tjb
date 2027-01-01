# -*- coding: utf-8 -*-
"""联调界面的模型校验、后台执行器与自动启动链路测试。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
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
from src.midas_opt.config import MapiConfig, MapiKeyStatus  # noqa: E402
from src.midas_opt.exchange import (  # noqa: E402
    request_filename,
    response_filename,
)
from src.midas_opt.launch_gui import (  # noqa: E402
    MidasPrepareWorker,
    M4RunWorker,
    execute_m4_task,
    resolve_model_path,
)
from src.midas_opt.launch_eval import LaunchEvalError  # noqa: E402
from src.midas_opt.mapi_client import ClientAbsent, MapiError  # noqa: E402
from src.midas_opt.midas_session import (  # noqa: E402
    MidasSession,
    MidasStartupError,
)
from src.midas_opt.midas_desktop import MidasModelStatus  # noqa: E402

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

            with patch.object(
                launch_gui, "probe_workers_for_run", return_value=2
            ), patch.object(
                launch_gui,
                "run_request_with_dedicated_workers",
                side_effect=RuntimeError("MIDAS 未连接"),
            ):
                with self.assertRaises(RuntimeError):
                    execute_m4_task(task_id, model, exchange)

            self.assertFalse(
                (exchange / response_filename(task_id)).exists()
            )

    def test_execute_passes_worker_count_to_parallel_runner(self):
        payload = _sample_payload()
        task_id = payload["task_id"]
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            exchange = base / "exchange"
            exchange.mkdir()
            _write_request(exchange / request_filename(task_id), payload)
            model = base / "bridge.mcb"
            model.write_bytes(b"not-a-real-model")
            sentinel = object()
            with patch.object(
                launch_gui, "probe_workers_for_run"
            ) as probe, patch.object(
                launch_gui,
                "run_request_with_dedicated_workers",
                return_value=sentinel,
            ) as runner:
                outcome = execute_m4_task(
                    task_id, model, exchange, workers=3,
                    run_dir=base / "run", save_models=False,
                )

        self.assertIs(outcome, sentinel)
        kwargs = runner.call_args.kwargs
        self.assertEqual(kwargs["workers"], 3)
        self.assertFalse(kwargs["save_models"])
        self.assertEqual(kwargs["analysis_timeout_s"], 14400.0)
        self.assertEqual(kwargs["analysis_stall_timeout_s"], 1800.0)
        probe.assert_not_called()

    def test_execute_auto_probes_when_workers_not_given(self):
        payload = _sample_payload()
        task_id = payload["task_id"]
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            exchange = base / "exchange"
            exchange.mkdir()
            _write_request(exchange / request_filename(task_id), payload)
            model = base / "bridge.mcb"
            model.write_bytes(b"not-a-real-model")
            sentinel = object()
            with patch.object(
                launch_gui, "probe_workers_for_run", return_value=2
            ) as probe, patch.object(
                launch_gui,
                "run_request_with_dedicated_workers",
                return_value=sentinel,
            ) as runner:
                outcome = execute_m4_task(
                    task_id, model, exchange,
                    run_dir=base / "run", save_models=False,
                )

        self.assertIs(outcome, sentinel)
        probe.assert_called_once()
        self.assertEqual(probe.call_args.args[0], model.resolve())
        self.assertEqual(runner.call_args.kwargs["workers"], 2)


class TestM4RunWorker(unittest.TestCase):
    def test_worker_logs_progress_and_completed_result(self):
        logs: list[str] = []
        completed: list[object] = []
        failed: list[str] = []
        calls: list[tuple] = []

        def fake_execute(
            task_id, model_path, exchange_dir, *,
            run_dir=None, workers=None, progress=None, cancel_event=None,
        ):
            calls.append((task_id, model_path, exchange_dir, run_dir, workers))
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

        self.assertEqual(calls, [("T1", "bridge.mcb", "exchange", "run-root", None)])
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

    def test_worker_cancel_emits_cancelled_signal_not_failure(self):
        logs: list[str] = []
        failed: list[str] = []
        cancelled: list[str] = []
        completed: list[object] = []
        seen_cancel_events: list[threading.Event] = []

        def fake_execute(
            task_id, model_path, exchange_dir, *,
            run_dir=None, workers=None, progress=None, cancel_event=None,
        ):
            seen_cancel_events.append(cancel_event)
            worker.cancel()
            raise LaunchEvalError(
                "M4 计算已取消，已完成结果已保存，可断点续算",
                code="CANCELLED", recoverable=True,
            )

        ready = threading.Event()
        ready.set()
        worker = M4RunWorker("T1", "bridge.mcb", "exchange")
        worker.log.connect(logs.append)
        worker.failed.connect(failed.append)
        worker.cancelled.connect(cancelled.append)
        worker.completed.connect(completed.append)
        with patch.object(launch_gui, "_PREPARATION_DONE", ready), patch.object(
            launch_gui, "execute_m4_task", side_effect=fake_execute
        ):
            worker.run()

        self.assertEqual(len(seen_cancel_events), 1)
        self.assertTrue(seen_cancel_events[0].is_set())
        self.assertEqual(completed, [])
        self.assertEqual(failed, [])
        self.assertEqual(len(cancelled), 1)
        self.assertIn("取消", "\n".join(logs))
        self.assertNotIn("M4 计算失败", "\n".join(logs))

    def test_worker_cancel_during_preparation_wait_exits_without_m4(self):
        logs: list[str] = []
        cancelled: list[str] = []
        blocked = threading.Event()  # 未置位：模拟模型准备尚未完成
        with patch.object(launch_gui, "_PREPARATION_DONE", blocked):
            worker = M4RunWorker("T1", "bridge.mcb", "exchange")
            worker.log.connect(logs.append)
            worker.cancelled.connect(cancelled.append)
            worker.cancel()
            with patch.object(
                launch_gui, "execute_m4_task",
                side_effect=AssertionError("取消后不应再启动 M4"),
            ):
                worker.run()

        self.assertEqual(len(cancelled), 1)
        self.assertIn("取消", "\n".join(logs))


class TestModelPreparationGate(unittest.TestCase):
    def test_m4_waits_until_model_preparation_ends(self) -> None:
        prepare = MidasPrepareWorker("bridge.mcb")
        self.assertFalse(launch_gui._PREPARATION_DONE.is_set())
        started: list[bool] = []
        worker = M4RunWorker("T1", "bridge.mcb", "exchange")
        result = SimpleNamespace(
            response={"status": "completed"},
            response_path=Path("AnalysisResponse_T1.json"),
            progress_path=Path("AnalysisResponse_T1.progress.json"),
        )

        def fake_execute(*_args, **_kwargs):
            started.append(True)
            return result

        with patch.object(launch_gui, "execute_m4_task", side_effect=fake_execute):
            thread = threading.Thread(target=worker.run, daemon=True)
            thread.start()
            time.sleep(0.05)
            self.assertEqual(started, [])
            with patch.object(
                launch_gui, "get_midas_session", return_value=Mock()
            ):
                prepare.run()
            thread.join(5)

        self.assertTrue(started)
        self.assertTrue(launch_gui._PREPARATION_DONE.is_set())


class TestM4AutoRunner(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_default_start_requests_auto_workers(self) -> None:
        runner = launch_gui.M4AutoRunner()
        fake_worker = Mock()
        with patch.object(
            launch_gui, "M4RunWorker", return_value=fake_worker
        ) as worker_cls, patch.object(
            launch_gui, "resolve_model_path",
            return_value=Path("C:/models/bridge.mcb"),
        ):
            self.assertTrue(runner.start("T1", "exchange", "bridge.mcb"))

        self.assertIsNone(worker_cls.call_args.kwargs["workers"])
        fake_worker.start.assert_called_once()

    def test_cancel_delegates_to_worker_and_wait_reports_idle(self) -> None:
        runner = launch_gui.M4AutoRunner()
        self.assertFalse(runner.cancel())
        self.assertTrue(runner.wait())
        fake_worker = Mock()
        with patch.object(
            launch_gui, "M4RunWorker", return_value=fake_worker
        ), patch.object(
            launch_gui, "resolve_model_path",
            return_value=Path("C:/models/bridge.mcb"),
        ):
            self.assertTrue(runner.start("T1", "exchange", "bridge.mcb"))
        self.assertTrue(runner.busy)
        self.assertTrue(runner.cancel())
        fake_worker.cancel.assert_called_once()
        fake_worker.isRunning.return_value = False
        self.assertTrue(runner.wait(50))
        runner._on_finished()
        self.assertFalse(runner.busy)
        self.assertFalse(runner.cancel())


class _FakeMapiClient:
    def __init__(self, config, connected_keys):
        self.config = config
        self._connected_keys = connected_keys

    def call(self, method, command, body=None, **kwargs):
        if self.config.key in self._connected_keys:
            return {"VER": {"NAME": "fake"}}
        raise ClientAbsent("client does not exist")


class TestMidasSession(unittest.TestCase):
    def test_reuses_existing_connected_instance(self):
        old = MapiConfig(key="old-key")
        session = MidasSession(
            config_loader=lambda: old,
            client_factory=lambda config: _FakeMapiClient(config, {"old-key"}),
        )
        launch = Mock()
        session._launch_new_instance = launch

        self.assertEqual(session.ensure_connected(), old)
        launch.assert_not_called()

    def test_launches_new_instance_only_when_no_client(self):
        old = MapiConfig(key="old-key")
        new = MapiConfig(key="new-key")
        connected = {"new-key"}
        session = MidasSession(
            config_loader=lambda: old,
            client_factory=lambda config: _FakeMapiClient(config, connected),
        )
        launch = Mock(return_value=new)
        session._launch_new_instance = launch

        self.assertEqual(session.ensure_connected(), new)
        launch.assert_called_once()
        # 同一会话内第二次直接复用新实例，不再重复启动。
        self.assertEqual(session.ensure_connected(), new)
        launch.assert_called_once()

    def test_launch_dedicated_ignores_existing_connected_client(self):
        old = MapiConfig(key="old-key")
        new = MapiConfig(key="new-key")
        session = MidasSession(
            config_loader=lambda: old,
            client_factory=lambda config: _FakeMapiClient(config, {"old-key", "new-key"}),
        )
        launch = Mock(return_value=new)
        session._launch_new_instance = launch

        self.assertEqual(session.launch_dedicated(), new)
        launch.assert_called_once()
        self.assertEqual(session.launch_dedicated(), new)
        self.assertEqual(launch.call_count, 2)

    def test_startup_waits_through_transient_api_error(self):
        session = MidasSession()
        transient = MidasStartupError("查询 MIDAS API 连接失败")
        transient.__cause__ = MapiError(
            "HTTP 503: service unavailable", status=503, retryable=True
        )
        session._is_connected = Mock(side_effect=[transient, True])
        process = Mock()
        process.poll.return_value = None

        with patch(
            "src.midas_opt.midas_session.time.monotonic", return_value=0.0
        ), patch(
            "src.midas_opt.midas_session.time.sleep"
        ) as sleep, patch(
            "src.midas_opt.midas_session.log_event"
        ) as log:
            session._wait_for_instance_connection(
                process, MapiConfig(key="new-key"), 90.0
            )

        self.assertEqual(session._is_connected.call_count, 2)
        sleep.assert_called_once_with(1.0)
        self.assertEqual(log.call_count, 1)
        self.assertIn("暂时不可用", log.call_args.args[0])

    def test_startup_does_not_retry_nonretryable_api_error(self):
        session = MidasSession()
        error = MidasStartupError("查询 MIDAS API 连接失败")
        error.__cause__ = MapiError(
            "HTTP 401: unauthorized", status=401, retryable=False
        )
        session._is_connected = Mock(side_effect=error)
        process = Mock()
        process.poll.return_value = None

        with self.assertRaises(MidasStartupError):
            session._wait_for_instance_connection(
                process, MapiConfig(key="new-key"), 90.0
            )

        self.assertEqual(session._is_connected.call_count, 1)

    def test_launch_uses_connection_wait_helper(self):
        from src.midas_opt import midas_session as midas_session_module

        session = MidasSession()
        process = Mock()
        process.pid = 1234
        with patch.object(
            midas_session_module, "_create_new_key", return_value="new-key"
        ), patch.object(
            midas_session_module,
            "_find_connection_path",
            return_value=("connection-path", 1, 1),
        ), patch.object(
            midas_session_module, "_connection_paths", return_value=[]
        ), patch.object(
            midas_session_module, "_write_connection"
        ), patch.object(
            midas_session_module,
            "find_midas_exe",
            return_value=Path("CVLw.exe"),
        ), patch.object(
            midas_session_module.subprocess, "Popen", return_value=process
        ), patch.object(
            session, "_wait_for_instance_connection"
        ) as wait:
            result = session._launch_new_instance_locked(
                MapiConfig(key="old-key"), 90.0
            )

        self.assertEqual(result.key, "new-key")
        self.assertIs(session._process, process)
        wait.assert_called_once()
        wait_args = wait.call_args.args
        self.assertIs(wait_args[0], process)
        self.assertEqual(wait_args[1].key, "new-key")
        self.assertEqual(wait_args[2], 90.0)

    def test_shutdown_terminates_owned_instance(self):
        old = MapiConfig(key="old-key")
        session = MidasSession(
            config_loader=lambda: old,
            client_factory=lambda config: _FakeMapiClient(config, {"new-key"}),
        )
        process = Mock()
        process.poll.return_value = None
        session._process = process

        session.shutdown()

        process.terminate.assert_called_once()
        process.wait.assert_called_once()
        self.assertIsNone(session._process)
        self.assertIsNone(session._config)

    @patch("src.midas_opt.midas_session.read_api_model")
    def test_prepare_model_opens_clean_copy_without_old_results(self, read_api_model):
        with tempfile.TemporaryDirectory() as directory:
            original = Path(directory) / "bridge.mcb"
            original.write_bytes(b"model-bytes")
            (Path(directory) / "bridge.CA6").write_bytes(b"old-result")
            config = MapiConfig(key="old-key")
            session = MidasSession(
                config_loader=lambda: config,
                client_factory=lambda item: _FakeMapiClient(item, {"old-key"}),
            )
            session._ensure_connected_locked = Mock(return_value=config)

            returned = session.prepare_model(original)

        self.assertIs(returned, config)
        read_api_model.assert_called_once()
        clean_path = Path(read_api_model.call_args.args[1])
        self.assertNotEqual(clean_path.resolve(), original.resolve())
        self.assertEqual(clean_path.name, "bridge.mcb")
        self.assertEqual(clean_path.read_bytes(), b"model-bytes")
        self.assertEqual(
            sorted(path.name for path in clean_path.parent.iterdir()),
            ["bridge.mcb"],
        )
        shutil.rmtree(clean_path.parent, ignore_errors=True)


class TestMidasPrepareWorker(unittest.TestCase):
    def test_worker_prepares_detected_model(self):
        fake_session = Mock()
        logs: list[str] = []
        completed: list[str] = []
        failed: list[str] = []
        worker = MidasPrepareWorker("bridge.mcb")
        worker.log.connect(logs.append)
        worker.completed.connect(completed.append)
        worker.failed.connect(failed.append)

        with patch.object(
            launch_gui, "get_midas_session", return_value=fake_session
        ):
            worker.run()

        fake_session.prepare_model.assert_called_once_with("bridge.mcb")
        self.assertEqual(completed, ["bridge.mcb"])
        self.assertEqual(failed, [])
        self.assertIn("MIDAS 已就绪", "\n".join(logs))


class TestJointWindowAutoRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_exported_population_starts_m4_with_detected_model(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.addCleanup(lambda: window._model_poll_timer.stop())
        self.assertFalse(hasattr(window, "b_upload_model"))
        self.assertFalse(hasattr(window, "ed_model"))
        self.assertEqual(window.b_detect_model.text(), "重新检测 MIDAS 模型")

        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"not-a-real-model")
            window._model_path = model.resolve()
            window._model_ready = True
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

    def test_permanent_pier_warning_uses_main_bridge_geometry(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.addCleanup(lambda: window._model_poll_timer.stop())
        window._model_path = (
            ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mcb"
        ).resolve()
        window.grid_tab.grid = SimpleNamespace(
            permanent_piers=[
                (226.244, -15.8), (226.244, 15.8),
                (386.634, -15.8), (386.634, 15.8),
            ]
        )
        warning = window._permanent_pier_warning()
        self.assertIsNotNone(warning)
        self.assertIn("永久墩纵向跨度 160.390m 超过允许值 156.000m", warning)

    def test_permanent_pier_warning_is_asked_once_per_batch(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.addCleanup(lambda: window._model_poll_timer.stop())
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"model")
            window._model_path = model.resolve()
            window._model_ready = True
            window.grid_tab.grid = SimpleNamespace(permanent_piers=[(1.0, 0.0)])
            prompts = []
            starts = []
            window._permanent_pier_warning = lambda: "永久墩测试警告"
            window._confirm_permanent_pier_warning = lambda warning: (
                prompts.append(warning) or True
            )
            window._controller.start = lambda *args: (
                starts.append(args) or True
            )
            window._on_population_exported("T-WARN", directory)
            self.assertEqual(prompts, ["永久墩测试警告"])
            self.assertEqual(len(starts), 1)
            window._start_m4("T-WARN-G001", directory)
            self.assertEqual(prompts, ["永久墩测试警告"])
            self.assertEqual(len(starts), 2)

    def test_permanent_pier_warning_change_aborts_before_m4(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.addCleanup(lambda: window._model_poll_timer.stop())
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"model")
            window._model_path = model.resolve()
            window._model_ready = True
            window.grid_tab.grid = SimpleNamespace(permanent_piers=[(1.0, 0.0)])
            starts = []
            window._permanent_pier_warning = lambda: "永久墩测试警告"
            window._confirm_permanent_pier_warning = lambda _warning: False
            window._controller.start = lambda *args: (
                starts.append(args) or True
            )
            window._on_population_exported("T-WARN", directory)
            self.assertEqual(starts, [])
            self.assertIsNone(window._pending_task)
            self.assertIs(window.tabs.currentWidget(), window.grid_tab)

    def test_busy_state_disables_detect_and_population_export(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.addCleanup(lambda: window._model_poll_timer.stop())
        window._on_busy_changed(True)
        self.assertFalse(window.b_detect_model.isEnabled())
        self.assertFalse(window.grid_tab.b_ga_init.isEnabled())
        window._on_busy_changed(False)
        self.assertTrue(window.b_detect_model.isEnabled())
        self.assertTrue(window.grid_tab.b_ga_init.isEnabled())

    def test_detected_midas_model_starts_background_preparation(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.addCleanup(lambda: window._model_poll_timer.stop())
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"not-a-real-model")
            status = MidasModelStatus(
                model.resolve(), True, f"已识别 MIDAS 当前模型：{model.resolve()}")
            with patch(
                "src.CoordinateGeneration.main.find_current_model",
                return_value=status,
            ), patch.object(window, "_start_midas_preparation") as prepare:
                self.assertTrue(window._poll_midas_model(show_prompt=True))

            self.assertEqual(window.lbl_model.text(), str(model.resolve()))
            prepare.assert_called_once_with(model.resolve())

    def test_no_midas_model_prompts_without_file_dialog(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.addCleanup(lambda: window._model_poll_timer.stop())
        status = MidasModelStatus(
            None, False, "未检测到运行中的 MIDAS。请先打开 MIDAS 并打开模型。")
        prompts = []
        with patch(
            "src.CoordinateGeneration.main.find_current_model",
            return_value=status,
        ), patch(
            "src.CoordinateGeneration.main.QMessageBox.information",
            side_effect=lambda _parent, title, text: prompts.append((title, text)),
        ), patch(
            "src.CoordinateGeneration.main.resolve_model_path",
            side_effect=AssertionError("不应选择或校验文件"),
        ), patch(
            "src.CoordinateGeneration.main.open_or_focus_midas",
        ) as opener:
            self.assertFalse(window._poll_midas_model(show_prompt=True))
            window._on_population_exported("T-WAIT", "unused")

        opener.assert_not_called()
        self.assertFalse(hasattr(window, "_choose_model"))
        self.assertFalse(hasattr(window, "_on_upload_clicked"))
        self.assertEqual(window._pending_task, ("T-WAIT", "unused"))
        self.assertTrue(
            any(title == "等待 MIDAS 模型" for title, _text in prompts))

    def test_preparation_completion_submits_pending_task(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.addCleanup(lambda: window._model_poll_timer.stop())
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"model")
            window._model_path = model.resolve()
            window._model_ready = False
            window._pending_task = ("T-PENDING", directory)
            calls = []
            window._start_m4 = lambda *args: (
                calls.append(args), True)[1]

            window._on_prepare_completed(str(model.resolve()))

            self.assertEqual(calls, [("T-PENDING", directory)])
            self.assertIsNone(window._pending_task)
            self.assertTrue(window._model_ready)

    def test_monitor_enter_midas_opens_or_focuses_midas(self):
        from src.CoordinateGeneration.main import JointWindow
        from src.midas_opt.midas_desktop import MidasOpenResult

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.addCleanup(lambda: window._model_poll_timer.stop())
        result = MidasOpenResult(
            True, False, "已打开 MIDAS；请在 MIDAS 中打开模型。")
        with patch(
            "src.CoordinateGeneration.main.open_or_focus_midas",
            return_value=result,
        ) as opener:
            window.monitor_tab.b_enter_midas.click()

        opener.assert_called_once_with()
        self.assertIn("MIDAS", window.lbl_model.text())

    def test_startup_shows_masked_mapi_key_status_without_popup(self):
        from src.CoordinateGeneration.main import JointWindow

        status = MapiKeyStatus(
            available=True, source="registry", masked_key="abcd...wxyz"
        )
        with patch(
            "src.CoordinateGeneration.main.inspect_mapi_key",
            return_value=status,
        ), patch(
            "src.CoordinateGeneration.main.QMessageBox.warning"
        ) as warning:
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)

        self.assertIn("已找到", window.lbl_mapi_key.text())
        self.assertIn("abcd...wxyz", window.lbl_mapi_key.text())
        self.assertIn("Windows 注册表", window.lbl_mapi_key.text())
        warning.assert_not_called()

    def test_startup_reads_registry_key_without_manual_input(self):
        from src.CoordinateGeneration.main import JointWindow

        with patch.dict(os.environ, {"MAPI_KEY": ""}, clear=False), patch(
            "src.midas_opt.config._from_registry",
            return_value="registry-key-0123456789-abcdef",
        ), patch(
            "src.midas_opt.config._from_file", return_value=""
        ), patch(
            "src.CoordinateGeneration.main.QMessageBox.warning"
        ) as warning:
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)

        self.assertIn("已找到", window.lbl_mapi_key.text())
        self.assertIn("Windows 注册表", window.lbl_mapi_key.text())
        self.assertNotIn(
            "registry-key-0123456789-abcdef", window.lbl_mapi_key.text()
        )
        warning.assert_not_called()

    def test_missing_key_at_startup_shows_guidance_without_popup(self):
        from src.CoordinateGeneration.main import JointWindow

        status = MapiKeyStatus(
            available=False,
            source="missing",
            guidance="请先打开 MIDAS Civil NX 并点 Apps > Connect",
        )
        with patch(
            "src.CoordinateGeneration.main.inspect_mapi_key",
            return_value=status,
        ), patch(
            "src.CoordinateGeneration.main.QMessageBox.warning"
        ) as warning:
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)

        self.assertIn("未找到", window.lbl_mapi_key.text())
        self.assertIn("Apps > Connect", window.lbl_mapi_key.text())
        warning.assert_not_called()

    def test_refresh_key_retries_failed_preparation_without_restart(self):
        from src.CoordinateGeneration.main import JointWindow

        missing = MapiKeyStatus(
            available=False,
            source="missing",
            guidance="请先打开 MIDAS 并 Connect",
        )
        available = MapiKeyStatus(
            available=True, source="registry", masked_key="abcd...wxyz"
        )
        with patch(
            "src.CoordinateGeneration.main.inspect_mapi_key",
            return_value=missing,
        ) as inspect_key, patch(
            "src.CoordinateGeneration.main.QMessageBox.warning"
        ):
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)
            window._model_path = Path("C:/models/bridge.mcb")
            window._model_ready = False
            inspect_key.return_value = available
            with patch.object(window, "_start_midas_preparation") as prepare:
                window._on_refresh_mapi_key()

        prepare.assert_called_once_with(window._model_path)
        self.assertIn("已找到", window.lbl_mapi_key.text())

    def test_refresh_key_does_not_retry_when_busy(self):
        from src.CoordinateGeneration.main import JointWindow

        available = MapiKeyStatus(
            available=True, source="registry", masked_key="abcd...wxyz"
        )
        with patch(
            "src.CoordinateGeneration.main.inspect_mapi_key",
            return_value=available,
        ):
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)
            window._model_path = Path("C:/models/bridge.mcb")
            window._model_ready = False
            window._m4_busy = True
            with patch.object(window, "_start_midas_preparation") as prepare:
                window._on_refresh_mapi_key()

        prepare.assert_not_called()

    def test_refresh_key_retries_unfinished_m4_task(self):
        from src.CoordinateGeneration.main import JointWindow

        available = MapiKeyStatus(
            available=True, source="registry", masked_key="abcd...wxyz"
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "src.CoordinateGeneration.main.inspect_mapi_key",
            return_value=available,
        ):
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)
            window._model_ready = True
            window._last_m4_task = ("T-QUEUED", directory)
            with patch.object(window, "_start_m4") as start:
                window._on_refresh_mapi_key()

        start.assert_called_once_with("T-QUEUED", directory)

    def test_refresh_key_does_not_retry_task_with_final_response(self):
        from src.CoordinateGeneration.main import JointWindow

        available = MapiKeyStatus(
            available=True, source="registry", masked_key="abcd...wxyz"
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "src.CoordinateGeneration.main.inspect_mapi_key",
            return_value=available,
        ):
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)
            (Path(directory) / response_filename("T-DONE")).write_text(
                "{}", encoding="utf-8"
            )
            window._model_ready = True
            window._last_m4_task = ("T-DONE", directory)
            with patch.object(window, "_start_m4") as start:
                window._on_refresh_mapi_key()

        start.assert_not_called()

    def test_refresh_key_retries_queued_task_while_auto_waiting(self):
        from src.CoordinateGeneration.main import JointWindow

        available = MapiKeyStatus(
            available=True, source="registry", masked_key="abcd...wxyz"
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "src.CoordinateGeneration.main.inspect_mapi_key",
            return_value=available,
        ):
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)
            window._model_ready = True
            window._last_m4_task = ("T-QUEUED", directory)
            window._auto = Mock()
            window._auto.is_running.return_value = True
            with patch.object(window, "_start_m4") as start:
                window._on_refresh_mapi_key()

        start.assert_called_once_with("T-QUEUED", directory)

    def test_starting_m4_remembers_task_for_recovery(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        with tempfile.TemporaryDirectory() as directory:
            model = Path(directory) / "bridge.mcb"
            model.write_bytes(b"not-a-real-model")
            window._model_path = model.resolve()
            window._model_ready = True
            with patch.object(
                window, "_ensure_permanent_pier_check", return_value=True
            ), patch.object(window._controller, "start", return_value=True):
                self.assertTrue(window._start_m4("T-SUBMITTED", directory))

        self.assertEqual(window._last_m4_task, ("T-SUBMITTED", directory))

    def test_preparation_completion_retries_queued_m4_task(self):
        from src.CoordinateGeneration.main import JointWindow

        with tempfile.TemporaryDirectory() as directory, patch(
            "src.CoordinateGeneration.main.inspect_mapi_key",
            return_value=MapiKeyStatus(
                available=True, source="registry", masked_key="abcd...wxyz"
            ),
        ):
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)
            window._last_m4_task = ("T-QUEUED", directory)
            window._m4_retry_pending = True
            with patch.object(window, "_start_m4") as start:
                window._on_prepare_completed("C:/models/bridge.mcb")

        start.assert_called_once_with("T-QUEUED", directory)

    def test_refresh_key_warns_again_when_key_still_missing(self):
        from src.CoordinateGeneration.main import JointWindow

        missing = MapiKeyStatus(
            available=False,
            source="missing",
            guidance="请先打开 MIDAS Civil NX 并点 Apps > Connect",
        )
        with patch(
            "src.CoordinateGeneration.main.inspect_mapi_key",
            return_value=missing,
        ), patch(
            "src.CoordinateGeneration.main.QMessageBox.warning"
        ) as warning:
            window = JointWindow()
            self.addCleanup(window.monitor_tab._poller.shutdown)
            window._on_refresh_mapi_key()

        warning.assert_called_once()
        self.assertIn("未找到", window.lbl_mapi_key.text())

    def test_closing_window_clears_registry_mapi_key(self):
        from PyQt5.QtGui import QCloseEvent
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        event = QCloseEvent()
        with patch(
            "src.CoordinateGeneration.main.clear_stored_mapi_key",
            return_value=True,
        ) as clear_key:
            window.closeEvent(event)

        clear_key.assert_called_once()
        self.assertTrue(event.isAccepted())

    def test_refused_close_dialog_cancel_keeps_window_and_key(self):
        from PyQt5.QtGui import QCloseEvent
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window._auto = Mock()
        window._auto.is_running.return_value = True
        event = QCloseEvent()
        with patch.object(
            window, "_ask_close_with_background", return_value="cancel"
        ) as ask, patch(
            "src.CoordinateGeneration.main.clear_stored_mapi_key"
        ) as clear_key:
            window.closeEvent(event)

        ask.assert_called_once()
        clear_key.assert_not_called()
        self.assertFalse(event.isAccepted())
        self.assertFalse(window._close_when_idle)

    def test_close_terminate_stops_background_and_accepts(self):
        from PyQt5.QtGui import QCloseEvent
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window._auto = Mock()
        window._auto.is_running.return_value = True
        event = QCloseEvent()

        def fake_terminate():
            window._auto.is_running.return_value = False

        with patch.object(
            window, "_ask_close_with_background", return_value="terminate"
        ) as ask, patch.object(
            window, "_terminate_background", side_effect=fake_terminate
        ) as terminate, patch(
            "src.CoordinateGeneration.main.clear_stored_mapi_key",
            return_value=True,
        ) as clear_key:
            window.closeEvent(event)

        ask.assert_called_once()
        terminate.assert_called_once()
        clear_key.assert_called_once()
        self.assertTrue(event.isAccepted())

    def test_close_wait_flag_auto_closes_when_background_idle(self):
        from PyQt5.QtGui import QCloseEvent
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window._auto = Mock()
        window._auto.is_running.return_value = True
        event = QCloseEvent()
        with patch.object(
            window, "_ask_close_with_background", return_value="wait"
        ), patch("src.CoordinateGeneration.main.clear_stored_mapi_key") as clear:
            window.closeEvent(event)

        self.assertFalse(event.isAccepted())
        self.assertTrue(window._close_when_idle)
        clear.assert_not_called()

        window._auto.is_running.return_value = False
        with patch.object(window, "close") as close_mock:
            window._maybe_close_when_idle()

        close_mock.assert_called_once()
        self.assertFalse(window._close_when_idle)

    def test_terminate_background_cancels_m4_and_clears_pending(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window._auto = Mock()
        window._auto.is_running.return_value = True
        window._pending_task = ("T-X", "unused")
        window._m4_cancelled_task = "T-X"
        window._auto_timeout.start()
        window._pending_retry.start()
        with patch.object(window._controller, "cancel") as cancel, patch.object(
            window.monitor_tab, "freeze_polling"
        ) as freeze:
            window._terminate_background()

        window._auto.stop.assert_called_once()
        cancel.assert_called_once()
        freeze.assert_called_once()
        self.assertIsNone(window._pending_task)
        self.assertIsNone(window._m4_cancelled_task)
        self.assertFalse(window._auto_timeout.isActive())
        self.assertFalse(window._pending_retry.isActive())

    def test_terminate_background_skips_m4_cancel_in_mock_mode(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window.cb_mock_a.setChecked(True)
        window._auto = Mock()
        window._auto.is_running.return_value = True
        with patch.object(window._controller, "cancel") as cancel, patch.object(
            window.monitor_tab, "freeze_polling"
        ):
            window._terminate_background()

        window._auto.stop.assert_called_once()
        cancel.assert_not_called()

    def test_pause_cancels_inflight_m4_and_resume_resubmits_same_task(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp) / "bridge.mcb"
            model.write_bytes(b"model")
            window._model_path = model.resolve()
            window._model_ready = True
            exchange = str(Path(tmp) / "exchange")
            window._auto = Mock()
            window._auto.current_task_id = "T1-G000"
            window._auto.exchange_dir = exchange
            window._auto.is_running.return_value = True
            window._controller._worker = object()  # 模拟 M4 线程仍在计算
            with patch.object(window._controller, "cancel") as cancel, patch.object(
                window.monitor_tab, "freeze_polling"
            ), patch.object(window.monitor_tab, "resume_polling"):
                window._on_auto_pause_clicked(True)

            window._auto.pause.assert_called_once()
            cancel.assert_called_once()
            self.assertEqual(window._m4_cancelled_task, "T1-G000")
            self.assertIsNone(window._pending_task)

            with patch.object(window, "_start_m4", return_value=True) as start:
                window._on_auto_pause_clicked(False)

            window._auto.resume.assert_called_once()
            # M4 线程尚未退完：先排队，退出后补交同一 task 断点续算
            self.assertEqual(window._pending_task, ("T1-G000", exchange))
            self.assertEqual(start.call_count, 0)

            window._controller._worker = None
            with patch.object(window, "_start_m4", return_value=True) as start2:
                window._on_busy_changed(False)

            start2.assert_called_once_with("T1-G000", exchange)
            self.assertIsNone(window._pending_task)

    def test_resume_submits_cancelled_task_immediately_when_idle(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            window._auto = Mock()
            window._auto.current_task_id = "T2-G001"
            window._auto.exchange_dir = tmp
            window._auto.is_running.return_value = True
            window._m4_cancelled_task = "T2-G001"
            with patch.object(window, "_start_m4", return_value=True) as start:
                window._resubmit_cancelled_m4()

        start.assert_called_once_with("T2-G001", tmp)
        self.assertIsNone(window._m4_cancelled_task)

    def test_resume_skips_resubmit_when_response_already_written(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        with tempfile.TemporaryDirectory() as tmp:
            exchange = Path(tmp) / "exchange"
            exchange.mkdir()
            (exchange / response_filename("T3-G002")).write_text(
                "{}", encoding="utf-8")
            window._auto = Mock()
            window._auto.current_task_id = "T3-G002"
            window._auto.exchange_dir = str(exchange)
            window._auto.is_running.return_value = True
            window._m4_cancelled_task = "T3-G002"
            with patch.object(window, "_start_m4") as start:
                window._resubmit_cancelled_m4()

        start.assert_not_called()
        self.assertIsNone(window._m4_cancelled_task)

    def test_pause_does_not_cancel_controller_in_mock_mode(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window.cb_mock_a.setChecked(True)
        window._auto = Mock()
        window._auto.current_task_id = "T-MOCK-G000"
        window._auto.exchange_dir = "unused"
        window._auto.is_running.return_value = True
        window._controller._worker = object()
        with patch.object(window._controller, "cancel") as cancel, patch.object(
            window.monitor_tab, "freeze_polling"
        ):
            window._on_auto_pause_clicked(True)

        cancel.assert_not_called()
        self.assertIsNone(window._m4_cancelled_task)

    def test_flush_pending_task_discards_queue_when_auto_not_running(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window._auto = Mock()
        window._auto.is_running.return_value = False
        window._pending_task = ("T-P", "unused")
        window._pending_retry.start()
        with patch.object(window, "_start_pending_task") as start:
            window._flush_pending_task()

        start.assert_not_called()
        self.assertIsNone(window._pending_task)
        self.assertFalse(window._pending_retry.isActive())

    def test_stop_cancels_inflight_m4_and_clears_pending(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window._auto = Mock()
        window._auto.is_running.return_value = True
        window._controller._worker = object()
        window._pending_task = ("T-N", "unused")
        window._pending_retry.start()
        with patch.object(window._controller, "cancel") as cancel, patch.object(
            window.monitor_tab, "freeze_polling"
        ):
            window._on_auto_stop_clicked()

        window._auto.stop.assert_called_once()
        cancel.assert_called_once()
        self.assertIsNone(window._pending_task)
        self.assertIsNone(window._m4_cancelled_task)
        self.assertFalse(window._pending_retry.isActive())


if __name__ == "__main__":
    unittest.main(verbosity=2)
