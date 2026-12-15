# -*- coding: utf-8 -*-
"""连接配置：Key 与 base_url 的唯一来源。

优先级：显式参数 > 环境变量 > 注册表 > 本地文件。
不要把 Key 写进仓库（.gitignore 已排除 _mapi_key.txt）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_BASE_URL = "https://moa-engineers.midasit.cn:443/civil"
REGISTRY_PATH = r"Software\MIDAS\CVLwNX_CH\CONNECTION"
KEY_FILE = Path(__file__).resolve().parents[2] / "_mapi_key.txt"


@dataclass(frozen=True)
class MapiConfig:
    base_url: str = DEFAULT_BASE_URL
    key: str = ""
    timeout_s: float = 120.0
    retries: int = 2

    def masked_key(self) -> str:
        if len(self.key) <= 12:
            return "*" * len(self.key)
        return f"{self.key[:8]}...{self.key[-6:]}"


def _from_registry() -> str:
    try:
        import winreg  # Windows only
    except ImportError:
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_PATH) as handle:
            value, _ = winreg.QueryValueEx(handle, "Key")
            return str(value).strip()
    except OSError:
        return ""


def _from_file() -> str:
    if KEY_FILE.is_file():
        return KEY_FILE.read_text(encoding="utf-8").strip()
    return ""


def load_config(key: str | None = None, base_url: str | None = None) -> MapiConfig:
    resolved_key = (key or os.environ.get("MAPI_KEY") or _from_registry() or _from_file()).strip()
    if not resolved_key:
        raise RuntimeError(
            "找不到 MAPI Key：设置环境变量 MAPI_KEY、写入 _mapi_key.txt，"
            "或在 MIDAS NX 里连接一次让其写入注册表。"
        )
    return MapiConfig(
        base_url=(base_url or os.environ.get("MAPI_BASEURL") or DEFAULT_BASE_URL).rstrip("/"),
        key=resolved_key,
        timeout_s=float(os.environ.get("MAPI_TIMEOUT", "120")),
    )
