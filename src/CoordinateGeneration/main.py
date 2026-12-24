# -*- coding: utf-8 -*-
"""合作开发版主程序入口：B 侧生成坐标，A 侧按上传的 .mcb 自动执行 M4。"""

import os
import sys
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtCore import QThread, QTimer, pyqtSignal  # noqa: E402
from PyQt5.QtGui import QFont  # noqa: E402
from PyQt5.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from src.CoordinateGeneration.grid_modeling.grid_widget import GridTab  # noqa: E402
from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab  # noqa: E402
from src.CoordinateGeneration.optimization.orchestrator import (  # noqa: E402
    OptimizationController, STATE_FINISHED, STATE_FAILED, STATE_PAUSED,
)
from src.midas_opt.launch_gui import (  # noqa: E402
    M4AutoRunner, MidasPrepareWorker, PROJECT_ROOT, resolve_model_path,
)
from src.midas_opt.config import clear_stored_mapi_key, inspect_mapi_key  # noqa: E402
from src.midas_opt.exchange import response_filename  # noqa: E402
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
    """B 的初始种群导出后，自动用上传的 .mcb 模型启动 A 侧 M4。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending_task = None
        self._prepare_worker: MidasPrepareWorker | None = None
        self._prepare_failed = False
        self._midas_ready = False
        self._last_m4_task: tuple[str, str] | None = None
        self._m4_retry_pending = False
        self._m4_busy = False
        self._controller = M4AutoRunner(self)
        self._controller.failed.connect(self._on_m4_failed)
        self._controller.busy_changed.connect(self._on_busy_changed)
        self._auto = None
        self._auto_pending_start = None
        self._mock_worker = None
        self._auto_timeout = QTimer(self)
        self._auto_timeout.setInterval(5000)
        self._auto_timeout.timeout.connect(self._check_auto_timeout)
        self._pending_retry = QTimer(self)
        self._pending_retry.setInterval(1000)
        self._pending_retry.timeout.connect(self._flush_pending_task)
        self._setup_ui()

    def _setup_ui(self):
        root = QVBoxLayout(self)

        model_row = QHBoxLayout()
        model_row.addWidget(QLabel("A 侧 M4 基础模型"))
        self.ed_model = QLineEdit()
        self.ed_model.setReadOnly(True)
        self.ed_model.setPlaceholderText(
            "上传 .mcb 模型；B 生成初始种群后会自动开始 M4 计算"
        )
        model_row.addWidget(self.ed_model, 1)
        self.b_upload_model = QPushButton("上传模型 (.mcb)")
        self.b_upload_model.clicked.connect(self._on_upload_clicked)
        model_row.addWidget(self.b_upload_model)
        self.cb_mock_a = QCheckBox("模拟 A 侧（mock，无需 MIDAS）")
        self.cb_mock_a.setToolTip(
            "勾选后由 scripts/mock_a_side.py 在后台逐代模拟 A 侧响应，"
            "用于无 MIDAS 环境下验证自动优化闭环；真实计算请取消勾选。"
        )
        self.cb_mock_a.toggled.connect(self._on_mock_toggled)
        model_row.addWidget(self.cb_mock_a)
        self.lbl_midas = QLabel("MIDAS：未准备")
        model_row.addWidget(self.lbl_midas)
        root.addLayout(model_row)

        mapi_row = QHBoxLayout()
        self.lbl_mapi_key = QLabel("MAPI Key：检查中…")
        self.lbl_mapi_key.setToolTip(
            "程序会自动读取 MIDAS 写入的 Key；这里只显示脱敏信息。"
            "关闭程序时会删除注册表中的 Key，下次运行前请重新打开 MIDAS 并 Connect。"
        )
        mapi_row.addWidget(self.lbl_mapi_key, 1)
        self.b_refresh_mapi_key = QPushButton("刷新 MAPI Key")
        self.b_refresh_mapi_key.setToolTip(
            "重新读取 MIDAS 写入的 Key；如果刚才准备或 M4 失败，会重新尝试。"
        )
        self.b_refresh_mapi_key.clicked.connect(self._on_refresh_mapi_key)
        mapi_row.addWidget(self.b_refresh_mapi_key)
        root.addLayout(mapi_row)

        auto_row = QHBoxLayout()
        self.lbl_auto_state = QLabel("自动优化：未开始")
        auto_row.addWidget(self.lbl_auto_state, 1)
        self.b_auto_pause = QPushButton("暂停自动优化")
        self.b_auto_pause.setCheckable(True)
        self.b_auto_pause.setEnabled(False)
        self.b_auto_pause.clicked.connect(self._on_auto_pause_clicked)
        auto_row.addWidget(self.b_auto_pause)
        self.b_auto_stop = QPushButton("停止自动优化")
        self.b_auto_stop.setEnabled(False)
        self.b_auto_stop.clicked.connect(self._on_auto_stop_clicked)
        auto_row.addWidget(self.b_auto_stop)
        root.addLayout(auto_row)

        self.tabs = QTabWidget()
        self.grid_tab = GridTab()
        self.grid_tab.auto_optimize_enabled = True
        self.monitor_tab = MonitorTab()
        self.tabs.addTab(self.grid_tab, "① 建模与坐标生成")
        self.tabs.addTab(self.monitor_tab, "② 数据交换与计算进度")
        root.addWidget(self.tabs, 1)

        self.grid_tab.population_exported.connect(self._on_population_exported)
        self.monitor_tab.snapshot_ready.connect(self._on_auto_snapshot)
        self.setWindowTitle("场地栅格建模、M4 自动计算与进度监控")
        self.resize(1280, 840)
        self._refresh_mapi_key_status(announce=False)

    def _choose_model(self) -> bool:
        path, _ = QFileDialog.getOpenFileName(
            self, "上传 A 侧 M4 基础模型",
            str(PROJECT_ROOT / "models"),
            "MIDAS 模型 (*.mcb *.MCB);;所有文件 (*)",
        )
        if not path:
            return False
        try:
            model = resolve_model_path(path)
        except Exception as exc:  # noqa: BLE001 - 文件/后缀错误
            QMessageBox.warning(self, "模型无效", str(exc))
            return False
        self.ed_model.setText(str(model))
        self._start_midas_preparation(model)
        return True

    def _start_midas_preparation(self, model_path):
        if self._prepare_worker is not None and self._prepare_worker.isRunning():
            return
        self._prepare_failed = False
        self._midas_ready = False
        self.lbl_midas.setText("MIDAS：正在启动/打开模型…")
        self._refresh_upload_enabled()
        worker = MidasPrepareWorker(model_path, parent=self)
        self._prepare_worker = worker
        worker.log.connect(self._on_prepare_log)
        worker.completed.connect(self._on_prepare_completed)
        worker.failed.connect(self._on_prepare_failed)
        worker.finished.connect(self._on_prepare_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        self._refresh_upload_enabled()

    def _on_prepare_log(self, message: str):
        log_event(message)

    def _on_prepare_completed(self, _model_path: str):
        self._prepare_failed = False
        self._midas_ready = True
        self.lbl_midas.setText("MIDAS：模型已打开")
        if self._m4_retry_pending:
            self._m4_retry_pending = False
            self._retry_unfinished_m4_task()

    def _on_prepare_failed(self, message: str):
        self._prepare_failed = True
        self._midas_ready = False
        self.lbl_midas.setText("MIDAS：准备失败")
        self._refresh_mapi_key_status(announce=False)
        QMessageBox.warning(self, "MIDAS 自动准备失败", message)

    def _on_prepare_finished(self):
        worker = self.sender()
        if worker is self._prepare_worker:
            self._prepare_worker = None
        self._refresh_upload_enabled()

    def _refresh_upload_enabled(self):
        preparing = (
            self._prepare_worker is not None and self._prepare_worker.isRunning()
        )
        mock_mode = self.cb_mock_a.isChecked()
        self.b_upload_model.setEnabled(
            not (mock_mode or self._m4_busy or preparing))
        self.ed_model.setEnabled(not mock_mode)
        if mock_mode:
            self.lbl_midas.setText("MIDAS：模拟模式（mock_a_side）")

    def _on_mock_toggled(self, checked: bool):
        if checked:
            self.lbl_midas.setText("MIDAS：模拟模式（mock_a_side）")
        else:
            self.lbl_midas.setText("MIDAS：未准备")
        self._refresh_upload_enabled()

    def _refresh_mapi_key_status(self, announce: bool = True):
        status = inspect_mapi_key()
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
                "MAPI Key：未找到，请先打开 MIDAS、打开模型并点 Apps > Connect"
            )
            self.lbl_mapi_key.setToolTip(status.guidance)
            self.lbl_mapi_key.setStyleSheet("color: #b91c1c;")
            if announce:
                QMessageBox.warning(self, "未找到 MAPI Key", status.guidance)
        return status

    def _on_refresh_mapi_key(self):
        status = self._refresh_mapi_key_status(announce=True)
        if not status.available or self.cb_mock_a.isChecked():
            return
        if self._m4_busy or self._controller.busy:
            return
        if not self._midas_ready:
            model = self.ed_model.text().strip()
            if not model:
                return
            self._m4_retry_pending = (
                self._m4_retry_pending or self._has_unfinished_m4_task()
            )
            if self._prepare_worker is None or not self._prepare_worker.isRunning():
                self._start_midas_preparation(model)
            return
        if self._has_unfinished_m4_task():
            self._retry_unfinished_m4_task()

    def _has_unfinished_m4_task(self) -> bool:
        if self._last_m4_task is None:
            return False
        task_id, exchange_dir = self._last_m4_task
        response = Path(exchange_dir) / response_filename(task_id)
        return not response.is_file()

    def _retry_unfinished_m4_task(self) -> bool:
        if self._m4_busy or self._controller.busy or self.cb_mock_a.isChecked():
            return False
        if not self._midas_ready or not self._has_unfinished_m4_task():
            return False
        task_id, exchange_dir = self._last_m4_task
        self.monitor_tab.watch(
            task_id, exchange_dir, self.grid_tab._collect_fitness_config()
        )
        return self._start_m4(task_id, exchange_dir)

    def _on_mock_failed(self, message: str):
        log_event("模拟 A 侧失败：{}".format(message))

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

    def _on_upload_clicked(self):
        if not self._choose_model():
            return
        pending = self._pending_task
        if pending and not self._controller.busy:
            self._start_m4(*pending)
            self._try_start_auto(*pending)

    def _start_m4(self, task_id: str, exchange_dir: str) -> bool:
        try:
            model = resolve_model_path(self.ed_model.text())
        except Exception as exc:  # noqa: BLE001 - 文件/后缀错误
            QMessageBox.warning(self, "模型无效", str(exc))
            return False
        started = self._controller.start(task_id, exchange_dir, model)
        if started:
            self._pending_task = None
            self._last_m4_task = (str(task_id), str(exchange_dir))
        return started

    def _on_population_exported(self, task_id: str, exchange_dir: str):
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
        try:
            resolve_model_path(self.ed_model.text())
        except Exception:  # noqa: BLE001 - 还没有上传可用模型
            if not self._choose_model():
                QMessageBox.information(
                    self, "等待上传模型",
                    "B 请求已生成并进入监控页。上传 .mcb 模型后，"
                    "会自动开始 A 侧 M4 计算。",
                )
                return
        started = self._start_m4(task_id, exchange_dir)
        if started:
            self._try_start_auto(task_id, exchange_dir)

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
        if self._pending_task and not self._controller.busy:
            task_id, exchange_dir = self._pending_task
            self._pending_task = None
            self._pending_retry.stop()
            self.monitor_tab.watch(
                task_id, exchange_dir, self.grid_tab._collect_fitness_config())
            self._start_m4(task_id, exchange_dir)
        elif not self._pending_task:
            self._pending_retry.stop()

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
        self._m4_retry_pending = False

    def _on_auto_generation_done(self, summary: dict):
        log_event(
            "自动优化第 {} 代回填 {} 个，最优 {:.4f}".format(
                summary["gen"], summary["applied"], summary["best"])
        )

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
        self._refresh_upload_enabled()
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
        self.monitor_tab._poller.shutdown()
        try:
            if not clear_stored_mapi_key():
                log_event("关闭程序时删除注册表 MAPI Key 失败")
        except Exception as exc:  # noqa: BLE001 - 退出清理不能阻塞关闭
            log_event(f"关闭程序时删除注册表 MAPI Key 失败：{exc}")
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("临时支墩智能布置优化设计程序 — 合作开发版")
    app.setFont(QFont("Microsoft YaHei", 9))

    window = JointWindow()
    window.show()

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
