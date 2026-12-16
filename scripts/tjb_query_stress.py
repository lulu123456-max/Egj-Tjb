# -*- coding: utf-8 -*-
"""Query the live MIDAS session's construction-stage combined BeamStress tables."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import requests
import winreg

ROOT = Path(r"C:\Users\wang\Desktop\Midas_Api")
BASE = "https://moa-engineers.midasit.cn:443/civil"
KEY = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MIDAS\CVLwNX_CH\CONNECTION"), "Key")[0]
H = {"Content-Type": "application/json", "MAPI-Key": KEY}


def call(method, path, body=None, timeout=120):
    return requests.request(method, BASE + path, headers=H, json=body, timeout=timeout)


def main():
    tag = sys.argv[1]
    out = ROOT / "runs" / "tjb_simplified" / tag
    out.mkdir(parents=True, exist_ok=True)
    groups = call("GET", "/db/GRUP").json()
    (out / "groups.json").write_text(json.dumps(groups, ensure_ascii=False), encoding="utf-8")
    by_name = {v.get("NAME"): v for v in (groups.get("GRUP") or {}).values() if isinstance(v, dict)}
    for group in ("主拱", "系梁", "导梁"):
        item = by_name.get(group)
        if not item:
            print("missing", group, flush=True)
            continue
        arg = {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
               "NODE_ELEMS": {"KEYS": item["E_LIST"]},
               "LOAD_CASE_NAMES": ["合计(CS)"], "OPT_CS": True}
        t0 = time.time()
        r = call("POST", "/POST/TABLE", {"Argument": arg}, timeout=600)
        path = out / f"stress_{group}.json"
        path.write_text(r.text, encoding="utf-8")
        print(group, r.status_code, len(r.text), "bytes", round(time.time() - t0, 1), "s", flush=True)
    (out / "stages.json").write_text(call("GET", "/db/STAG").text, encoding="utf-8")
    (out / "DONE").write_text(time.strftime("%H:%M:%S"), encoding="utf-8")


if __name__ == "__main__":
    main()
