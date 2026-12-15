# -*- coding: utf-8 -*-
"""检查当前解释器的 Qt 平台插件是否可初始化。"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

plugin_root = configure_qt_environment()
print("QT_PLUGIN_PATH=", os.environ.get("QT_PLUGIN_PATH"))
print("QT_QPA_PLATFORM_PLUGIN_PATH=", os.environ.get("QT_QPA_PLATFORM_PLUGIN_PATH"))

from PyQt5.QtWidgets import QApplication  # noqa: E402

app = QApplication([])
print("Qt platform plugin initialized:", app.platformName())
app.quit()
