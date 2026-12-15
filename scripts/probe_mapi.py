#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MAPI 能力探针（P0）。

逐项验证仿真链路依赖的端点是否可用，输出一份 JSON 能力清单。
只读为主，唯一写操作是打开模型文件（不落盘）。

用法：
    python scripts/probe_mapi.py --model models/tjb/TJB.mcb
    python scripts/probe_mapi.py --model "E:\\...\\某某.mcb" --json runs/probe.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any

try:
    import requests
except ImportError:  # pragma: no cover
    print("缺少 requests：D:\\python\\python.exe -m pip install requests", file=sys.stderr)
    raise

BASE_URL = os.environ.get("MAPI_BASEURL", "https://moa-engineers.midasit.cn:443/civil")
DEFAULT_KEY = (
    "eyJ1ciI6Imx1bHUxMjM0NTYiLCJwZyI6ImNpdmlsIiwiY24iOiJjWE1HZ19iaVFBIn0"
    ".fb720a311bf057d4be7ec85358ca812879bc14b6e20f896c3943eaee5119918b"
)


class Mapi:
    """最小 HTTP 客户端，仅用于探针。正式实现见 src/midas_opt/mapi_client.py。"""

    def __init__(self, key: str, base_url: str = BASE_URL, timeout: float = 60.0):
        self.base_url = base_url.rstrip("/")
        self.key = key
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json", "MAPI-Key": key})

    def call(self, method: str, command: str, body: Any | None = None) -> tuple[int, Any]:
        url = self.base_url + command
        started = time.time()
        try:
            response = self.session.request(method, url, json=body, timeout=self.timeout)
        except Exception as exc:  # 网络层失败
            return -1, {"error": f"{type(exc).__name__}: {exc}"}
        elapsed = round(time.time() - started, 2)
        try:
            payload = response.json()
        except ValueError:
            payload = {"text": response.text[:500]}
        if isinstance(payload, dict):
            payload.setdefault("_elapsed_s", elapsed)
        return response.status_code, payload


def probe(model_path: str, key: str) -> dict:
    api = Mapi(key)
    report: dict[str, Any] = {"model": model_path, "steps": []}

    def step(name: str, method: str, command: str, body: Any = None) -> tuple[int, Any]:
        status, payload = api.call(method, command, body)
        summary = ""
        if isinstance(payload, dict):
            if "error" in payload:
                summary = json.dumps(payload["error"], ensure_ascii=False)[:200]
            else:
                keys = [k for k in payload.keys() if not k.startswith("_")]
                summary = f"keys={keys[:6]}"
        report["steps"].append(
            {"name": name, "method": method, "command": command, "status": status,
             "summary": summary, "elapsed_s": payload.get("_elapsed_s") if isinstance(payload, dict) else None}
        )
        return status, payload

    status, payload = step("打开模型", "Post", "/doc/open", {"Argument": model_path})
    if status != 200:
        report["fatal"] = "无法打开模型，后续步骤跳过"
        return report

    status, stag = step("施工阶段", "Get", "/db/STAG", {})
    if status == 200 and isinstance(stag, dict):
        items = stag.get("STAG", {})
        report["stage_count"] = len(items)

    status, grup = step("结构组", "Get", "/db/GRUP", {})
    if status == 200 and isinstance(grup, dict):
        groups = grup.get("GRUP", {})
        report["group_count"] = len(groups)
        report["groups"] = {
            key_: {"name": value.get("NAME", ""),
                   "nodes": len(value.get("N_LIST", []) or []),
                   "elems": len(value.get("E_LIST", []) or [])}
            for key_, value in list(groups.items())[:80]
        }

    step("节点库", "Get", "/db/NODE", {})
    step("单元库", "Get", "/db/ELEM", {})
    step("支承", "Get", "/db/CONS", {})
    step("分析", "Post", "/doc/Anal", {})

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="MAPI 能力探针")
    parser.add_argument("--model", required=True, help=".mcb 绝对路径")
    parser.add_argument("--key", default=os.environ.get("MAPI_KEY", DEFAULT_KEY))
    parser.add_argument("--json", help="把报告写到指定路径")
    args = parser.parse_args()

    if not os.path.isfile(args.model):
        print(f"模型不存在：{args.model}", file=sys.stderr)
        return 2

    report = probe(os.path.abspath(args.model), args.key)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json:
        os.makedirs(os.path.dirname(os.path.abspath(args.json)), exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as handle:
            handle.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
