# -*- coding: utf-8 -*-
"""Client for the live MIDAS session: import a variant, analyze, save stress tables."""
from __future__ import annotations

import json
import sys
import threading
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
    save_current = sys.argv[3] if len(sys.argv) > 3 else None
    out = ROOT / "runs" / "tjb_simplified" / tag
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / "run.log"
    log_path.write_text("", encoding="utf-8")
    if save_current:
        r = call("POST", "/doc/SAVEAS", {"Argument": save_current}, timeout=300)
        log(f"save current -> {r.status_code} {r.text[:100]}", log_path)
    r = call("POST", "/doc/new", {}, timeout=60)
    log(f"new -> {r.status_code} {r.text[:100]}", log_path)
    r = call("POST", "/doc/IMPORTMXT", {"Argument": str(mct)}, timeout=300)
    log(f"import {mct.name} -> {r.status_code} {r.text[:160]}", log_path)
    time.sleep(4)
    for _ in range(20):
        d = call("GET", "/db/NODE", timeout=30).json()
        if d.get("NODE"):
            break
        time.sleep(2)
    counts = {}
    for code in ("NODE", "ELEM", "STAG"):
        d = call("GET", "/db/" + code, timeout=30).json()
        counts[code] = len(d.get(code, {}))
    log(f"loaded {counts}", log_path)
    mcb = out / f"{tag}.mcb"
    r = call("POST", "/doc/SAVEAS", {"Argument": str(mcb)}, timeout=300)
    log(f"saveas -> {r.status_code} {r.text[:100]}", log_path)

    def analyse():
        try:
            t0 = time.time()
            resp = call("POST", "/doc/ANAL", {"Assign": {}}, timeout=7200)
            log(f"ANAL returned {resp.status_code} {resp.text[:160]} elapsed {time.time()-t0:.1f}s", log_path)
        except Exception as exc:
            log(f"ANAL exception {type(exc).__name__}: {exc}", log_path)

    threading.Thread(target=analyse, daemon=True).start()
    log("analysis request started", log_path)
    time.sleep(15)
    finished = False
    for _ in range(240):
        time.sleep(10)
        try:
            r = call("GET", "/db/STAG", timeout=8)
            if r.status_code == 200:
                probe = {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
                         "NODE_ELEMS": {"KEYS": [1136]}, "LOAD_CASE_NAMES": ["合计(CS)"], "OPT_CS": True}
                tr = call("POST", "/POST/TABLE", {"Argument": probe}, timeout=30)
                if tr.status_code == 200 and '"DATA"' in tr.text:
                    finished = True
                    break
        except Exception:
            continue
    log(f"analysis finished={finished}", log_path)
    groups = call("GET", "/db/GRUP", timeout=60).json()
    (out / "groups.json").write_text(json.dumps(groups, ensure_ascii=False), encoding="utf-8")
    by_name = {v.get("NAME"): v for v in (groups.get("GRUP") or {}).values() if isinstance(v, dict)}
    for group in ("主拱", "系梁", "导梁"):
        item = by_name.get(group)
        if not item:
            log(f"missing group {group}", log_path)
            continue
        arg = {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
               "NODE_ELEMS": {"KEYS": item.get("E_LIST", [])},
               "LOAD_CASE_NAMES": ["合计(CS)"], "OPT_CS": True}
        t0 = time.time()
        r = call("POST", "/POST/TABLE", {"Argument": arg}, timeout=600)
        (out / f"stress_{group}.json").write_text(r.text, encoding="utf-8")
        log(f"stress {group} {r.status_code} {len(r.text)} bytes {time.time()-t0:.1f}s", log_path)
    (out / "stages.json").write_text(call("GET", "/db/STAG", timeout=60).text, encoding="utf-8")
    (out / "DONE").write_text(time.strftime("%H:%M:%S"), encoding="utf-8")


if __name__ == "__main__":
    main()
