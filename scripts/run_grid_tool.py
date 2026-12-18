# -*- coding: utf-8 -*-
"""启动 B/A 联合调试界面：B 生成数据，A 自动执行 M4。"""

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
