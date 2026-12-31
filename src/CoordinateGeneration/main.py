# -*- coding: utf-8 -*-
"""合作开发版主程序入口：B 侧生成坐标，A 侧按 MIDAS 当前模型自动执行 M4。"""

import os
import sys
import time
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src import runtime_paths  # noqa: E402
from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402
from src.CoordinateGeneration.ui_theme import apply_theme  # noqa: E402

configure_qt_environment()

from PyQt5.QtCore import (  # noqa: E402
    QCoreApplication, QEventLoop, Qt, QThread, QTimer, pyqtSignal,
)
from PyQt5.QtGui import QFont, QIcon  # noqa: E402
from PyQt5.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QFrame, QHBoxLayout, QLabel,
    QMessageBox, QProgressBar, QPushButton, QSizePolicy, QTabWidget,
    QVBoxLayout, QWidget,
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
from src.midas_opt.config import clear_stored_mapi_key, inspect_mapi_key  # noqa: E402
from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.exchange import response_filename  # noqa: E402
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


_STATUS_DOT_COLORS = {
    "ok": "#0F9D76",
    "warn": "#D98B1F",
    "error": "#D14343",
    "idle": "#A0AEC0",
    "muted": "#8998AA",
    "run": "#2672B8",
}

# 单代 M4 的兜底等待上限。真实算例中 6 个 case、2 个并行实例约需 35 分钟，
# 原固定 30 分钟会把仍在正常计算的代提前判超时。常规失败由 M4 失败信号
# 立即上报；这里只保留足够大的异常兜底，且超时后仍可从当前代恢复。
AUTO_RESPONSE_TIMEOUT_S = 12 * 60 * 60


def _set_status_dot(label: QLabel, state: str):
    color = _STATUS_DOT_COLORS.get(state, _STATUS_DOT_COLORS["idle"])
    label.setStyleSheet("color: {};".format(color))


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
        self._last_m4_task: tuple[str, str] | None = None
        self._m4_retry_pending = False
        self._m4_busy = False
        self._controller = M4AutoRunner(self)
        self._controller.failed.connect(self._on_m4_failed)
        self._controller.cancelled.connect(self._on_m4_cancelled)
        self._controller.busy_changed.connect(self._on_busy_changed)
        self._auto = None
        self._auto_pending_start = None
        self._m4_cancelled_task: str | None = None
        self._close_when_idle = False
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

        # ---- 品牌顶栏：标题、说明与模拟测试开关 ----
        header = QFrame(self)
        header.setObjectName("app_header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(14, 8, 14, 8)
        header_layout.setSpacing(12)
        logo_tile = QFrame(header)
        logo_tile.setObjectName("logo_tile")
        logo_tile.setFixedSize(46, 46)
        logo_layout = QVBoxLayout(logo_tile)
        logo_layout.setContentsMargins(4, 4, 4, 4)
        logo = QLabel(logo_tile)
        logo.setObjectName("lbl_app_logo")
        logo.setPixmap(_app_icon().pixmap(38, 38))
        logo.setAlignment(Qt.AlignCenter)
        logo_layout.addWidget(logo)
        header_layout.addWidget(logo_tile)

        title_column = QVBoxLayout()
        title_column.setSpacing(1)
        title = QLabel("顶推临时支墩设计优化软件")
        title.setObjectName("lbl_app_title")
        subtitle = QLabel("MIDAS Civil NX · 顶推过程自动建模与智能优化")
        subtitle.setObjectName("lbl_app_subtitle")
        title_column.addWidget(title)
        title_column.addWidget(subtitle)
        header_layout.addLayout(title_column)
        header_layout.setAlignment(title_column, Qt.AlignVCenter)
        header_layout.addStretch(1)

        mock_chip = QFrame(header)
        mock_chip.setObjectName("header_chip")
        mock_chip.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        mock_layout = QHBoxLayout(mock_chip)
        mock_layout.setContentsMargins(10, 5, 12, 5)
        self.cb_mock_a = QCheckBox("程序模拟测试")
        self.cb_mock_a.setToolTip(
            "勾选后由程序在后台逐代模拟 A 侧计算响应，"
            "用于无 MIDAS 环境下验证自动优化闭环；真实计算请取消勾选。"
        )
        self.cb_mock_a.toggled.connect(self._on_mock_toggled)
        mock_layout.addWidget(self.cb_mock_a)
        header_layout.addWidget(mock_chip, 0, Qt.AlignVCenter)
        root.addWidget(header)

        # ---- 状态卡：当前模型 / 连接凭据 / 自动优化 ----
        deck = QHBoxLayout()
        deck.setSpacing(10)

        model_card = QFrame(self)
        model_card.setObjectName("status_card")
        model_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        model_layout = QVBoxLayout(model_card)
        model_layout.setContentsMargins(12, 6, 12, 6)
        model_layout.setSpacing(2)
        model_head = QHBoxLayout()
        model_head.setSpacing(6)
        caption = QLabel("当前模型")
        caption.setObjectName("card_caption")
        model_head.addWidget(caption)
        self.dot_model = QLabel("●")
        self.dot_model.setObjectName("status_dot")
        self.dot_model.setFixedWidth(12)
        self.dot_model.setAlignment(Qt.AlignCenter)
        model_head.addWidget(self.dot_model)
        model_head.addStretch(1)
        self.b_detect_model = QPushButton("重新检测 MIDAS 模型")
        self.b_detect_model.setToolTip(
            "读取 MIDAS 当前打开的模型；未打开时请先在 MIDAS 中打开模型。"
        )
        self.b_detect_model.clicked.connect(self._on_detect_model_clicked)
        model_head.addWidget(self.b_detect_model)
        model_layout.addLayout(model_head)
        self.lbl_midas = QLabel("MIDAS：未准备")
        self.lbl_midas.setObjectName("lbl_midas")
        self.lbl_midas.setToolTip("显示 MIDAS 准备与连接状态")
        model_layout.addWidget(self.lbl_midas)
        self.lbl_model = QLabel("正在检测 MIDAS 当前模型…")
        self.lbl_model.setObjectName("lbl_model")
        self.lbl_model.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_model.setToolTip(
            "显示 MIDAS 当前打开的基础 .mcb 路径，不支持手工输入或选择文件。"
        )
        model_layout.addWidget(self.lbl_model)
        deck.addWidget(model_card, 5)

        key_card = QFrame(self)
        key_card.setObjectName("status_card")
        key_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        key_layout = QVBoxLayout(key_card)
        key_layout.setContentsMargins(12, 6, 12, 6)
        key_layout.setSpacing(2)
        key_head = QHBoxLayout()
        key_head.setSpacing(6)
        caption = QLabel("连接凭据")
        caption.setObjectName("card_caption")
        key_head.addWidget(caption)
        self.dot_key = QLabel("●")
        self.dot_key.setObjectName("status_dot")
        self.dot_key.setFixedWidth(12)
        self.dot_key.setAlignment(Qt.AlignCenter)
        key_head.addWidget(self.dot_key)
        key_head.addStretch(1)
        self.b_refresh_mapi_key = QPushButton("刷新 MAPI Key")
        self.b_refresh_mapi_key.setToolTip(
            "重新读取 MIDAS 写入的 Key；如果刚才准备或 M4 失败，会重新尝试。"
        )
        self.b_refresh_mapi_key.clicked.connect(self._on_refresh_mapi_key)
        key_head.addWidget(self.b_refresh_mapi_key)
        key_layout.addLayout(key_head)
        self.lbl_mapi_key = QLabel("MAPI Key：检查中…")
        self.lbl_mapi_key.setObjectName("lbl_mapi_key")
        self.lbl_mapi_key.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_mapi_key.setToolTip(
            "程序会自动读取 MIDAS 写入的 Key；这里只显示脱敏信息。"
            "正常关闭程序时会删除注册表中的 Key，下次运行前请重新打开 MIDAS 并 Connect。"
        )
        key_layout.addWidget(self.lbl_mapi_key)
        key_hint = QLabel("仅显示脱敏信息 · 正常退出会清理注册表 Key")
        key_hint.setObjectName("lbl_card_hint")
        key_layout.addWidget(key_hint)
        deck.addWidget(key_card, 4)

        auto_card = QFrame(self)
        auto_card.setObjectName("status_card")
        auto_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        auto_layout = QVBoxLayout(auto_card)
        auto_layout.setContentsMargins(12, 6, 12, 6)
        auto_layout.setSpacing(2)
        auto_head = QHBoxLayout()
        auto_head.setSpacing(6)
        caption = QLabel("优化状态")
        caption.setObjectName("card_caption")
        auto_head.addWidget(caption)
        self.dot_auto = QLabel("●")
        self.dot_auto.setObjectName("status_dot")
        self.dot_auto.setFixedWidth(12)
        self.dot_auto.setAlignment(Qt.AlignCenter)
        auto_head.addWidget(self.dot_auto)
        auto_head.addStretch(1)
        self.b_auto_pause = QPushButton("暂停自动优化")
        self.b_auto_pause.setCheckable(True)
        self.b_auto_pause.setEnabled(False)
        self.b_auto_pause.clicked.connect(self._on_auto_pause_clicked)
        auto_head.addWidget(self.b_auto_pause)
        self.b_auto_stop = QPushButton("停止自动优化")
        self.b_auto_stop.setEnabled(False)
        self.b_auto_stop.clicked.connect(self._on_auto_stop_clicked)
        auto_head.addWidget(self.b_auto_stop)
        auto_layout.addLayout(auto_head)
        self.lbl_auto_state = QLabel("自动优化：未开始")
        self.lbl_auto_state.setObjectName("lbl_auto_state")
        auto_layout.addWidget(self.lbl_auto_state)
        self.progress_auto = QProgressBar(self)
        self.progress_auto.setRange(0, 100)
        self.progress_auto.setValue(0)
        self.progress_auto.setTextVisible(False)
        self.progress_auto.setFixedHeight(8)
        auto_layout.addWidget(self.progress_auto)
        deck.addWidget(auto_card, 4)
        root.addLayout(deck)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("workspace_tabs")
        self.grid_tab = GridTab()
        self.grid_tab.auto_optimize_enabled = True
        self.monitor_tab = MonitorTab()
        self.tabs.addTab(self.grid_tab, "① 建模与坐标生成")
        self.tabs.addTab(self.monitor_tab, "② 数据交换与计算进度")
        root.addWidget(self.tabs, 1)
        # 启动时载入最近一次保存的推荐结果，便于直接查看三方案并导出坐标
        self.monitor_tab.load_latest_recommendation()

        self.grid_tab.population_exported.connect(self._on_population_exported)
        self.monitor_tab.snapshot_ready.connect(self._on_auto_snapshot)
        self.monitor_tab.enter_midas_requested.connect(
            self._on_enter_midas_requested)
        self.setWindowTitle("顶推临时支墩设计优化软件")
        self.setWindowIcon(_app_icon())
        self.resize(1440, 900)
        self._refresh_mapi_key_status(announce=False)
        self._update_model_dot()
        _set_status_dot(self.dot_auto, "idle")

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
        self._refresh_mapi_key_status(announce=False)
        self._start_pending_task()
        if self._m4_retry_pending:
            self._m4_retry_pending = False
            self._retry_unfinished_m4_task()

    def _on_prepare_failed(self, message: str):
        self._model_ready = False
        self.lbl_midas.setText("MIDAS：准备失败")
        self.lbl_midas.setVisible(True)
        self._refresh_mapi_key_status(announce=False)
        self._update_model_dot()
        QMessageBox.warning(self, "MIDAS 自动准备失败", message)

    def _on_prepare_finished(self):
        worker = self.sender()
        if worker is self._prepare_worker:
            self._prepare_worker = None
        self._refresh_model_controls()
        self._maybe_close_when_idle()

    def _refresh_model_controls(self):
        preparing = self._preparing_model()
        mock_mode = self.cb_mock_a.isChecked()
        self.b_detect_model.setEnabled(
            not (mock_mode or self._m4_busy or preparing))
        if mock_mode:
            self.lbl_midas.setText("")
            self.lbl_midas.setVisible(False)
        self._update_model_dot()

    def _update_model_dot(self):
        if self.cb_mock_a.isChecked():
            state = "muted"
        elif "失败" in self.lbl_midas.text():
            state = "error"
        elif self._model_ready:
            state = "ok"
        elif self._preparing_model():
            state = "warn"
        else:
            state = "idle"
        _set_status_dot(self.dot_model, state)

    def _refresh_mapi_key_status(self, announce: bool = True):
        status = inspect_mapi_key()
        _set_status_dot(self.dot_key, "ok" if status.available else "error")
        if status.available:
            self.lbl_mapi_key.setText(
                f"MAPI Key：已找到（{status.source_label}，{status.masked_key}）"
            )
            self.lbl_mapi_key.setToolTip(
                "程序会自动使用这个 Key，不需要手工填写。"
            )
            self.lbl_mapi_key.setStyleSheet("")
        else:
            self.lbl_mapi_key.setText(
                "MAPI Key：未找到，请先打开 MIDAS 并点 Apps > Connect"
            )
            self.lbl_mapi_key.setToolTip(status.guidance)
            self.lbl_mapi_key.setStyleSheet("color: #b91c1c;")
            if announce:
                QMessageBox.warning(self, "未找到 MAPI Key", status.guidance)
        return status

    def _has_unfinished_m4_task(self) -> bool:
        if self._last_m4_task is None:
            return False
        task_id, exchange_dir = self._last_m4_task
        response = Path(exchange_dir) / response_filename(task_id)
        return not response.is_file()

    def _can_resume_auto(self) -> bool:
        auto = self._auto
        return bool(
            auto is not None
            and getattr(auto, "state", None) == STATE_FAILED
            and getattr(auto, "can_resume", False)
        )

    def _retry_unfinished_m4_task(self) -> bool:
        if self._m4_busy or self._controller.busy or self.cb_mock_a.isChecked():
            return False
        if not self._model_ready or not self._has_unfinished_m4_task():
            return False
        task_id, exchange_dir = self._last_m4_task
        if self._can_resume_auto() and self._auto.current_task_id == task_id:
            self._auto.resume()
            if not self._auto.is_running():
                return False
            self._auto_timeout.start()
        self.monitor_tab.watch(
            task_id, exchange_dir, self.grid_tab._collect_fitness_config()
        )
        return self._start_m4(task_id, exchange_dir)

    def _on_refresh_mapi_key(self):
        status = self._refresh_mapi_key_status(announce=True)
        if not status.available or self.cb_mock_a.isChecked():
            return
        if self._m4_busy or self._controller.busy:
            return
        if not self._model_ready:
            self._m4_retry_pending = (
                self._m4_retry_pending or self._has_unfinished_m4_task()
            )
            if self._model_path is not None:
                if not self._preparing_model():
                    self._start_midas_preparation(self._model_path)
            else:
                self._poll_midas_model(show_prompt=False)
            return
        if self._has_unfinished_m4_task():
            self._retry_unfinished_m4_task()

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
        self._maybe_close_when_idle()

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
            self._update_model_dot()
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
            self._update_model_dot()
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
            self._update_model_dot()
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
            self._last_m4_task = (str(task_id), str(exchange_dir))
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
            output_dir=runtime_paths.exports_dir(),
            submit=self._auto_submit,
            fitness_rel_tol=self.grid_tab._collect_ga_params().get(
                "fitness_rel_tol", 0.01),
            response_timeout_s=AUTO_RESPONSE_TIMEOUT_S,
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
        if self._auto is not None and not self._auto.is_running():
            # 自动优化已暂停 / 停止 / 结束：作废排队中的下一代，避免误启动
            self._pending_retry.stop()
            self._pending_task = None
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
        dot_state = {
            STATE_IDLE: "idle",
            STATE_FINISHED: "ok",
            STATE_FAILED: "error",
            STATE_PAUSED: "warn",
        }.get(state, "run")
        _set_status_dot(self.dot_auto, dot_state)
        running = self._auto is not None and self._auto.is_running()
        resumable = self._can_resume_auto()
        if running:
            self._auto_timeout.start()
        self.b_auto_pause.setEnabled(running or state == STATE_PAUSED or resumable)
        self.b_auto_pause.blockSignals(True)
        self.b_auto_pause.setChecked(state == STATE_PAUSED)
        self.b_auto_pause.blockSignals(False)
        self.b_auto_pause.setText(
            "继续自动优化"
            if state == STATE_PAUSED or resumable
            else "暂停自动优化")
        self.b_auto_stop.setEnabled(running or state == STATE_PAUSED)
        self.grid_tab.b_ga_init.setEnabled(
            not (self._m4_busy or running or state == STATE_PAUSED))
        # 运行中锁定布置方式与约束参数，避免中途切换造成检查点基因错位
        self.grid_tab.set_optimization_locked(
            running or state == STATE_PAUSED)
        self._update_auto_progress(state)

    def _update_auto_progress(self, state=None):
        """顶部全局进度条：按已完成代数 / 最大代数显示确定性进度。"""
        state = state or (self._auto.state if self._auto is not None else STATE_IDLE)
        self.progress_auto.setRange(0, 100)
        if state == STATE_FINISHED:
            self.progress_auto.setValue(100)
            return
        if self._auto is None or (
            state in (STATE_IDLE, STATE_FAILED) and not self._can_resume_auto()
        ):
            self.progress_auto.setValue(0)
            return
        solver = self._auto.solver
        max_gen = max(1, int(getattr(solver, "max_gen", 1) or 1))
        done = max(0, min(int(getattr(solver, "gen", 0)) - 1, max_gen))
        self.progress_auto.setValue(int(round(done / max_gen * 100)))

    def _on_auto_pause_clicked(self, checked: bool):
        if self._auto is None:
            return
        if self._can_resume_auto():
            self.b_auto_pause.blockSignals(True)
            self.b_auto_pause.setChecked(False)
            self.b_auto_pause.blockSignals(False)
            self._resume_failed_auto()
            return
        if checked:
            self._auto.pause()
            self._cancel_inflight_m4_for_pause()
            self.monitor_tab.freeze_polling()
        else:
            self._auto.resume()
            self.monitor_tab.resume_polling()
            self._resubmit_cancelled_m4()

    def _resume_failed_auto(self) -> bool:
        """从可恢复失败继续当前代：有回包就回填，没有就续算同一 task。"""

        if not self._can_resume_auto():
            return False
        self._auto.resume()
        if not self._auto.is_running():
            return False
        self._auto_timeout.start()
        task_id = self._auto.current_task_id
        if not task_id:
            return True
        exchange_dir = Path(self._auto.exchange_dir)
        self.monitor_tab.watch(
            task_id, exchange_dir, self.grid_tab._collect_fitness_config()
        )
        if self.cb_mock_a.isChecked():
            if not (exchange_dir / response_filename(task_id)).is_file():
                return self._submit_generation(task_id, str(exchange_dir))
            return True
        if (exchange_dir / response_filename(task_id)).is_file():
            return True
        if not self._model_ready:
            self._m4_retry_pending = True
            if self._model_path is not None and not self._preparing_model():
                self._start_midas_preparation(self._model_path)
            return True
        if self._controller.busy:
            self._pending_task = (str(task_id), str(exchange_dir))
            self._pending_retry.start()
            return True
        return self._start_m4(str(task_id), str(exchange_dir))

    def _cancel_inflight_m4_for_pause(self):
        """暂停时取消在途 M4：已完成 case 留在检查点，恢复后按同一 task 续算。"""
        if self.cb_mock_a.isChecked() or self._auto is None:
            return
        has_pending = self._pending_task is not None
        if not (self._controller.busy or has_pending):
            return
        task_id = self._auto.current_task_id
        self._pending_task = None
        self._pending_retry.stop()
        self._m4_cancelled_task = str(task_id) if task_id else None
        if self._controller.busy:
            self._controller.cancel()

    def _resubmit_cancelled_m4(self):
        """从暂停恢复时，把暂停期间被取消的当前代 M4 重新提交（断点续算）。"""
        if self._auto is None or self.cb_mock_a.isChecked():
            self._m4_cancelled_task = None
            return
        task_id = self._auto.current_task_id
        if not task_id or self._m4_cancelled_task != str(task_id):
            return
        self._m4_cancelled_task = None
        exchange_dir = Path(self._auto.exchange_dir)
        if (exchange_dir / response_filename(task_id)).is_file():
            # 取消前该代响应已完整落盘：恢复轮询即可，无需重算
            return
        if self._controller.busy:
            # 取消的 M4 线程尚未退完：排队，退出后自动补交本代
            self._pending_task = (str(task_id), str(exchange_dir))
            self._pending_retry.start()
            return
        self._start_m4(str(task_id), str(exchange_dir))

    def _on_auto_stop_clicked(self):
        if self._auto is not None:
            self._auto.stop()
        self._auto_timeout.stop()
        self._pending_retry.stop()
        self._pending_task = None
        self._m4_cancelled_task = None
        self._m4_retry_pending = False
        if not self.cb_mock_a.isChecked():
            # 立即取消在途 M4（本批专用 MIDAS 实例会被关闭），不等整代算完
            self._controller.cancel()
        self.monitor_tab.freeze_polling()

    def _on_auto_generation_done(self, summary: dict):
        log_event(
            "自动优化第 {} 代回填 {} 个，最优 {:.4f}".format(
                summary["gen"], summary["applied"], summary["best"])
        )
        self._update_auto_progress()

    def _on_auto_finished(self, payload: dict):
        self._auto_timeout.stop()
        self.monitor_tab.freeze_polling()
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
        self._maybe_close_when_idle()

    def _on_auto_failed(self, message: str):
        self._auto_timeout.stop()
        resumable = self._can_resume_auto()
        if not resumable:
            self.monitor_tab.freeze_polling()
        log_event("自动优化失败：{}".format(message))
        detail = str(message)
        if resumable:
            detail += (
                "\n\n已完成的算例和检查点均已保留。问题解决后点击"
                "“继续自动优化”即可从当前代接着运行，不会整批重算；"
                "若本代仍在计算，结果到达后会自动续跑。"
            )
        QMessageBox.warning(self, "自动优化已停止", detail)
        if not resumable:
            self._maybe_close_when_idle()

    def _on_busy_changed(self, busy: bool):
        self._m4_busy = bool(busy)
        self._refresh_model_controls()
        auto_running = self._auto is not None and self._auto.is_running()
        self.grid_tab.b_ga_init.setEnabled(not (busy or auto_running))
        if not busy:
            self._flush_pending_task()
        self._maybe_close_when_idle()

    def _on_m4_cancelled(self, message: str):
        log_event(f"M4 计算已取消：{message}")

    def _on_m4_failed(self, message: str):
        log_event(f"M4 计算失败：{message}")
        if self._auto is not None and self._auto.is_running():
            self._auto.abort(
                "第 {} 代 A 侧计算失败：{}".format(
                    self._auto.solver.gen, message
                ),
                resumable=True,
            )
            return
        QMessageBox.warning(
            self, "M4 计算失败",
            message,
        )

    # ---------------- 后台任务与关闭窗口 ----------------
    def _background_busy(self) -> bool:
        preparing = self._preparing_model()
        auto_running = self._auto is not None and self._auto.is_running()
        mock_running = (
            self._mock_worker is not None and self._mock_worker.isRunning()
        )
        return bool(self._controller.busy or preparing or auto_running
                    or mock_running)

    def _maybe_close_when_idle(self):
        """用户在关闭询问里选了「等待完成后关闭」时，后台空闲后自动关窗。"""
        if self._close_when_idle and not self._background_busy():
            self._close_when_idle = False
            self.close()

    def _ask_close_with_background(self) -> str:
        """后台忙时的关闭询问：返回 terminate / wait / cancel。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("后台任务进行中")
        box.setText("当前有后台任务正在进行（MIDAS 准备 / M4 模型计算 / 自动优化）。")
        box.setInformativeText(
            "「终止计算并退出」会关闭本批专用 MIDAS 实例并停止自动优化；"
            "已完成的 M4 结果保留在检查点中，下次可续算。")
        terminate_button = box.addButton("终止计算并退出", QMessageBox.DestructiveRole)
        wait_button = box.addButton("等待完成后关闭", QMessageBox.RejectRole)
        cancel_button = box.addButton("取消", QMessageBox.NoRole)
        box.setDefaultButton(cancel_button)
        box.exec_()
        clicked = box.clickedButton()
        if clicked is terminate_button:
            return "terminate"
        if clicked is wait_button:
            return "wait"
        return "cancel"

    def _terminate_background(self):
        """停止自动优化 → 取消在途 M4 → 等待线程退出（给 GUI 事件循环喘息）。"""
        self._close_when_idle = False
        self._auto_timeout.stop()
        self._pending_retry.stop()
        self._pending_task = None
        self._m4_cancelled_task = None
        self._m4_retry_pending = False
        if self._auto is not None:
            self._auto.stop()
        self.monitor_tab.freeze_polling()
        if not self.cb_mock_a.isChecked():
            self._controller.cancel()
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if not self._controller.busy and not (
                self._mock_worker is not None and self._mock_worker.isRunning()
            ):
                break
            QCoreApplication.processEvents(
                QEventLoop.ExcludeUserInputEvents, 50)
            if self._controller.busy:
                self._controller.wait(100)
            mock = self._mock_worker
            if mock is not None and mock.isRunning():
                mock.wait(100)

    def closeEvent(self, event):
        if self._background_busy():
            choice = self._ask_close_with_background()
            if choice == "terminate":
                self._terminate_background()
                if self._background_busy():
                    QMessageBox.information(
                        self, "正在终止计算",
                        "已请求停止后台计算，但线程尚未退出；请稍候再关闭窗口。",
                    )
                    event.ignore()
                    return
            elif choice == "wait":
                self._close_when_idle = True
                event.ignore()
                return
            else:
                event.ignore()
                return
        self._close_when_idle = False
        self._model_poll_timer.stop()
        self.monitor_tab._poller.shutdown()
        try:
            if not clear_stored_mapi_key():
                log_event("关闭程序时删除注册表 MAPI Key 失败")
        except Exception as exc:  # noqa: BLE001 - 退出清理不能阻塞关闭
            log_event(f"关闭程序时删除注册表 MAPI Key 失败：{exc}")
        super().closeEvent(event)


def _app_icon():
    """加载多尺寸软件图标（俯视图：矩形桥面 + 永久墩/临时墩圆点）。"""
    base = runtime_paths.resource_path("src", "CoordinateGeneration", "assets")
    icon = QIcon()
    for size in (16, 32, 48, 64, 128, 256):
        path = base / "app_icon_{}.png".format(size)
        if path.is_file():
            icon.addFile(str(path))
    return icon


def main():
    runtime_paths.ensure_data_dirs()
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
