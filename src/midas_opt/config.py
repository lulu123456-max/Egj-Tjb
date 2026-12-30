# -*- coding: utf-8 -*-
"""连接配置：Key 与 base_url 的唯一来源。

优先级：显式参数 > 环境变量 > 注册表 > 本地文件。
不要把 Key 写进仓库（.gitignore 已排除 _mapi_key.txt）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ._runtime import runtime_paths

DEFAULT_BASE_URL = "https://moa-engineers.midasit.cn:443/civil"
REGISTRY_PATH = r"Software\MIDAS\CVLwNX_CH\CONNECTION"
# 源码模式为项目根/_mapi_key.txt；frozen 模式为 exe 同级 data/_mapi_key.txt
KEY_FILE = runtime_paths.key_file()
KEY_SOURCE_EXPLICIT = "explicit"
KEY_SOURCE_ENVIRONMENT = "environment"
KEY_SOURCE_REGISTRY = "registry"
KEY_SOURCE_FILE = "file"
KEY_SOURCE_MISSING = "missing"
KEY_SOURCE_LABELS = {
    KEY_SOURCE_EXPLICIT: "显式参数",
    KEY_SOURCE_ENVIRONMENT: "环境变量",
    KEY_SOURCE_REGISTRY: "Windows 注册表",
    KEY_SOURCE_FILE: "本地 Key 文件",
    KEY_SOURCE_MISSING: "未找到",
}
MISSING_KEY_GUIDANCE = (
    "找不到 MAPI Key。请先打开 MIDAS Civil NX，打开一个模型并点 Apps > Connect；"
    "再点联调界面上的“刷新 MAPI Key”。也可设置环境变量 MAPI_KEY 或写入 "
    "_mapi_key.txt。"
)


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


@dataclass(frozen=True)
class MapiKeyStatus:
    """供界面显示用的 MAPI Key 状态；不携带完整 Key。"""

    available: bool
    source: str
    masked_key: str = ""
    guidance: str = ""

    @property
    def source_label(self) -> str:
        return KEY_SOURCE_LABELS.get(self.source, self.source)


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
        try:
            return KEY_FILE.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            return ""
    return ""


def _resolve_key(key: str | None = None) -> tuple[str, str]:
    """按约定优先级返回 (Key, 来源)；空白候选值不占用优先级。"""
    if isinstance(key, str):
        value = key.strip()
        if value:
            return value, KEY_SOURCE_EXPLICIT

    value = (os.environ.get("MAPI_KEY") or "").strip()
    if value:
        return value, KEY_SOURCE_ENVIRONMENT

    value = _from_registry().strip()
    if value:
        return value, KEY_SOURCE_REGISTRY

    value = _from_file().strip()
    if value:
        return value, KEY_SOURCE_FILE

    return "", KEY_SOURCE_MISSING


def inspect_mapi_key(key: str | None = None) -> MapiKeyStatus:
    """读取当前可用的 Key 状态，用于界面显示，不返回完整 Key。"""
    try:
        resolved_key, source = _resolve_key(key)
    except Exception:  # noqa: BLE001 - 状态查询不能拖垮界面启动
        return MapiKeyStatus(
            available=False,
            source=KEY_SOURCE_MISSING,
            guidance=MISSING_KEY_GUIDANCE,
        )
    if not resolved_key:
        return MapiKeyStatus(
            available=False,
            source=KEY_SOURCE_MISSING,
            guidance=MISSING_KEY_GUIDANCE,
        )
    return MapiKeyStatus(
        available=True,
        source=source,
        masked_key=MapiConfig(key=resolved_key).masked_key(),
    )


def clear_stored_mapi_key() -> bool:
    """删除 MIDAS 写入注册表的 Key；不存在时视为已清理。"""
    try:
        import winreg  # Windows only
    except ImportError:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            REGISTRY_PATH,
            0,
            winreg.KEY_SET_VALUE,
        ) as handle:
            winreg.DeleteValue(handle, "Key")
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def load_config(key: str | None = None, base_url: str | None = None) -> MapiConfig:
    resolved_key, _ = _resolve_key(key)
    if not resolved_key:
        raise RuntimeError(MISSING_KEY_GUIDANCE)
    return MapiConfig(
        base_url=(base_url or os.environ.get("MAPI_BASEURL") or DEFAULT_BASE_URL).rstrip("/"),
        key=resolved_key,
        timeout_s=float(os.environ.get("MAPI_TIMEOUT", "120")),
    )
