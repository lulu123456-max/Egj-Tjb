# -*- coding: utf-8 -*-
"""合作开发版主程序入口：场地栅格建模、坐标 JSON 导出与进度监控。"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtGui import QFont  # noqa: E402
from PyQt5.QtWidgets import QApplication, QTabWidget  # noqa: E402

from src.CoordinateGeneration.grid_modeling.grid_widget import GridTab  # noqa: E402
from src.CoordinateGeneration.monitoring.monitor_tab import MonitorTab  # noqa: E402


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("临时支墩智能布置优化设计程序 — 合作开发版")
    app.setFont(QFont("Microsoft YaHei", 9))

    tabs = QTabWidget()
    grid_tab = GridTab()
    monitor_tab = MonitorTab()
    tabs.addTab(grid_tab, "① 建模与坐标生成")
    tabs.addTab(monitor_tab, "② 数据交换与计算进度")

    # 导出初始种群后：切换到监控页并开始轮询该任务
    def on_population_exported(task_id, exchange_dir):
        monitor_tab.watch(task_id, exchange_dir)
        tabs.setCurrentWidget(monitor_tab)

    grid_tab.population_exported.connect(on_population_exported)

    tabs.setWindowTitle("场地栅格建模与 MIDAS 坐标 JSON 导出")
    tabs.resize(1280, 800)
    tabs.show()

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
