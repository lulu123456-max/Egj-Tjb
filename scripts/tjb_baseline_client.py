# -*- coding: utf-8 -*-
"""Client for the live MIDAS session: run analysis of the loaded 29-stage model and save stress tables."""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests
import winreg

ROOT = Path(r"C:\Users\wang\Desktop\Midas_Api")
OUT = ROOT / "runs" / "tjb_simplified" / "baseline_S29"
LOG = ROOT / "runs" / "tjb_simplified" / "baseline_S29.log"
BASE = "https://moa-engineers.midasit.cn:443/civil"
KEY = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MIDAS\CVLwNX_CH\CONNECTION"), "Key")[0]
H = {"Content-Type": "application/json", "MAPI-Key": KEY}
OUT.mkdir(parents=True, exist_ok=True)


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def call(method, path, body=None, timeout=120):
    return requests.request(method, BASE + path, headers=H, json=body, timeout=timeout)


def main():
    LOG.write_text("", encoding="utf-8")
    stag = call("GET", "/db/STAG").json()
    log(f"STAG {len(stag.get('STAG', {}))}")
    if len(stag.get("STAG", {})) != 29:
        log("ERROR: loaded model is not the 29-stage model")
        return
    log("starting analysis")
    t0 = time.time()
    r = call("POST", "/doc/ANAL", {"Assign": {}}, timeout=3600)
    log(f"ANAL {r.status_code} {r.text[:200]} elapsed {time.time()-t0:.1f}s")
    groups = call("GET", "/db/GRUP").json()
    (OUT / "groups.json").write_text(json.dumps(groups, ensure_ascii=False), encoding="utf-8")
    by_name = {}
    for item in (groups.get("GRUP") or {}).values():
        if isinstance(item, dict):
            by_name[item.get("NAME")] = item
    for group in ("主拱", "系梁", "导梁"):
        item = by_name.get(group)
        if not item:
            log(f"missing group {group}")
            continue
        elems = item.get("E_LIST", [])
        arg = {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
               "NODE_ELEMS": {"KEYS": elems}, "OPT_CS": True}
        r = call("POST", "/POST/TABLE", {"Argument": arg}, timeout=600)
        path = OUT / f"stress_{group}.json"
        path.write_text(r.text, encoding="utf-8")
        log(f"stress {group}: status {r.status_code}, bytes {len(r.text)}")
    (OUT / "stages.json").write_text(json.dumps(stag, ensure_ascii=False), encoding="utf-8")
    (OUT / "DONE").write_text(time.strftime("%H:%M:%S"), encoding="utf-8")


if __name__ == "__main__":
    main()
