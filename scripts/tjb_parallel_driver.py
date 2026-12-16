# -*- coding: utf-8 -*-
"""One-session TJB driver: baseline 29-stage run, then wait for simplified-model triggers."""
from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import requests
import winreg

ROOT = Path(r"C:\Users\wang\Desktop\Midas_Api")
OUT_DIR = ROOT / "runs" / "tjb_simplified"
LOG = OUT_DIR / "driver.log"
TRIGGER = OUT_DIR / "trigger.json"
DONE = OUT_DIR / "done.json"
CVL = r"D:\软件安装\Midas Civil NX\CVLw.exe"
BASE = "https://moa-engineers.midasit.cn:443/civil"
KEY = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MIDAS\CVLwNX_CH\CONNECTION"), "Key")[0]
HEADERS = {"Content-Type": "application/json", "MAPI-Key": KEY}
OUT_DIR.mkdir(parents=True, exist_ok=True)


def log(message):
    line = f"[{time.strftime('%H:%M:%S')}] {message}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def call(method, path, body=None, timeout=120):
    return requests.request(method, BASE + path, headers=HEADERS, json=body, timeout=timeout)


def wait_client():
    for _ in range(40):
        r = call("POST", "/doc/new", {}, timeout=20)
        if r.status_code == 200:
            return True
        time.sleep(2)
    return False


def import_and_save(mct_path: Path, mcb_path: Path):
    r = call("POST", "/doc/IMPORTMXT", {"Argument": str(mct_path)}, timeout=300)
    log(f"IMPORTMXT {mct_path.name} -> {r.status_code} {r.text[:120]}")
    if r.status_code != 200:
        raise RuntimeError("import failed")
    r = call("POST", "/doc/SAVEAS", {"Argument": str(mcb_path)}, timeout=300)
    log(f"SAVEAS {mcb_path.name} -> {r.status_code} {r.text[:120]}")


def query_tables(tag):
    case_dir = OUT_DIR / tag
    case_dir.mkdir(parents=True, exist_ok=True)
    groups = call("GET", "/db/GRUP", timeout=60).json().get("GRUP", {})
    (case_dir / "groups.json").write_text(json.dumps(groups, ensure_ascii=False), encoding="utf-8")
    for group in ("主拱", "系梁", "导梁"):
        elems = [e for e in (groups.get(group) or {}).get("E_LIST", [])] if isinstance(groups.get(group), dict) else None
        if not elems:
            for item in groups.values():
                if isinstance(item, dict) and item.get("NAME") == group:
                    elems = item.get("E_LIST", [])
                    break
        if not elems:
            log(f"group {group} not found")
            continue
        arg = {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
               "NODE_ELEMS": {"KEYS": elems}, "OPT_CS": True}
        r = call("POST", "/POST/TABLE", {"Argument": arg}, timeout=300)
        path = case_dir / f"stress_{group}.json"
        path.write_text(r.text, encoding="utf-8")
        log(f"stress {group}: status {r.status_code}, bytes {len(r.text)}")
    stag = call("GET", "/db/STAG", timeout=60)
    (case_dir / "stages.json").write_text(stag.text, encoding="utf-8")


def run_case(mct_path: Path, tag: str):
    log(f"=== start {tag}: {mct_path.name} ===")
    t0 = time.time()
    mcb = OUT_DIR / f"{tag}.mcb"
    import_and_save(mct_path, mcb)
    log("imported in %.1fs" % (time.time() - t0))
    t0 = time.time()
    r = call("POST", "/doc/ANAL", {"Assign": {}}, timeout=3600)
    log(f"ANAL {tag}: {r.status_code} {r.text[:160]} elapsed {time.time()-t0:.1f}s")
    query_tables(tag)
    log(f"=== done {tag} ===")


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    LOG.write_text("", encoding="utf-8")
    for path in (TRIGGER, DONE):
        if path.exists():
            path.unlink()
    log("launching MIDAS")
    proc = subprocess.Popen([CVL], cwd=r"D:\软件安装\Midas Civil NX")
    time.sleep(25)
    if not wait_client():
        log("client not available; abort")
        proc.terminate()
        return
    log("client connected; running baseline S29")
    try:
        run_case(OUT_DIR / "TJB_S29.mct", "baseline_S29")
        log("baseline done; waiting for trigger")
        deadline = time.time() + 6 * 3600
        while time.time() < deadline:
            if TRIGGER.exists() and TRIGGER.stat().st_mtime >= LOG.stat().st_mtime:
                data = json.loads(TRIGGER.read_text(encoding="utf-8"))
                os.remove(TRIGGER) if False else TRIGGER.unlink()
                mct = Path(data["mct"])
                tag = data.get("tag", mct.stem)
                run_case(mct, tag)
                DONE.write_text(json.dumps({"tag": tag, "time": time.time()}), encoding="utf-8")
                log("trigger processed; waiting again")
            time.sleep(5)
    except Exception as exc:
        log(f"ERROR {type(exc).__name__}: {exc}")
    finally:
        log("driver loop finished")


if __name__ == "__main__":
    main()
