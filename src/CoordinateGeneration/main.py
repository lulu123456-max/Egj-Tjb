# -*- coding: utf-8 -*-
"""合作开发版主程序入口：B 侧生成坐标，A 侧按 MIDAS 当前模型自动执行 M4。"""

import os
import sys
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402
from src.CoordinateGeneration.ui_theme import apply_theme  # noqa: E402

configure_qt_environment()

from PyQt5.QtCore import QThread, QTimer, pyqtSignal  # noqa: E402
from PyQt5.QtGui import QFont, QIcon  # noqa: E402
from PyQt5.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel,
    QMessageBox, QProgressBar, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from src.CoordinateGeneration.grid_modeling.grid_widget import GridTab  # noqa: E402
from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab  # noqa: E402
from src.CoordinateGeneration.optimization.orchestrator import (  # noqa: E402
    OptimizationController, STATE_FINISHED, STATE_FAILED, STATE_IDLE,
    STATE_PAUSED,
)
from src.midas_opt.launch_gui import (  # noqa: E402
    M4AutoRunner, MidasPrepareWorker, resolve_model_path,
)
from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.launch_geometry import ModelLaunchProfile  # noqa: E402
from src.midas_opt.launch_stage_plan import (  # noqa: E402
    permanent_pier_warning as check_permanent_pier_warning,
)
from src.midas_opt.midas_desktop import (  # noqa: E402
    find_current_model,
    open_or_focus_midas,
)
from src.midas_opt.mct_doc import MctDocument  # noqa: E402
from src.midas_opt.midas_session import log_event  # noqa: E402


class _MockSideWorker(QThread):
    """后台运行 mock_a_side.py 模拟 A 侧，按 task_id 精确写回一代响应。"""

    failed = pyqtSignal(str)

    def __init__(self, task_id, exchange_dir, parent=None):
        super().__init__(parent)
        self.task_id = str(task_id)
        self.exchange_dir = str(exchange_dir)
        self.interval = 0.2
        self.per_tick = 20
        self.fail_rate = 0.15

    def run(self):
        import contextlib
        import io
        try:
            from scripts import mock_a_side
            with contextlib.redirect_stdout(io.StringIO()):
                mock_a_side.main([
                    "--exchange-dir", self.exchange_dir,
                    "--task-id", self.task_id,
                    "--interval", str(self.interval),
                    "--per-tick", str(self.per_tick),
                    "--fail-rate", str(self.fail_rate),
                    "--seed", str(abs(hash(self.task_id)) % 100000),
                ])
        except SystemExit as exc:
            if exc.code:
                self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - 后台线程异常不能抛出
            self.failed.emit(str(exc))


class JointWindow(QWidget):
    """B 的初始种群导出后，自动用 MIDAS 当前模型启动 A 侧 M4。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending_task = None
        self._prepare_worker: MidasPrepareWorker | None = None
        self._m4_busy = False
        self._controller = M4AutoRunner(self)
        self._controller.failed.connect(self._on_m4_failed)
        self._controller.busy_changed.connect(self._on_busy_changed)
        self._auto = None
        self._auto_pending_start = None
        self._mock_worker = None
        self._model_path: Path | None = None
        self._model_ready = False
        self._permanent_check_done = False
        self._auto_timeout = QTimer(self)
        self._auto_timeout.setInterval(5000)
        self._auto_timeout.timeout.connect(self._check_auto_timeout)
        self._pending_retry = QTimer(self)
        self._pending_retry.setInterval(1000)
        self._pending_retry.timeout.connect(self._flush_pending_task)
        self._model_poll_timer = QTimer(self)
        self._model_poll_timer.setInterval(2000)
        self._model_poll_timer.timeout.connect(self._poll_midas_model)
        self._setup_ui()
        QTimer.singleShot(0, self._poll_midas_model)

    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        # ---- 应用顶栏：软件名 / MIDAS 状态 / 当前模型 / 检测与模拟开关 ----
        top_bar = QFrame(self)
        top_bar.setObjectName("top_bar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(12, 8, 12, 8)
        title = QLabel("顶推临时支墩设计优化软件")
        title.setObjectName("lbl_app_title")
        top_layout.addWidget(title)
        top_layout.addStretch(1)
        self.lbl_midas = QLabel("MIDAS：未准备")
        self.lbl_midas.setObjectName("lbl_midas")
        self.lbl_midas.setToolTip("显示 MIDAS 准备与连接状态")
        top_layout.addWidget(self.lbl_midas)
        self.lbl_model = QLabel("正在检测 MIDAS 当前模型…")
        self.lbl_model.setObjectName("lbl_model")
        self.lbl_model.setToolTip(
            "显示 MIDAS 当前打开的基础 .mcb 路径，不支持手工输入或选择文件。"
        )
        top_layout.addWidget(self.lbl_model, 1)
        self.b_detect_model = QPushButton("重新检测 MIDAS 模型")
        self.b_detect_model.setToolTip(
            "读取 MIDAS 当前打开的模型；未打开时请先在 MIDAS 中打开模型。"
        )
        self.b_detect_model.clicked.connect(self._on_detect_model_clicked)
        top_layout.addWidget(self.b_detect_model)
        self.cb_mock_a = QCheckBox("程序模拟测试")
        self.cb_mock_a.setToolTip(
            "勾选后由程序在后台逐代模拟 A 侧计算响应，"
            "用于无 MIDAS 环境下验证自动优化闭环；真实计算请取消勾选。"
        )
        self.cb_mock_a.toggled.connect(self._on_mock_toggled)
        top_layout.addWidget(self.cb_mock_a)
        root.addWidget(top_bar)

        # ---- 全局进度条：自动优化状态 + 进度 + 暂停 / 停止 ----
        status_bar = QFrame(self)
        status_bar.setObjectName("status_bar")
        status_layout = QHBoxLayout(status_bar)
        status_layout.setContentsMargins(12, 5, 12, 5)
        self.lbl_auto_state = QLabel("自动优化：未开始")
        self.lbl_auto_state.setObjectName("lbl_auto_state")
        status_layout.addWidget(self.lbl_auto_state)
        self.progress_auto = QProgressBar(self)
        self.progress_auto.setRange(0, 100)
        self.progress_auto.setValue(0)
        self.progress_auto.setTextVisible(False)
        self.progress_auto.setFixedHeight(8)
        status_layout.addWidget(self.progress_auto, 1)
        self.b_auto_pause = QPushButton("暂停自动优化")
        self.b_auto_pause.setCheckable(True)
        self.b_auto_pause.setEnabled(False)
        self.b_auto_pause.clicked.connect(self._on_auto_pause_clicked)
        status_layout.addWidget(self.b_auto_pause)
        self.b_auto_stop = QPushButton("停止自动优化")
        self.b_auto_stop.setEnabled(False)
        self.b_auto_stop.clicked.connect(self._on_auto_stop_clicked)
        status_layout.addWidget(self.b_auto_stop)
        root.addWidget(status_bar)

        self.tabs = QTabWidget()
        self.grid_tab = GridTab()
        self.grid_tab.auto_optimize_enabled = True
        self.monitor_tab = MonitorTab()
        self.tabs.addTab(self.grid_tab, "① 建模与坐标生成")
        self.tabs.addTab(self.monitor_tab, "② 数据交换与计算进度")
        root.addWidget(self.tabs, 1)

        self.grid_tab.population_exported.connect(self._on_population_exported)
        self.monitor_tab.snapshot_ready.connect(self._on_auto_snapshot)
        self.monitor_tab.enter_midas_requested.connect(
            self._on_enter_midas_requested)
        self.setWindowTitle("顶推临时支墩设计优化软件")
        self.setWindowIcon(_app_icon())
        self.resize(1440, 900)

    def _set_model_message(self, message: str, tooltip: str | None = None):
        self.lbl_model.setText(message)
        self.lbl_model.setToolTip(tooltip or message)

    def _preparing_model(self) -> bool:
        return (
            self._prepare_worker is not None
            and self._prepare_worker.isRunning()
        )

    def _start_midas_preparation(self, model_path):
        if self._preparing_model():
            return
        try:
            model = resolve_model_path(model_path)
        except Exception as exc:  # noqa: BLE001 - 路径/后缀错误
            self._set_model_message(str(exc))
            QMessageBox.warning(self, "模型无效", str(exc))
            return
        self._model_path = model
        self._model_ready = False
        self._model_poll_timer.stop()
        self._set_model_message(str(model), str(model))
        self.lbl_midas.setText("MIDAS：正在启动/打开模型…")
        self.lbl_midas.setVisible(True)
        log_event("MIDAS 当前模型：{}，开始准备".format(model))
        self._refresh_model_controls()
        worker = MidasPrepareWorker(model, parent=self)
        self._prepare_worker = worker
        worker.log.connect(self._on_prepare_log)
        worker.completed.connect(self._on_prepare_completed)
        worker.failed.connect(self._on_prepare_failed)
        worker.finished.connect(self._on_prepare_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        self._refresh_model_controls()

    def _on_prepare_log(self, message: str):
        log_event(message)

    def _on_prepare_completed(self, _model_path: str):
        self._model_ready = True
        self.lbl_midas.setText("MIDAS：模型已打开")
        self.lbl_midas.setVisible(True)
        self._refresh_model_controls()
        self._start_pending_task()

    def _on_prepare_failed(self, message: str):
        self._model_ready = False
        self.lbl_midas.setText("MIDAS：准备失败")
        self.lbl_midas.setVisible(True)
        QMessageBox.warning(self, "MIDAS 自动准备失败", message)

    def _on_prepare_finished(self):
        worker = self.sender()
        if worker is self._prepare_worker:
            self._prepare_worker = None
        self._refresh_model_controls()

    def _refresh_model_controls(self):
        preparing = self._preparing_model()
        mock_mode = self.cb_mock_a.isChecked()
        self.b_detect_model.setEnabled(
            not (mock_mode or self._m4_busy or preparing))
        if mock_mode:
            self.lbl_midas.setText("")
            self.lbl_midas.setVisible(False)

    def _on_mock_toggled(self, checked: bool):
        if checked:
            self._model_poll_timer.stop()
            self._set_model_message("程序模拟测试：不读取 MIDAS 模型")
            self.lbl_midas.setText("")
            self.lbl_midas.setVisible(False)
        elif self._model_ready and self._model_path is not None:
            self._set_model_message(str(self._model_path))
            self.lbl_midas.setText("MIDAS：模型已打开")
            self.lbl_midas.setVisible(True)
        else:
            self._set_model_message("正在检测 MIDAS 当前模型…")
            self.lbl_midas.setText("MIDAS：未准备")
            self.lbl_midas.setVisible(True)
            if self._model_path is None:
                QTimer.singleShot(0, self._poll_midas_model)
        self._refresh_model_controls()

    def _on_mock_failed(self, message: str):
        log_event("程序模拟测试失败：{}".format(message))

    def _on_mock_finished(self, worker: _MockSideWorker):
        if worker is self._mock_worker:
            self._mock_worker = None

    def _submit_generation(self, task_id: str, exchange_dir) -> bool:
        """按当前模式提交一代 A 侧计算：真实 MIDAS 或本地 mock。"""
        if self.cb_mock_a.isChecked():
            if self._mock_worker is not None and self._mock_worker.isRunning():
                return False
            worker = _MockSideWorker(task_id, exchange_dir, parent=self)
            worker.failed.connect(self._on_mock_failed)
            worker.finished.connect(
                lambda _w=worker: self._on_mock_finished(_w))
            self._mock_worker = worker
            worker.start()
            return True
        return self._start_m4(task_id, exchange_dir)

    def _on_detect_model_clicked(self):
        if self.cb_mock_a.isChecked():
            return
        if self._m4_busy or self._preparing_model():
            QMessageBox.information(
                self, "MIDAS 模型检测",
                "当前正在准备 MIDAS 或执行 M4 计算，请稍后再重新检测。",
            )
            return
        found = self._poll_midas_model(show_prompt=True)
        if not found and self._model_path is None:
            self._model_poll_timer.start()

    def _poll_midas_model(self, show_prompt: bool = False) -> bool:
        if self.cb_mock_a.isChecked():
            self._model_poll_timer.stop()
            return False
        if self._m4_busy or self._preparing_model():
            return False
        if self._model_path is not None and not show_prompt:
            self._model_poll_timer.stop()
            return self._model_ready

        status = find_current_model()
        if status.path is None:
            if self._model_ready and self._model_path is not None:
                if show_prompt:
                    QMessageBox.information(
                        self, "MIDAS 当前模型",
                        "{}\n继续使用已准备模型：{}".format(
                            status.message, self._model_path),
                    )
                return False
            self._set_model_message(status.message)
            self.lbl_midas.setText("MIDAS：未准备")
            if show_prompt:
                QMessageBox.information(
                    self, "等待 MIDAS 模型",
                    "{}\n\n可在“② 数据交换与计算进度”点击“进入Midas”，"
                    "在 MIDAS 中打开模型后会自动检测。".format(status.message),
                )
            return False

        path = status.path
        if self._model_ready and self._model_path == path:
            self._set_model_message(str(path), str(path))
            self.lbl_midas.setText("MIDAS：模型已打开")
            self._model_poll_timer.stop()
            return True
        if not self._preparing_model():
            log_event(status.message)
            self._set_model_message(str(path), str(path))
            self._start_midas_preparation(path)
        return True

    def _on_enter_midas_requested(self):
        if self._model_path is None and not self.cb_mock_a.isChecked():
            self._model_poll_timer.start()
        try:
            action = open_or_focus_midas()
        except Exception as exc:  # noqa: BLE001 - 启动失败交给界面
            log_event("进入 MIDAS 失败：{}".format(exc))
            QMessageBox.warning(self, "打开 MIDAS 失败", str(exc))
            return
        log_event(action.message)
        if not self._model_ready:
            self.lbl_midas.setText("MIDAS：{}".format(action.message))
            if self._model_path is None:
                self._set_model_message(action.message)
        if self._model_path is None and not self.cb_mock_a.isChecked():
            QTimer.singleShot(1000, self._poll_midas_model)

    def _permanent_pier_warning(self) -> str | None:
        """一次性检查当前模型几何与 B 永久墩跨距；读取同目录 .mct。"""

        model_path = self._model_path
        grid = self.grid_tab.grid
        if model_path is None or grid is None or not grid.permanent_piers:
            return None
        mct_path = model_path.with_suffix(".mct")
        if not mct_path.is_file():
            log_event(f"永久墩校验跳过：未找到同名 .mct：{mct_path}")
            return None
        try:
            model = MctDocument.read(mct_path)
            piers = [
                Pier(x=float(x), y=float(y), pier_type="permanent")
                for x, y in grid.permanent_piers
            ]
            profile = ModelLaunchProfile.load(model_path)
            warning = check_permanent_pier_warning(
                model, piers, profile=profile, launch_direction=(1.0, 0.0)
            )
        except Exception as exc:  # noqa: BLE001 - 校验失败不能阻断建模页
            log_event(f"永久墩校验失败：{type(exc).__name__}: {exc}")
            return None
        if warning:
            log_event(f"永久墩参数警告：{warning}")
        return warning

    def _confirm_permanent_pier_warning(self, warning: str) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("永久墩跨距需核实")
        box.setText("永久墩参数超过当前主桥实体边界校验。")
        box.setInformativeText(
            warning
            + "\n\n继续计算：A 仍按永久墩纵向中线和主桥实体中线对齐，"
            "永久墩可能落在主桥外。\n"
            "更改参数：停止本次 A 侧计算，返回建模页核对永久墩坐标或桥长。\n"
            "本次运行后续代不再重复提示。"
        )
        continue_button = box.addButton("继续计算", QMessageBox.AcceptRole)
        change_button = box.addButton("更改参数", QMessageBox.RejectRole)
        box.setDefaultButton(change_button)
        box.exec_()
        return box.clickedButton() is continue_button

    def _ensure_permanent_pier_check(self) -> bool:
        if self._permanent_check_done:
            return True
        warning = self._permanent_pier_warning()
        if warning and not self._confirm_permanent_pier_warning(warning):
            self._pending_task = None
            self.tabs.setCurrentWidget(self.grid_tab)
            log_event("用户选择更改永久墩参数，已停止本次 A 侧计算")
            return False
        self._permanent_check_done = True
        return True

    def _start_m4(self, task_id: str, exchange_dir: str) -> bool:
        if not self._model_ready or self._model_path is None:
            QMessageBox.warning(
                self, "MIDAS 模型未就绪",
                "未检测到 MIDAS 当前打开的模型。请先打开 MIDAS 并打开模型，"
                "然后点击“重新检测 MIDAS 模型”。",
            )
            return False
        try:
            model = resolve_model_path(self._model_path)
        except Exception as exc:  # noqa: BLE001 - 文件/后缀错误
            QMessageBox.warning(self, "模型无效", str(exc))
            return False
        if not self._ensure_permanent_pier_check():
            return False
        started = self._controller.start(task_id, exchange_dir, model)
        if started:
            self._pending_task = None
        return started

    def _on_population_exported(self, task_id: str, exchange_dir: str):
        self._permanent_check_done = False
        if self._model_path is not None and not self._ensure_permanent_pier_check():
            return
        # 建模页与监控页共用同一份用户输入的适应度配置，保证 score 口径一致。
        self.monitor_tab.watch(
            task_id, exchange_dir, self.grid_tab._collect_fitness_config()
        )
        self.tabs.setCurrentWidget(self.monitor_tab)
        if self.cb_mock_a.isChecked():
            self._pending_task = None
            self._try_start_auto(task_id, exchange_dir)
            return
        if self._controller.busy:
            QMessageBox.warning(
                self, "M4 计算中",
                "上一批 M4 计算尚未结束。本次请求已生成，"
                "请等待结束后再生成初始种群。",
            )
            return

        self._pending_task = (task_id, exchange_dir)
        if self._model_ready and self._model_path is not None:
            self._start_pending_task()
            return
        if self._preparing_model():
            return
        if self._model_path is None:
            self._poll_midas_model()
        if self._model_path is None:
            self._model_poll_timer.start()
            QMessageBox.information(
                self, "等待 MIDAS 模型",
                "B 请求已生成并进入监控页。未检测到 MIDAS 当前打开的模型；"
                "请先打开 MIDAS 并打开模型，可在监控页点击“进入Midas”。"
                "检测到模型后会自动准备并开始 A 侧 M4 计算。",
            )
        elif not self._preparing_model() and not self._model_ready:
            QMessageBox.information(
                self, "等待 MIDAS 模型",
                "当前 MIDAS 模型尚未准备成功：{}。"
                "请查看 MIDAS 状态，修正后点击“重新检测 MIDAS 模型”。".format(
                    self._model_path),
            )

    def _start_pending_task(self) -> bool:
        if (
            not self._pending_task
            or self.cb_mock_a.isChecked()
            or self._controller.busy
            or not self._model_ready
            or self._model_path is None
        ):
            return False
        task_id, exchange_dir = self._pending_task
        self._pending_retry.stop()
        self.monitor_tab.watch(
            task_id, exchange_dir, self.grid_tab._collect_fitness_config())
        started = self._start_m4(task_id, exchange_dir)
        if started:
            self._pending_task = None
            self._try_start_auto(task_id, exchange_dir)
        return started

    # ---------------- 一键自动优化 ----------------
    def _try_start_auto(self, task_id: str, exchange_dir: str):
        """首代已提交后启动编排器，接管后续各代闭环。"""
        if (not self.grid_tab.auto_optimize_enabled
                or self.grid_tab.solver is None
                or self._auto is not None and self._auto.is_running()):
            return
        solver = self.grid_tab.solver
        controller = OptimizationController(
            solver,
            exchange_dir=exchange_dir,
            fitness_config=self.grid_tab._collect_fitness_config(),
            permanent_piers=self.grid_tab.grid.permanent_piers_dict(),
            output_dir=Path("exports"),
            submit=self._auto_submit,
            fitness_rel_tol=self.grid_tab._collect_ga_params().get(
                "fitness_rel_tol", 0.01),
            response_timeout_s=1800,
            batch_id=task_id,
            parent=self,
        )
        controller.state_changed.connect(self._on_auto_state)
        controller.generation_done.connect(self._on_auto_generation_done)
        controller.finished.connect(self._on_auto_finished)
        controller.failed.connect(self._on_auto_failed)
        self._auto = controller
        self._auto_timeout.start()
        controller.start_from_generation(task_id)
        # 真实模式首代已由 _start_m4 提交；模拟模式需在此补交第 0 代。
        if self.cb_mock_a.isChecked() and controller.state == "WAIT_A":
            self._submit_generation(task_id, exchange_dir)

    def _auto_submit(self, task_id: str, request, exchange_dir) -> bool:
        """后续代提交 A 侧 M4 / mock：串行执行，监控页同步切到本代任务。"""
        self.monitor_tab.watch(
            task_id, exchange_dir, self.grid_tab._collect_fitness_config())
        if self.cb_mock_a.isChecked():
            return self._submit_generation(task_id, exchange_dir)
        if self._controller.busy:
            # M4 响应已落盘但 worker 尚未完全退出的短暂窗口：排队并在空闲后补交
            self._pending_task = (task_id, str(exchange_dir))
            self._pending_retry.start()
            return False
        return self._start_m4(task_id, exchange_dir)

    def _flush_pending_task(self):
        if not self._pending_task:
            self._pending_retry.stop()
            return
        if self._controller.busy:
            return
        self._pending_retry.stop()
        if not self._start_pending_task():
            if self._model_path is None:
                self._model_poll_timer.start()

    def _on_auto_snapshot(self, snapshot):
        if self._auto is not None:
            self._auto.on_snapshot(snapshot)

    def _check_auto_timeout(self):
        if self._auto is not None:
            self._auto.check_timeout()

    def _on_auto_state(self, state: str, message: str):
        self.lbl_auto_state.setText("自动优化：{}".format(message))
        running = self._auto is not None and self._auto.is_running()
        self.b_auto_pause.setEnabled(running or state == STATE_PAUSED)
        self.b_auto_pause.blockSignals(True)
        self.b_auto_pause.setChecked(state == STATE_PAUSED)
        self.b_auto_pause.blockSignals(False)
        self.b_auto_pause.setText(
            "继续自动优化" if state == STATE_PAUSED else "暂停自动优化")
        self.b_auto_stop.setEnabled(running or state == STATE_PAUSED)
        self.grid_tab.b_ga_init.setEnabled(
            not (self._m4_busy or running or state == STATE_PAUSED))
        self._update_auto_progress(state)

    def _update_auto_progress(self, state=None):
        """顶部全局进度条：按已完成代数 / 最大代数显示确定性进度。"""
        state = state or (self._auto.state if self._auto is not None else STATE_IDLE)
        self.progress_auto.setRange(0, 100)
        if state == STATE_FINISHED:
            self.progress_auto.setValue(100)
            return
        if self._auto is None or state in (STATE_IDLE, STATE_FAILED):
            self.progress_auto.setValue(0)
            return
        solver = self._auto.solver
        max_gen = max(1, int(getattr(solver, "max_gen", 1) or 1))
        done = max(0, min(int(getattr(solver, "gen", 0)) - 1, max_gen))
        self.progress_auto.setValue(int(round(done / max_gen * 100)))

    def _on_auto_pause_clicked(self, checked: bool):
        if self._auto is None:
            return
        if checked:
            self._auto.pause()
        else:
            self._auto.resume()

    def _on_auto_stop_clicked(self):
        if self._auto is not None:
            self._auto.stop()
        self._auto_timeout.stop()
        self._pending_task = None

    def _on_auto_generation_done(self, summary: dict):
        log_event(
            "自动优化第 {} 代回填 {} 个，最优 {:.4f}".format(
                summary["gen"], summary["applied"], summary["best"])
        )
        self._update_auto_progress()

    def _on_auto_finished(self, payload: dict):
        self._auto_timeout.stop()
        payload["recommendation_path"] = str(self._auto.recommendation_path)
        self.monitor_tab.set_recommendation(payload)
        schemes = payload.get("schemes", [])
        if schemes:
            self.grid_tab.highlight_recommendation(schemes[0])
        lines = ["自动优化完成（共 {} 代，终止原因：{}）".format(
            payload.get("generations", 0), payload.get("stop_reason", "—"))]
        if schemes and schemes[0].get("reason"):
            lines.append("主推荐口径：{}".format(schemes[0]["reason"]))
        for scheme in schemes:
            lines.append("· {}：{} 个临时墩，适应度 {:.4f}".format(
                scheme.get("label", ""), scheme.get("pier_count", 0),
                scheme.get("fitness", float("inf"))))
        lines.append("推荐方案已写入：{}".format(payload["recommendation_path"]))
        QMessageBox.information(self, "自动优化完成", "\n".join(lines))

    def _on_auto_failed(self, message: str):
        self._auto_timeout.stop()
        log_event("自动优化失败：{}".format(message))
        QMessageBox.warning(self, "自动优化已停止", message)

    def _on_busy_changed(self, busy: bool):
        self._m4_busy = bool(busy)
        self._refresh_model_controls()
        auto_running = self._auto is not None and self._auto.is_running()
        self.grid_tab.b_ga_init.setEnabled(not (busy or auto_running))
        if not busy:
            self._flush_pending_task()

    def _on_m4_failed(self, message: str):
        log_event(f"M4 计算失败：{message}")
        QMessageBox.warning(
            self, "M4 计算失败",
            message,
        )

    def closeEvent(self, event):
        preparing = (
            self._prepare_worker is not None and self._prepare_worker.isRunning()
        )
        auto_running = self._auto is not None and self._auto.is_running()
        mock_running = (
            self._mock_worker is not None and self._mock_worker.isRunning()
        )
        if self._controller.busy or preparing or auto_running or mock_running:
            QMessageBox.warning(
                self, "后台任务进行中",
                "请等待当前 MIDAS 准备或 M4 计算结束后再关闭窗口；"
                "如需中止自动优化，请先点击「停止自动优化」。",
            )
            event.ignore()
            return
        self._model_poll_timer.stop()
        self.monitor_tab._poller.shutdown()
        super().closeEvent(event)


def _app_icon():
    """加载多尺寸软件图标（俯视图：矩形桥面 + 永久墩/临时墩圆点）。"""
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
    icon = QIcon()
    for size in (16, 32, 48, 64, 128, 256):
        path = os.path.join(base, "app_icon_{}.png".format(size))
        if os.path.exists(path):
            icon.addFile(path)
    return icon


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("顶推临时支墩设计优化软件")
    app.setWindowIcon(_app_icon())
    app.setFont(QFont("Microsoft YaHei", 9))
    apply_theme(app)

    window = JointWindow()
    window.show()

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
