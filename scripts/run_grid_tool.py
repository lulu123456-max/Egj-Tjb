# -*- coding: utf-8 -*-
"""启动合作开发版栅格建模工具。"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from src.CoordinateGeneration.main import main  # noqa: E402


if __name__ == "__main__":
    main()
