#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打开 A 侧“MIDAS 并行能力探测”独立窗口。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtWidgets import QApplication  # noqa: E402

from src.midas_opt.performance_probe import (  # noqa: E402
    DEFAULT_MAX_WORKERS,
    DEFAULT_MODEL_PATH,
)
from src.midas_opt.probe_gui import PerformanceProbeWindow  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=str(DEFAULT_MODEL_PATH))
    parser.add_argument("--max-workers", type=int, default=DEFAULT_MAX_WORKERS)
    args = parser.parse_args(argv)

    app = QApplication(sys.argv[:1])
    window = PerformanceProbeWindow(
        model_path=args.model, max_workers=args.max_workers
    )
    window.show()
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
