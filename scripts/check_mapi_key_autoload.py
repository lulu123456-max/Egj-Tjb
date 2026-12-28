#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MAPI Key 自动读取自检：只使用 mock 注册表和临时值，不读取真实 Key。"""
from __future__ import annotations

import os
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt import config  # noqa: E402


def _sources(env="", registry="", file_text=""):
    stack = ExitStack()
    stack.enter_context(patch.dict(os.environ, {"MAPI_KEY": env}, clear=False))
    stack.enter_context(
        patch.object(config, "_from_registry", return_value=registry)
    )
    stack.enter_context(
        patch.object(config, "_from_file", return_value=file_text)
    )
    return stack


def _check(condition, message):
    if not condition:
        raise AssertionError(message)


def main() -> int:
    try:
        with _sources(env="env-key", registry="registry-key", file_text="file-key"):
            _check(
                config.load_config("explicit-key").key == "explicit-key",
                "显式参数没有优先",
            )
            _check(
                config.inspect_mapi_key("explicit-key").source
                == config.KEY_SOURCE_EXPLICIT,
                "显式参数来源识别错误",
            )

        with _sources(env="env-key", registry="registry-key", file_text="file-key"):
            _check(config.load_config().key == "env-key", "环境变量没有优先")
            _check(
                config.inspect_mapi_key().source == config.KEY_SOURCE_ENVIRONMENT,
                "环境变量来源识别错误",
            )

        with _sources(registry="registry-key", file_text="file-key"):
            _check(config.load_config().key == "registry-key", "注册表没有优先")
            _check(
                config.inspect_mapi_key().source == config.KEY_SOURCE_REGISTRY,
                "注册表来源识别错误",
            )

        with _sources(file_text="file-key"):
            _check(config.load_config().key == "file-key", "文件回退失败")
            _check(
                config.inspect_mapi_key().source == config.KEY_SOURCE_FILE,
                "文件来源识别错误",
            )

        with _sources():
            status = config.inspect_mapi_key()
            _check(not status.available, "无 Key 时状态应为不可用")
            _check(
                "Apps > Connect" in status.guidance
                and "刷新 MAPI Key" in status.guidance,
                "无 Key 时缺少明确引导",
            )
            try:
                config.load_config()
            except RuntimeError as exc:
                _check("先打开 MIDAS Civil NX" in str(exc), "错误提示不够明确")
            else:
                raise AssertionError("无 Key 时 load_config 应报错")

        raw = "self-check-key-0123456789-abcdef"
        with _sources():
            status = config.inspect_mapi_key(raw)
        _check(status.available, "模拟 Key 应显示为可用")
        _check(status.masked_key != raw, "界面状态不能返回完整 Key")
        _check(raw not in status.masked_key, "脱敏结果仍包含完整 Key")
    except Exception as exc:  # noqa: BLE001 - 自检脚本统一返回失败
        print(f"MAPI Key 自动读取自检失败：{exc}", file=sys.stderr)
        return 1

    print("MAPI Key 自动读取自检通过（未读取真实注册表或 Key）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
