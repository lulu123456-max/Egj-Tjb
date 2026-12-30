# -*- coding: utf-8 -*-
"""Qt 运行环境初始化。

用于解决 Windows 下 PyQt5 启动报错：
"This application failed to start because no Qt platform plugin could be initialized."

常见原因是环境变量 QT_PLUGIN_PATH / QT_QPA_PLATFORM_PLUGIN_PATH 指向了
其他 Python 环境或旧版本 PyQt5 的插件目录。本模块在导入 PyQt5 之前，
自动把插件路径切换为当前项目 .venv 中的 PyQt5 插件目录。
"""

import os
import sys


def _project_root():
    # 当前文件：src/CoordinateGeneration/qt_runtime.py
    # parents: CoordinateGeneration -> src -> 项目根目录
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _prefixes():
    values = []
    for value in (sys.prefix, sys.base_prefix, os.path.join(_project_root(), ".venv")):
        if value and value not in values:
            values.append(value)
    return values


def _candidate_plugin_dirs():
    relative_dirs = (
        os.path.join("Lib", "site-packages", "PyQt5", "Qt5", "plugins"),
        os.path.join("Lib", "site-packages", "PyQt5", "Qt", "plugins"),
        # conda / Anaconda 布局：插件位于 <prefix>/Library/plugins
        os.path.join("Library", "plugins"),
    )
    for prefix in _prefixes():
        for relative_dir in relative_dirs:
            yield os.path.join(prefix, relative_dir)


def _configure_fonts():
    """offscreen/minimal 下指定系统字体目录，避免 Qt 刷屏打印找不到字体。"""
    if os.environ.get("QT_QPA_PLATFORM", "").lower() not in {"offscreen", "minimal"}:
        return
    current = os.environ.get("QT_QPA_FONTDIR")
    if current and os.path.isdir(current):
        return
    windir = os.environ.get("WINDIR") or os.path.join(
        os.environ.get("SystemRoot", "C:\\"), "Windows",
    )
    candidates = [os.path.join(windir, "Fonts")]
    for prefix in _prefixes():
        candidates.extend((
            os.path.join(prefix, "Lib", "site-packages", "PyQt5", "Qt5", "lib", "fonts"),
            os.path.join(prefix, "Lib", "site-packages", "PyQt5", "Qt", "lib", "fonts"),
        ))
    for directory in candidates:
        if os.path.isdir(directory):
            os.environ["QT_QPA_FONTDIR"] = directory
            return


def configure_qt_environment():
    """配置当前解释器对应的 Qt 插件路径，返回 plugins 目录；未找到返回 None。

    frozen（PyInstaller）模式下插件目录由 PyInstaller 的 runtime hook 设置，
    此处必须直接返回，否则末尾「清理指向其他环境的 QT_PLUGIN_PATH」会把
    ``_MEIPASS/PyQt5/Qt5/plugins`` 误判为外部残留并删除，导致启动即 Qt 插件报错。
    """
    _configure_fonts()
    if getattr(sys, "frozen", False):
        return None
    plugin_root = None
    platforms_dir = None

    for candidate in _candidate_plugin_dirs():
        candidate_platforms = os.path.join(candidate, "platforms")
        qwindows = os.path.join(candidate_platforms, "qwindows.dll")
        if os.path.isfile(qwindows):
            plugin_root = candidate
            platforms_dir = candidate_platforms
            break

    if plugin_root and platforms_dir:
        # 关键：覆盖其他项目残留的 QT_PLUGIN_PATH。
        os.environ["QT_PLUGIN_PATH"] = plugin_root
        os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = platforms_dir

        # Qt5/bin 中有 Qt5Core.dll 等依赖，加入 PATH / DLL 搜索路径。
        qt_bin_dir = os.path.join(os.path.dirname(plugin_root), "bin")
        if os.path.isdir(qt_bin_dir):
            current_path = os.environ.get("PATH", "")
            if qt_bin_dir not in current_path.split(os.pathsep):
                os.environ["PATH"] = qt_bin_dir + os.pathsep + current_path
            try:
                os.add_dll_directory(qt_bin_dir)
            except (AttributeError, OSError):
                pass
        return plugin_root

    # 未找到当前环境插件时，清理失效或指向其他环境的路径，避免继续误加载。
    for key in ("QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"):
        value = os.environ.get(key)
        if value and (not os.path.isdir(value) or not any(
                os.path.normcase(value).startswith(os.path.normcase(prefix))
                for prefix in _prefixes())):
            os.environ.pop(key, None)
    return None
