# -*- coding: utf-8 -*-
"""Launch a clean MIDAS session, import the reduced model, analyze it and save stress tables."""
from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

import requests
import winreg

ROOT = Path(r"C:\Users\wang\Desktop\Midas_Api")
OUT = ROOT / "runs" / "tjb_simplified" / "reduced_S29"
LOG = ROOT / "runs" / "tjb_simplified" / "reduced_session.log"
MCT = ROOT / "runs" / "tjb_simplified" / "TJB_S29_reduced.mct"
MCB = ROOT / "runs" / "tjb_simplified" / "TJB_S29_reduced.mcb"
CVL = r"D:\软件安装\Midas Civil NX\CVLw.exe"
BASE = "https://moa-engineers.midasit.cn:443/civil"
KEY = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MIDAS\CVLwNX_CH\CONNECTION"), "Key")[0]
H = {"Content-Type": "application/json", "MAPI-Key": KEY}
OUT.mkdir(parents=True, exist_ok=True)


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def call(method, path, body=None, timeout=30):
    return requests.request(method, BASE + path, headers=H, json=body, timeout=timeout)


def main():
    LOG.write_text("", encoding="utf-8")
    log("launching MIDAS")
    proc = subprocess.Popen([CVL], cwd=r"D:\软件安装\Midas Civil NX")
    time.sleep(25)
    connected = False
    for _ in range(8):
        try:
            if call("POST", "/doc/new", {}, timeout=10).status_code == 200:
                connected = True
                break
        except Exception:
            pass
        time.sleep(2)
    if not connected:
        log("client not connected")
        proc.terminate()
        return
    log("connected")
    r = call("POST", "/doc/IMPORTMXT", {"Argument": str(MCT)}, timeout=300)
    log(f"import -> {r.status_code} {r.text[:120]}")
    time.sleep(4)
    counts = {}
    for code in ("NODE", "ELEM", "STAG"):
        try:
            d = call("GET", "/db/" + code, timeout=30).json()
            counts[code] = len(d.get(code, {}))
        except Exception as e:
            counts[code] = f"ERR {type(e).__name__}"
    log(f"loaded {counts}")
    r = call("POST", "/doc/SAVEAS", {"Argument": str(MCB)}, timeout=300)
    log(f"saveas -> {r.status_code} {r.text[:120]}")

    result = {}

    def analyse():
        try:
            t0 = time.time()
            resp = call("POST", "/doc/ANAL", {"Assign": {}}, timeout=7200)
            log(f"ANAL returned {resp.status_code} {resp.text[:160]} elapsed {time.time()-t0:.1f}s")
        except Exception as exc:
            log(f"ANAL exception {type(exc).__name__}: {exc}")

    thread = threading.Thread(target=analyse, daemon=True)
    thread.start()
    log("analysis request started")
    time.sleep(20)
    finished = False
    for _ in range(240):
        time.sleep(15)
        try:
            r = call("GET", "/db/STAG", timeout=8)
            if r.status_code == 200:
                # A quick table probe: only accept once results are readable.
                probe = {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
                         "NODE_ELEMS": {"KEYS": [1136]}, "LOAD_CASE_NAMES": ["合计(CS)"], "OPT_CS": True}
                tr = call("POST", "/POST/TABLE", {"Argument": probe}, timeout=30)
                if tr.status_code == 200 and '"DATA"' in tr.text:
                    log("analysis appears complete")
                    finished = True
                    break
        except Exception:
            continue
    if not finished:
        log("analysis did not finish within polling window")
    groups = call("GET", "/db/GRUP", timeout=60).json()
    (OUT / "groups.json").write_text(json.dumps(groups, ensure_ascii=False), encoding="utf-8")
    by_name = {v.get("NAME"): v for v in (groups.get("GRUP") or {}).values() if isinstance(v, dict)}
    for group in ("主拱", "系梁", "导梁"):
        item = by_name.get(group)
        if not item:
            log(f"missing group {group}")
            continue
        arg = {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
               "NODE_ELEMS": {"KEYS": item.get("E_LIST", [])},
               "LOAD_CASE_NAMES": ["合计(CS)"], "OPT_CS": True}
        t0 = time.time()
        r = call("POST", "/POST/TABLE", {"Argument": arg}, timeout=600)
        path = OUT / f"stress_{group}.json"
        path.write_text(r.text, encoding="utf-8")
        log(f"stress {group} {r.status_code} {len(r.text)} bytes {time.time()-t0:.1f}s")
    (OUT / "stages.json").write_text(call("GET", "/db/STAG", timeout=60).text, encoding="utf-8")
    (OUT / "DONE").write_text(time.strftime("%H:%M:%S"), encoding="utf-8")
    log("done; keeping MIDAS session alive")
    # Keep session alive for follow-up queries/triggers.
    while True:
        time.sleep(30)


if __name__ == "__main__":
    main()
