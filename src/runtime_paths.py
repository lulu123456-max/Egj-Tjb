# -*- coding: utf-8 -*-
"""统一运行时路径：兼容源码运行与 PyInstaller frozen 打包。

源码模式（开发/测试）：
    - 资源根目录 = 项目根目录
    - 数据根目录 = 项目根目录（保持 ``exports/``、``runs/exchange`` 等既有布局）

frozen 模式（PyInstaller onedir）：
    - 资源根目录 = ``sys._MEIPASS``（只读的 ``_internal/``，存放 qss/assets/models/html）
    - 数据根目录 = exe 同级 ``data/``（可写，升级替换 ``_internal`` 时数据不丢）

可通过环境变量 ``TJB_DATA_DIR`` 覆盖数据根目录，便于便携部署或自动化测试。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

DATA_DIR_ENV = "TJB_DATA_DIR"
DATA_DIR_NAME = "data"


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打包后的可执行程序中。"""
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """exe 所在目录（frozen）或项目根目录（源码）。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    # src/runtime_paths.py -> 项目根目录
    return Path(__file__).resolve().parents[1]


def resource_dir() -> Path:
    """只读资源根目录：qss / assets / models / html 都按仓库原有相对层级存放。"""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        return Path(meipass) if meipass else app_dir()
    return Path(__file__).resolve().parents[1]


def data_dir() -> Path:
    """可写数据根目录：运行产物、日志、导出结果与 MAPI Key 文件。"""
    override = os.environ.get(DATA_DIR_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if is_frozen():
        return app_dir() / DATA_DIR_NAME
    return Path(__file__).resolve().parents[1]


def resource_path(*parts: str) -> Path:
    """按仓库相对层级定位只读资源，如 ``resource_path("src", "midas_opt", "x.html")``。"""
    return resource_dir().joinpath(*parts)


def exchange_dir() -> Path:
    return data_dir() / "runs" / "exchange"


def exports_dir() -> Path:
    return data_dir() / "exports"


def logs_dir() -> Path:
    return data_dir() / "runs" / "logs"


def launch_eval_dir() -> Path:
    return data_dir() / "runs" / "launch_eval"


def models_dir() -> Path:
    """模型根目录：优先用户可替换的 ``data/models``，否则用随包分发的资源副本。"""
    user_models = data_dir() / "models"
    if user_models.is_dir():
        return user_models
    return resource_dir() / "models"


def key_file() -> Path:
    return data_dir() / "_mapi_key.txt"


def ensure_data_dirs() -> Path:
    """启动时创建必要的可写目录，返回数据根目录；失败不阻断启动。"""
    root = data_dir()
    for directory in (root, exports_dir(), exchange_dir(),
                      logs_dir(), launch_eval_dir()):
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return root
