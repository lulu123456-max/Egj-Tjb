# -*- coding: utf-8 -*-
"""MAPI Key 读取优先级、状态查询与脱敏显示测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt import config  # noqa: E402


def _isolated_sources(env="", registry="", file_text=""):
    stack = ExitStack()
    stack.enter_context(patch.dict(os.environ, {"MAPI_KEY": env}, clear=False))
    stack.enter_context(
        patch.object(config, "_from_registry", return_value=registry)
    )
    stack.enter_context(
        patch.object(config, "_from_file", return_value=file_text)
    )
    return stack


class TestMapiKeyResolution(unittest.TestCase):
    def test_explicit_wins_over_other_sources(self):
        with _isolated_sources(
            env="env-key", registry="registry-key", file_text="file-key"
        ):
            self.assertEqual(config.load_config("explicit-key").key, "explicit-key")
            status = config.inspect_mapi_key("explicit-key")
        self.assertEqual(status.source, config.KEY_SOURCE_EXPLICIT)
        self.assertEqual(status.source_label, "显式参数")
        self.assertTrue(status.available)

    def test_environment_wins_over_registry_and_file(self):
        with _isolated_sources(
            env="env-key", registry="registry-key", file_text="file-key"
        ):
            config_value = config.load_config()
            status = config.inspect_mapi_key()
        self.assertEqual(config_value.key, "env-key")
        self.assertEqual(status.source, config.KEY_SOURCE_ENVIRONMENT)

    def test_registry_wins_over_file(self):
        with _isolated_sources(
            registry="registry-key", file_text="file-key"
        ):
            config_value = config.load_config()
            status = config.inspect_mapi_key()
        self.assertEqual(config_value.key, "registry-key")
        self.assertEqual(status.source, config.KEY_SOURCE_REGISTRY)

    def test_file_is_last_resort(self):
        with _isolated_sources(file_text="file-key"):
            config_value = config.load_config()
            status = config.inspect_mapi_key()
        self.assertEqual(config_value.key, "file-key")
        self.assertEqual(status.source, config.KEY_SOURCE_FILE)

    def test_blank_candidates_fall_through(self):
        with _isolated_sources(
            env="   ", registry="registry-key", file_text="file-key"
        ):
            self.assertEqual(config.load_config().key, "registry-key")
        with _isolated_sources(
            env="env-key", registry="registry-key", file_text="file-key"
        ):
            self.assertEqual(config.load_config("   ").key, "env-key")
            self.assertEqual(
                config.inspect_mapi_key("   ").source,
                config.KEY_SOURCE_ENVIRONMENT,
            )

    def test_missing_key_gives_clear_guidance(self):
        with _isolated_sources():
            with self.assertRaises(RuntimeError) as context:
                config.load_config()
            status = config.inspect_mapi_key()

        message = str(context.exception)
        self.assertIn("先打开 MIDAS Civil NX", message)
        self.assertIn("Apps > Connect", message)
        self.assertIn("刷新 MAPI Key", message)
        self.assertFalse(status.available)
        self.assertEqual(status.source, config.KEY_SOURCE_MISSING)
        self.assertEqual(status.guidance, config.MISSING_KEY_GUIDANCE)
        self.assertEqual(status.masked_key, "")

    def test_inspect_never_returns_full_key(self):
        raw = "key-1234567890-abcdef"
        with _isolated_sources():
            status = config.inspect_mapi_key(raw)
        self.assertTrue(status.available)
        self.assertNotEqual(status.masked_key, raw)
        self.assertNotIn(raw, status.masked_key)
        self.assertIn("...", status.masked_key)

    def test_inspect_handles_unexpected_source_error(self):
        with patch.object(config, "_resolve_key", side_effect=OSError("boom")):
            status = config.inspect_mapi_key()
        self.assertFalse(status.available)
        self.assertEqual(status.source, config.KEY_SOURCE_MISSING)

    def test_unreadable_key_file_is_treated_as_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad-key.txt"
            path.write_bytes(b"\xff\xfe\xff")
            with patch.object(config, "KEY_FILE", path):
                self.assertEqual(config._from_file(), "")


if __name__ == "__main__":
    unittest.main()
