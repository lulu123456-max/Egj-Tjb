# -*- coding: utf-8 -*-
"""合作开发版主程序入口：场地栅格建模与坐标 JSON 导出。"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtWidgets import QApplication  # noqa: E402
from PyQt5.QtGui import QFont

from src.CoordinateGeneration.grid_modeling.grid_widget import GridTab


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("临时支墩智能布置优化设计程序 — 合作开发版")
    app.setFont(QFont("Microsoft YaHei", 9))

    window = GridTab()
    window.setWindowTitle("场地栅格建模与 MIDAS 坐标 JSON 导出")
    window.resize(1280, 800)
    window.show()

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
