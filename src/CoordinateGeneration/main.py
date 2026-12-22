# -*- coding: utf-8 -*-
"""合作开发版主程序入口：B 侧生成坐标，A 侧按上传的 .mcb 自动执行 M4。"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtGui import QFont  # noqa: E402
from PyQt5.QtWidgets import (  # noqa: E402
    QApplication, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from src.CoordinateGeneration.grid_modeling.grid_widget import GridTab  # noqa: E402
from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab  # noqa: E402
from src.midas_opt.launch_gui import (  # noqa: E402
    M4AutoRunner, MidasPrepareWorker, PROJECT_ROOT, resolve_model_path,
)
from src.midas_opt.midas_session import log_event  # noqa: E402


class JointWindow(QWidget):
    """B 的初始种群导出后，自动用上传的 .mcb 模型启动 A 侧 M4。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending_task = None
        self._prepare_worker: MidasPrepareWorker | None = None
        self._m4_busy = False
        self._controller = M4AutoRunner(self)
        self._controller.failed.connect(self._on_m4_failed)
        self._controller.busy_changed.connect(self._on_busy_changed)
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
        self.lbl_midas = QLabel("MIDAS：未准备")
        model_row.addWidget(self.lbl_midas)
        root.addLayout(model_row)

        self.tabs = QTabWidget()
        self.grid_tab = GridTab()
        self.monitor_tab = MonitorTab()
        self.tabs.addTab(self.grid_tab, "① 建模与坐标生成")
        self.tabs.addTab(self.monitor_tab, "② 数据交换与计算进度")
        root.addWidget(self.tabs, 1)

        self.grid_tab.population_exported.connect(self._on_population_exported)
        self.setWindowTitle("场地栅格建模、M4 自动计算与进度监控")
        self.resize(1280, 840)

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
        self.lbl_midas.setText("MIDAS：模型已打开")

    def _on_prepare_failed(self, message: str):
        self.lbl_midas.setText("MIDAS：准备失败")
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
        self.b_upload_model.setEnabled(not (self._m4_busy or preparing))

    def _on_upload_clicked(self):
        if not self._choose_model():
            return
        pending = self._pending_task
        if pending and not self._controller.busy:
            self._start_m4(*pending)

    def _start_m4(self, task_id: str, exchange_dir: str) -> bool:
        try:
            model = resolve_model_path(self.ed_model.text())
        except Exception as exc:  # noqa: BLE001 - 文件/后缀错误
            QMessageBox.warning(self, "模型无效", str(exc))
            return False
        started = self._controller.start(task_id, exchange_dir, model)
        if started:
            self._pending_task = None
        return started

    def _on_population_exported(self, task_id: str, exchange_dir: str):
        # 建模页与监控页共用同一份用户输入的适应度配置，保证 score 口径一致。
        self.monitor_tab.watch(
            task_id, exchange_dir, self.grid_tab._collect_fitness_config()
        )
        self.tabs.setCurrentWidget(self.monitor_tab)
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
        self._start_m4(task_id, exchange_dir)

    def _on_busy_changed(self, busy: bool):
        self._m4_busy = bool(busy)
        self._refresh_upload_enabled()
        self.grid_tab.b_ga_init.setEnabled(not busy)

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
        if self._controller.busy or preparing:
            QMessageBox.warning(
                self, "后台任务进行中",
                "请等待当前 MIDAS 准备或 M4 计算结束后再关闭窗口。",
            )
            event.ignore()
            return
        self.monitor_tab._poller.shutdown()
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
