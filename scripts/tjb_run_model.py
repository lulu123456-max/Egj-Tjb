# -*- coding: utf-8 -*-
"""Import one MCT into the live MIDAS session, save it, run analysis and save stress tables."""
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


def log(msg, log_path):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with log_path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def call(method, path, body=None, timeout=120):
    return requests.request(method, BASE + path, headers=H, json=body, timeout=timeout)


def main():
    mct = Path(sys.argv[1])
    tag = sys.argv[2]
    case_dir = ROOT / "runs" / "tjb_simplified" / tag
    case_dir.mkdir(parents=True, exist_ok=True)
    log_path = case_dir / "run.log"
    log_path.write_text("", encoding="utf-8")
    log(f"new -> {call('POST','/doc/new',{}).status_code}", log_path)
    r = call("POST", "/doc/IMPORTMXT", {"Argument": str(mct)}, timeout=300)
    log(f"import {mct.name} -> {r.status_code} {r.text[:120]}", log_path)
    time.sleep(3)
    for _ in range(20):
        d = call("GET", "/db/NODE").json()
        if d.get("NODE"):
            break
        time.sleep(1)
    nodes = call("GET", "/db/NODE").json().get("NODE", {})
    stages = call("GET", "/db/STAG").json().get("STAG", {})
    log(f"loaded nodes={len(nodes)} stages={len(stages)}", log_path)
    mcb = ROOT / "runs" / "tjb_simplified" / f"{tag}.mcb"
    r = call("POST", "/doc/SAVEAS", {"Argument": str(mcb)}, timeout=300)
    log(f"saveas -> {r.status_code} {r.text[:120]}", log_path)
    time.sleep(1)
    t0 = time.time()
    r = call("POST", "/doc/ANAL", {"Assign": {}}, timeout=3600)
    log(f"ANAL -> {r.status_code} {r.text[:200]} elapsed {time.time()-t0:.1f}s", log_path)
    groups = call("GET", "/db/GRUP").json()
    (case_dir / "groups.json").write_text(json.dumps(groups, ensure_ascii=False), encoding="utf-8")
    by_name = {}
    for item in (groups.get("GRUP") or {}).values():
        if isinstance(item, dict):
            by_name[item.get("NAME")] = item
    for group in ("主拱", "系梁", "导梁"):
        item = by_name.get(group)
        if not item:
            log(f"missing group {group}", log_path)
            continue
        elems = item.get("E_LIST", [])
        arg = {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
               "NODE_ELEMS": {"KEYS": elems}, "OPT_CS": True}
        r = call("POST", "/POST/TABLE", {"Argument": arg}, timeout=600)
        path = case_dir / f"stress_{group}.json"
        path.write_text(r.text, encoding="utf-8")
        log(f"stress {group} -> {r.status_code} bytes {len(r.text)}", log_path)
    (case_dir / "stages.json").write_text(json.dumps(stages, ensure_ascii=False), encoding="utf-8")
    (case_dir / "DONE").write_text(time.strftime("%H:%M:%S"), encoding="utf-8")


if __name__ == "__main__":
    main()
