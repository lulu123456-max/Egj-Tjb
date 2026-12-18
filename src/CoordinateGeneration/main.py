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
    M4AutoRunner, PROJECT_ROOT, resolve_model_path,
)


class JointWindow(QWidget):
    """B 的初始种群导出后，自动用上传的 .mcb 模型启动 A 侧 M4。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending_task = None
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
        return True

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
        self.monitor_tab.watch(task_id, exchange_dir)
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
        self.b_upload_model.setEnabled(not busy)
        self.grid_tab.b_ga_init.setEnabled(not busy)

    def _on_m4_failed(self, message: str):
        QMessageBox.warning(
            self, "M4 计算失败",
            "{}\n\n请确认 MIDAS 已打开基础模型、切到 Base Stage 并 Connect；"
            "修正后重新生成初始种群。".format(message),
        )

    def closeEvent(self, event):
        if self._controller.busy:
            QMessageBox.warning(
                self, "M4 计算进行中", "请等待当前 M4 计算结束后再关闭窗口。",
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
