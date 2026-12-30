# -*- coding: utf-8 -*-
"""一键自动优化编排器测试：状态机、早停、三方案推荐与 UI 接入。

全程使用 scripts/mock_a_side.py 作为 A 侧响应源，无需真实 MIDAS。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtCore import QEventLoop, QTimer  # noqa: E402
from PyQt5.QtWidgets import QApplication, QMessageBox  # noqa: E402

from src.CoordinateGeneration.grid_modeling.grid_model import (  # noqa: E402
    GridModel, support_spacing_stats,
)
from src.CoordinateGeneration.optimization.ga import (  # noqa: E402
    GeneticSolver, Individual, check_layout,
)
from src.CoordinateGeneration.optimization.orchestrator import (  # noqa: E402
    STATE_FAILED, STATE_FINISHED, STATE_IDLE, STATE_PAUSED, STATE_WAIT_A,
    OptimizationController, choose_recommendations, early_stop_reason,
    scheme_dict, select_preferred_candidate,
)
from src.CoordinateGeneration.monitoring.progress_model import (  # noqa: E402
    build_snapshot,
)
from scripts import mock_a_side  # noqa: E402

PERMANENTS = [
    {"x": 30.0, "y": 0.0, "pier_type": "permanent"},
    {"x": 60.0, "y": 0.0, "pier_type": "permanent"},
]
ANCHORS = [0.5, 30.0, 60.0, 119.5]


def build_solver(seed=42, max_gen=8, pop_size=10):
    grid = GridModel(0.0, -30.0, 120.0, 60.0, grid_size=1.0)
    for j in range(2, 12):
        grid.set_cell(30, j, True)
    params = dict(
        pop_size=pop_size, max_gen=max_gen, min_spacing=10.0,
        n_min=2, n_max=12, spacing_tol=2.0, y_amp=15.8, seed=seed,
    )
    return GeneticSolver(grid, ga=params, permanent_piers=PERMANENTS)


def make_mock_submit(fail_rate=0.1):
    counter = {"n": 0}

    def submit(task_id, request, exchange_dir):
        counter["n"] += 1
        mock_a_side.main([
            "--exchange-dir", str(exchange_dir),
            "--task-id", task_id,
            "--interval", "0.01",
            "--per-tick", "100",
            "--fail-rate", str(fail_rate),
            "--seed", str(counter["n"] + 7),
        ])
        return True

    submit.counter = counter
    return submit


class TestEarlyStop(unittest.TestCase):
    def test_triggers_when_improvement_below_threshold(self):
        history = [100.0 - 0.001 * i for i in range(7)]
        reason = early_stop_reason(history, patience=5, rel_tol=0.005)
        self.assertIsNotNone(reason)
        self.assertIn("连续 5 代", reason)

    def test_no_stop_when_clear_improvement(self):
        history = [100.0 - 2.0 * i for i in range(7)]
        self.assertIsNone(early_stop_reason(history, patience=5, rel_tol=0.005))

    def test_no_stop_with_too_few_generations(self):
        self.assertIsNone(early_stop_reason([10.0, 10.0], patience=5))


class TestRecommendations(unittest.TestCase):
    def test_always_three_labelled_schemes(self):
        front = [
            Individual([2.0, 12.0, 22.0], 15.8, fitness=50.0),
            Individual([2.0, 12.0, 22.0, 32.0, 42.0], 15.8, fitness=20.0),
        ]
        items = choose_recommendations(front, front[1], front[0])
        self.assertEqual([label for label, _, _ in items],
                         ["推荐方案", "力学最优", "支墩最少"])
        self.assertTrue(all(ind is not None for _, ind, _ in items))

    def test_preferred_picks_fewest_piers_within_fitness_tolerance(self):
        # 力学最优 20.0 / 10 墩；接近最优 20.1 / 6 墩；差太多 25.0 / 4 墩
        best = Individual([2.0 + 10 * i for i in range(5)], 15.8,
                          fitness=20.0, feasible=True)   # 10 墩
        near = Individual([2.0 + 10 * i for i in range(3)], 15.8,
                          fitness=20.1, feasible=True)   # 6 墩
        far = Individual([2.0 + 10 * i for i in range(2)], 15.8,
                         fitness=25.0, feasible=True)    # 4 墩
        chosen, reason = select_preferred_candidate(
            [best, near, far], rel_tol=0.01)
        self.assertIs(chosen, near)
        self.assertIn("1.00%", reason)
        # 严格零容差时只能选力学最优
        strict, _ = select_preferred_candidate(
            [best, near, far], rel_tol=0.0)
        self.assertIs(strict, best)

    def test_preferred_excludes_exceeded_individuals(self):
        exceeded = Individual([2.0, 12.0], 15.8,
                              fitness=18.0, feasible=False)
        safe_best = Individual([2.0 + 10 * i for i in range(5)], 15.8,
                               fitness=20.0, feasible=True)
        safe_few = Individual([2.0 + 10 * i for i in range(3)], 15.8,
                              fitness=20.05, feasible=True)
        chosen, reason = select_preferred_candidate(
            [exceeded, safe_best, safe_few], rel_tol=0.01)
        self.assertIs(chosen, safe_few)
        self.assertNotIn("退化", reason)
        # 全部超限时才退化，且理由中明确说明
        chosen2, reason2 = select_preferred_candidate(
            [exceeded], rel_tol=0.01)
        self.assertIs(chosen2, exceeded)
        self.assertIn("退化", reason2)

    def test_scheme_dict_includes_permanents_and_spread(self):
        ind = Individual([2.0, 16.0, 30.0, 44.0, 60.0, 76.0, 90.0, 104.0, 118.0],
                         15.8, fitness=30.0)
        data = scheme_dict("推荐方案", ind, "力学好且墩最少", PERMANENTS, ANCHORS)
        self.assertEqual(len(data["piers"]), ind.pier_count + len(PERMANENTS))
        self.assertGreaterEqual(data["spacing_spread"], 0.0)
        self.assertEqual(data["label"], "推荐方案")


class TestOrchestratorSync(unittest.TestCase):
    def test_full_loop_with_mock_a_side(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            solver = build_solver(max_gen=4)
            submit = make_mock_submit()
            ctrl = OptimizationController(
                solver, exchange_dir=tmp_path, output_dir=tmp_path,
                permanent_piers=PERMANENTS, submit=submit,
                batch_id="TASK-TEST-SYNC", response_timeout_s=30,
            )
            states = []
            ctrl.state_changed.connect(lambda s, m: states.append(s))
            result = ctrl.run_sync(max_generations=3)

            self.assertEqual(ctrl.state, STATE_FINISHED)
            self.assertEqual(result["generations"], 3)
            self.assertEqual([s["label"] for s in result["schemes"]],
                             ["推荐方案", "力学最优", "支墩最少"])
            self.assertEqual(result["fitness_rel_tol"], 0.01)
            self.assertEqual(submit.counter["n"], 3)
            self.assertTrue(ctrl.checkpoint_path.is_file())
            self.assertTrue(ctrl.recommendation_path.is_file())
            self.assertEqual(
                json.loads(ctrl.recommendation_path.read_text(encoding="utf-8"))[
                    "batch_id"], "TASK-TEST-SYNC")
            self.assertIn(STATE_WAIT_A, states)
            self.assertIn(STATE_FINISHED, states)

            for scheme in result["schemes"]:
                xs = scheme["xs"]
                genes = [(x, y) for x in xs for y in (-scheme["a"], scheme["a"])]
                res = check_layout(genes, solver.grid,
                                   min_spacing=solver.min_spacing,
                                   permanent_piers=PERMANENTS)
                self.assertTrue(res["valid"], res["violations"])
                self.assertLessEqual(
                    support_spacing_stats(xs, ANCHORS)["spread"],
                    solver.spacing_tol + 1e-4)

    def test_all_failed_response_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            solver = build_solver(max_gen=4, pop_size=6)
            ctrl = OptimizationController(
                solver, exchange_dir=tmp_path, output_dir=tmp_path,
                permanent_piers=PERMANENTS, submit=make_mock_submit(fail_rate=1.0),
                batch_id="TASK-ALL-FAIL",
            )
            ctrl.run_sync()
            self.assertEqual(ctrl.state, STATE_FAILED)
            self.assertIn("全部计算失败", ctrl.stop_reason)
            self.assertIsNone(ctrl.result)

    def test_final_schemes_keep_traced_case_ids_after_last_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            submit = make_mock_submit(fail_rate=0.0)
            ctrl = OptimizationController(
                build_solver(max_gen=2, pop_size=6),
                exchange_dir=tmp_path,
                output_dir=tmp_path,
                permanent_piers=PERMANENTS,
                submit=submit,
                batch_id="TASK-SCHEME-TRACE",
                response_timeout_s=30,
            )
            result = ctrl.run_sync()

            self.assertIsNotNone(result)
            evaluated = set()
            for path in tmp_path.glob("AnalysisResponse_*.json"):
                if path.name.endswith(".progress.json"):
                    continue
                response = json.loads(path.read_text(encoding="utf-8"))
                evaluated.update(
                    item["case_id"] for item in response.get("results", [])
                    if item.get("status") == "success"
                )
            for scheme in result["schemes"]:
                self.assertTrue(scheme.get("case_id"), scheme.get("label"))
                self.assertIn(
                    scheme["case_id"], evaluated,
                    "{} 指向未提交计算的下一代编号 {}".format(
                        scheme.get("label"), scheme.get("case_id")),
                )

    def test_checkpoint_restores_solver_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            solver = build_solver(max_gen=5, pop_size=6)
            ctrl = OptimizationController(
                solver, exchange_dir=tmp_path, output_dir=tmp_path,
                permanent_piers=PERMANENTS, submit=make_mock_submit(),
                batch_id="TASK-CKPT",
            )
            ctrl.run_sync(max_generations=2)
            self.assertEqual(ctrl.solver.gen, 2)
            fresh = build_solver(max_gen=5, pop_size=6)
            ctrl2 = OptimizationController(
                fresh, exchange_dir=tmp_path, output_dir=tmp_path,
                permanent_piers=PERMANENTS, batch_id="TASK-CKPT",
            )
            self.assertTrue(ctrl2.load_checkpoint())
            self.assertEqual(ctrl2.solver.gen, 2)
            self.assertEqual(len(ctrl2.solver.archive), len(solver.archive))


class TestOrchestratorAsync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_snapshot_drives_generation_and_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            solver = build_solver(max_gen=1, pop_size=6)
            solver.pool_warnings = ["第 2 段已放宽为该段不布墩"]
            solver.wide_empty_relaxed = True
            solver._pool_meta = {"empty_segments": [1]}
            submit = make_mock_submit()
            finished = []
            ctrl = OptimizationController(
                solver, exchange_dir=tmp_path, output_dir=tmp_path,
                permanent_piers=PERMANENTS, submit=submit,
                batch_id="TASK-ASYNC",
            )
            ctrl.finished.connect(finished.append)
            ctrl.start_from_generation()
            self.assertEqual(ctrl.state, STATE_WAIT_A)
            self.assertEqual(ctrl.current_task_id, "TASK-ASYNC-G000")
            snapshot = build_snapshot(
                ctrl.current_task_id, tmp_path, ctrl.fitness_config)
            self.assertTrue(snapshot.found_response)
            ctrl.on_snapshot(snapshot)
            self.assertEqual(ctrl.state, STATE_FINISHED)
            self.assertEqual(len(finished), 1)
            self.assertEqual(len(finished[0]["schemes"]), 3)
            self.assertEqual(
                finished[0]["pool_warnings"], solver.pool_warnings)
            self.assertTrue(
                finished[0]["relaxation"]["wide_empty_relaxed"])
            self.assertEqual(finished[0]["relaxation"]["empty_segments"], [1])

    def test_pause_blocks_next_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            solver = build_solver(max_gen=5, pop_size=6)
            submit = make_mock_submit()
            ctrl = OptimizationController(
                solver, exchange_dir=tmp_path, output_dir=tmp_path,
                permanent_piers=PERMANENTS, submit=submit,
                batch_id="TASK-PAUSE",
            )
            ctrl.start_from_generation()
            ctrl.pause()
            self.assertEqual(ctrl.state, STATE_PAUSED)
            snapshot = build_snapshot(
                ctrl.current_task_id, tmp_path, ctrl.fitness_config)
            ctrl.on_snapshot(snapshot)
            self.assertEqual(ctrl.state, STATE_PAUSED)
            self.assertEqual(solver.gen, 0)
            ctrl.stop()
            self.assertEqual(ctrl.state, STATE_IDLE)


class TestUIIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_button_text_and_auto_controls(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.assertEqual(window.grid_tab.b_ga_init.text(), "⑦ 开始自动优化")
        self.assertTrue(window.grid_tab.auto_optimize_enabled)
        self.assertTrue(window.b_auto_pause.isEnabled() is False)
        self.assertTrue(window.b_auto_stop.isEnabled() is False)
        payload = {
            "generations": 5,
            "stop_reason": "连续 5 代最优改善 < 0.50%",
            "recommendation_path": "exports/Recommended_X.json",
            "schemes": [
                {"label": "推荐方案", "pier_count": 8, "fitness": 12.3,
                 "spacing_spread": 1.2, "indicators": {}},
                {"label": "力学最优", "pier_count": 10, "fitness": 11.1,
                 "spacing_spread": 1.5, "indicators": {}},
                {"label": "支墩最少", "pier_count": 6, "fitness": 15.0,
                 "spacing_spread": 1.8, "indicators": {}},
            ],
        }
        window.monitor_tab.set_recommendation(payload)
        self.assertFalse(window.monitor_tab.reco_group.isHidden())
        self.assertEqual(len(window.monitor_tab.reco_cards), 3)
        self.assertEqual(window.monitor_tab.reco_compare.rowCount(), 6)
        self.assertNotIn("推荐方案已写入", window.monitor_tab.lbl_reco_reason.text())

    def test_terminal_auto_states_freeze_monitor_polling(self):
        """优化完成 / 失败 / 暂停 / 停止后停止监控页轮询，更新时间不再跳动。"""
        from unittest import mock
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        with mock.patch.object(window.monitor_tab, "freeze_polling") as freeze, \
                mock.patch.object(window.monitor_tab, "resume_polling") as resume:
            window._auto = mock.Mock()
            window._auto_timeout = mock.Mock()

            window._on_auto_pause_clicked(True)
            freeze.assert_called_once()
            freeze.reset_mock()
            window._on_auto_pause_clicked(False)
            resume.assert_called_once()

            window._on_auto_stop_clicked()
            freeze.assert_called_once()
            freeze.reset_mock()

            with mock.patch("src.CoordinateGeneration.main.QMessageBox.warning"):
                window._on_auto_failed("模拟失败")
            freeze.assert_called_once()
            freeze.reset_mock()

            window._auto.recommendation_path = "exports/Recommended_X.json"
            with mock.patch("src.CoordinateGeneration.main.QMessageBox.information"):
                window._on_auto_finished(
                    {"generations": 1, "stop_reason": "测试", "schemes": []})
            freeze.assert_called_once()

    def test_auto_submit_switches_monitor_to_new_generation(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        calls = []
        window._start_m4 = lambda *a: (calls.append(a), True)[1]
        with tempfile.TemporaryDirectory() as tmp:
            window._auto_submit("T-NEXT-G001", {}, tmp)
            self.assertEqual(window.monitor_tab._poller._task_id, "T-NEXT-G001")
            self.assertEqual(calls[0][0], "T-NEXT-G001")

    def test_busy_m4_window_queues_and_flushes_next_generation(self):
        """真实模式下 M4 尚未退出时，下一代请求会排队并在空闲后补交。"""
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        calls = []
        window._start_m4 = lambda *a: (calls.append(a), True)[1]
        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp) / "bridge.mcb"
            model.write_bytes(b"model")
            window._model_path = model.resolve()
            window._model_ready = True
            window._controller._worker = object()  # busy 属性只读，模拟 M4 仍忙
            window._auto_submit("T-QUEUED-G001", {}, tmp)
            self.assertEqual(calls, [])
            self.assertEqual(window._pending_task, ("T-QUEUED-G001", tmp))
            window._controller._worker = None
            window._on_busy_changed(False)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "T-QUEUED-G001")
            self.assertIsNone(window._pending_task)
            self.assertFalse(window._pending_retry.isActive())

    def test_fitness_tol_spinbox_and_controller_wiring(self):
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.assertAlmostEqual(window.grid_tab.sp_fitness_tol.value(), 1.0)
        self.assertAlmostEqual(
            window.grid_tab._collect_ga_params()["fitness_rel_tol"], 0.01)
        window.grid_tab.sp_fitness_tol.setValue(2.5)
        self.assertAlmostEqual(
            window.grid_tab._collect_ga_params()["fitness_rel_tol"], 0.025)

    def test_mock_mode_runs_full_loop_without_midas(self):
        """勾选模拟 A 侧后，界面内应自动跑完多代并输出三方案，无需 .mcb。"""
        from unittest.mock import patch
        from src.CoordinateGeneration.main import JointWindow
        from src.CoordinateGeneration.optimization.exchange_bridge import (
            export_analysis_request, request_filename,
        )

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        window.monitor_tab._poller.interval_ms = 100
        window.cb_mock_a.setChecked(True)
        self.assertFalse(window.b_detect_model.isEnabled())
        self.assertEqual(window.cb_mock_a.text(), "程序模拟测试")
        from PyQt5.QtWidgets import QLabel
        self.assertEqual(
            window.findChild(QLabel, "lbl_app_title").text(), "顶推临时支墩设计优化软件")
        top_layout = window.lbl_midas.parentWidget().layout()
        self.assertLess(top_layout.indexOf(window.lbl_midas),
                        top_layout.indexOf(window.lbl_model))
        self.assertTrue(window.lbl_midas.isHidden())
        self.assertEqual(window.lbl_midas.text(), "")
        self.assertIn("程序模拟测试", window.lbl_model.text())
        window.cb_mock_a.setChecked(False)
        self.assertFalse(window.lbl_midas.isHidden())
        window.cb_mock_a.setChecked(True)

        m4_calls = []
        window._start_m4 = lambda *a, **k: (m4_calls.append(a), False)[1]

        grid = GridModel(0.0, -30.0, 120.0, 60.0, grid_size=1.0)
        for j in range(2, 12):
            grid.set_cell(30, j, True)
        window.grid_tab.grid = grid
        perms = [
            {"x": 30.0, "y": 0.0, "pier_type": "permanent"},
            {"x": 60.0, "y": 0.0, "pier_type": "permanent"},
        ]
        # 2 m 容许值下该禁区场景仅 1 种可行结构（去重后只提交 1 个 case，
        # mock 15% 失败率会造成整代全灭）；放宽至 6 m 验证多方案自动闭环。
        params = dict(pop_size=8, max_gen=4, min_spacing=10.0, n_min=2,
                      n_max=12, spacing_tol=6.0, y_amp=15.8, seed=42)
        solver = GeneticSolver(grid, ga=params, permanent_piers=perms)
        window.grid_tab.solver = solver

        with tempfile.TemporaryDirectory() as tmp:
            task_id = "TASK-GA-INIT-MOCK"
            req = solver.export_population(
                generation=0, task_id=task_id, permanent_piers=perms,
                path=str(Path(tmp) / "GA_init.json"))
            export_analysis_request(
                Path(tmp) / request_filename(task_id), req)

            with patch.object(QMessageBox, "information"), \
                    patch.object(QMessageBox, "warning"):
                window._on_population_exported(task_id, tmp)
                loop = QEventLoop()
                timer = QTimer()
                ticks = [0]

                def check():
                    ticks[0] += 1
                    ctrl = window._auto
                    if (ctrl is not None
                            and ctrl.state in (STATE_FINISHED, STATE_FAILED)):
                        loop.quit()
                    elif ticks[0] > 300:
                        loop.quit()

                timer.timeout.connect(check)
                timer.start(100)
                loop.exec_()
                timer.stop()

                ctrl = window._auto
                self.assertIsNotNone(ctrl)
                self.assertEqual(ctrl.state, STATE_FINISHED,
                                 "模拟模式未在时限内完成：{}".format(ctrl.stop_reason))
                self.assertEqual(m4_calls, [])
                self.assertEqual(solver.gen, 4)
                self.assertTrue(ctrl.recommendation_path.is_file())
                payload = json.loads(
                    ctrl.recommendation_path.read_text(encoding="utf-8"))
                self.assertEqual(len(payload["schemes"]), 3)
                self.assertEqual(len(window.monitor_tab.reco_cards), 3)
                requests = list(Path(tmp).glob("AnalysisRequest_*.json"))
                self.assertEqual(len(requests), 4)
                for gen in range(1, 4):
                    self.assertTrue(
                        (Path(tmp) / request_filename(
                            ctrl.task_id_for_gen(gen))).is_file())

    def test_top_progress_shows_deterministic_generation_progress(self):
        from types import SimpleNamespace
        from src.CoordinateGeneration.main import JointWindow

        window = JointWindow()
        self.addCleanup(window.monitor_tab._poller.shutdown)
        self.assertFalse(hasattr(window.monitor_tab, "progress"))
        window._update_auto_progress(STATE_IDLE)
        self.assertEqual(window.progress_auto.value(), 0)
        window._update_auto_progress(STATE_FINISHED)
        self.assertEqual(window.progress_auto.value(), 100)
        window._auto = SimpleNamespace(
            state=STATE_WAIT_A, solver=SimpleNamespace(gen=4, max_gen=10))
        window._update_auto_progress(STATE_WAIT_A)
        self.assertEqual(window.progress_auto.value(), 30)


if __name__ == "__main__":
    unittest.main()
