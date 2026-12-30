# -*- coding: utf-8 -*-
"""运行时路径适配（PyInstaller frozen）与 frozen 下 Qt 插件守卫的单元测试。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src import runtime_paths

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestRuntimePathsSourceMode(unittest.TestCase):
    """源码模式：保持既有布局，不影响开发与测试。"""

    def test_source_mode_layout(self):
        if runtime_paths.is_frozen():
            self.skipTest("仅在源码模式下运行")
        self.assertEqual(runtime_paths.resource_dir(), PROJECT_ROOT)
        self.assertEqual(runtime_paths.data_dir(), PROJECT_ROOT)
        self.assertEqual(runtime_paths.exchange_dir(),
                         PROJECT_ROOT / "runs" / "exchange")
        self.assertEqual(runtime_paths.exports_dir(), PROJECT_ROOT / "exports")
        self.assertEqual(runtime_paths.logs_dir(),
                         PROJECT_ROOT / "runs" / "logs")
        self.assertEqual(runtime_paths.key_file(),
                         PROJECT_ROOT / "_mapi_key.txt")
        self.assertEqual(
            runtime_paths.resource_path("src", "CoordinateGeneration", "ui_theme.qss"),
            PROJECT_ROOT / "src" / "CoordinateGeneration" / "ui_theme.qss")

    def test_consumers_use_runtime_paths(self):
        """各模块常量必须来自 runtime_paths，避免 frozen 下指向只读目录。"""
        if runtime_paths.is_frozen():
            self.skipTest("仅在源码模式下运行")
        from src.CoordinateGeneration.monitoring import progress_model
        from src.midas_opt import config, launch_gui, midas_session
        self.assertEqual(progress_model.default_exchange_dir(),
                         runtime_paths.exchange_dir())
        self.assertEqual(config.KEY_FILE, runtime_paths.key_file())
        self.assertEqual(launch_gui.DEFAULT_EXCHANGE_DIR,
                         runtime_paths.exchange_dir())
        self.assertEqual(launch_gui.DEFAULT_RUN_DIR,
                         runtime_paths.launch_eval_dir())
        self.assertEqual(midas_session.LOG_PATH.parent, runtime_paths.logs_dir())
        self.assertEqual(midas_session.OWNED_INSTANCES_PATH.parent,
                         runtime_paths.logs_dir())


class TestRuntimePathsFrozenMode(unittest.TestCase):
    """frozen 模式：资源只读、数据落在 exe 同级 data/。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.meipass = root / "_internal"
        self.app_exe = root / "顶推临时支墩设计优化软件.exe"
        self.meipass.mkdir()
        self.app_exe.write_bytes(b"")
        patcher = mock.patch.multiple(
            sys, frozen=True, _MEIPASS=str(self.meipass),
            executable=str(self.app_exe), create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env_patcher = mock.patch.dict(
            "os.environ", {}, clear=False)
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)
        import os
        os.environ.pop(runtime_paths.DATA_DIR_ENV, None)

    def test_frozen_layout(self):
        self.assertTrue(runtime_paths.is_frozen())
        self.assertEqual(runtime_paths.resource_dir(), self.meipass)
        self.assertEqual(runtime_paths.data_dir(),
                         self.app_exe.parent / "data")
        data = self.app_exe.parent / "data"
        self.assertEqual(runtime_paths.exchange_dir(),
                         data / "runs" / "exchange")
        self.assertEqual(runtime_paths.exports_dir(), data / "exports")
        self.assertEqual(runtime_paths.logs_dir(), data / "runs" / "logs")
        self.assertEqual(runtime_paths.launch_eval_dir(),
                         data / "runs" / "launch_eval")
        self.assertEqual(runtime_paths.key_file(), data / "_mapi_key.txt")
        self.assertEqual(
            runtime_paths.resource_path("src", "CoordinateGeneration", "ui_theme.qss"),
            self.meipass / "src" / "CoordinateGeneration" / "ui_theme.qss")

    def test_data_dir_env_override(self):
        import os
        override = Path(self.tmp.name) / "custom_data"
        os.environ[runtime_paths.DATA_DIR_ENV] = str(override)
        self.assertEqual(runtime_paths.data_dir(), override.resolve())
        self.assertEqual(runtime_paths.exports_dir(), override / "exports")

    def test_models_dir_prefers_user_data(self):
        data_models = self.app_exe.parent / "data" / "models"
        data_models.mkdir(parents=True)
        self.assertEqual(runtime_paths.models_dir(), data_models)
        self.assertEqual(
            runtime_paths.resource_path("models"), self.meipass / "models")

    def test_models_dir_falls_back_to_bundled(self):
        self.assertEqual(runtime_paths.models_dir(), self.meipass / "models")

    def test_ensure_data_dirs_creates_layout(self):
        root = runtime_paths.ensure_data_dirs()
        self.assertEqual(root, self.app_exe.parent / "data")
        for directory in (runtime_paths.exports_dir(),
                          runtime_paths.exchange_dir(),
                          runtime_paths.logs_dir(),
                          runtime_paths.launch_eval_dir()):
            self.assertTrue(directory.is_dir(), str(directory))

    def test_qt_environment_does_not_touch_plugin_path_when_frozen(self):
        """frozen 下不得清理 PyInstaller runtime hook 设置的插件路径。"""
        import os
        from src.CoordinateGeneration import qt_runtime
        bundled_plugins = str(self.meipass / "PyQt5" / "Qt5" / "plugins")
        os.environ["QT_PLUGIN_PATH"] = bundled_plugins
        os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = str(
            Path(bundled_plugins) / "platforms")
        result = qt_runtime.configure_qt_environment()
        self.assertIsNone(result)
        self.assertEqual(os.environ["QT_PLUGIN_PATH"], bundled_plugins)

    def test_resource_helpers_read_bundled_template(self):
        template = self.meipass / "src" / "midas_opt" / "launch_stage_viewer.html"
        template.parent.mkdir(parents=True, exist_ok=True)
        template.write_text("<html>ok</html>", encoding="utf-8")
        self.assertEqual(
            runtime_paths.resource_path(
                "src", "midas_opt", "launch_stage_viewer.html").read_text(
                    encoding="utf-8"),
            "<html>ok</html>")


if __name__ == "__main__":
    unittest.main()
