# -*- coding: utf-8 -*-
"""运行时路径入口：兼容 ``src.midas_opt``（主程序）与 ``midas_opt``（独立脚本）两种导入方式。

PyInstaller 打包时始终走 ``from .. import runtime_paths``，即 ``src.runtime_paths``。
"""
from __future__ import annotations

try:
    from .. import runtime_paths
except (ImportError, ValueError):  # pragma: no cover - scripts 把 src 加入 sys.path
    import importlib

    runtime_paths = importlib.import_module("runtime_paths")

__all__ = ["runtime_paths"]
