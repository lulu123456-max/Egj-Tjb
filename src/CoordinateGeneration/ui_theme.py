# -*- coding: utf-8 -*-
"""工程控制台风格 QSS 主题加载器。

主题仅控制配色、字体、间距与控件外观，不改动任何业务控件属性或信号；
在程序入口调用 :func:`apply_theme` 即可全局生效。
"""

from src import runtime_paths

from PyQt5.QtWidgets import QApplication

# frozen 下资源位于 _MEIPASS/src/CoordinateGeneration/，与仓库层级一致
_CG_DIR = runtime_paths.resource_path("src", "CoordinateGeneration")
_QSS_PATH = _CG_DIR / "ui_theme.qss"
_ASSETS_DIR = _CG_DIR / "assets"


def load_theme() -> str:
    """读取 QSS 主题文本，并把 `__ASSETS__` 替换为图标目录的绝对路径。"""
    with _QSS_PATH.open("r", encoding="utf-8") as handle:
        style = handle.read()
    return style.replace("__ASSETS__", str(_ASSETS_DIR).replace("\\", "/"))


def apply_theme(app: QApplication | None = None) -> str:
    """把主题应用到指定（或当前）QApplication，返回主题文本。"""
    target = app or QApplication.instance()
    if target is None:
        raise RuntimeError("应用主题前需要先创建 QApplication")
    style = load_theme()
    target.setStyleSheet(style)
    return style
