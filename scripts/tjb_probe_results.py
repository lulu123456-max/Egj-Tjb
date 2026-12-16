# -*- coding: utf-8 -*-
import json, subprocess, time, requests, winreg, sys
CVL = r"D:\软件安装\Midas Civil NX\CVLw.exe"
MODEL = r"C:\Users\wang\Desktop\Midas_Api\models\tjb\TJB.mcb"
BASE = "https://moa-engineers.midasit.cn:443/civil"
KEY = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MIDAS\CVLwNX_CH\CONNECTION"), "Key")[0]
H = {"Content-Type": "application/json", "MAPI-Key": KEY}


def post(path, body=None, timeout=60):
    return requests.post(BASE + path, headers=H, json=body or {}, timeout=timeout)


def get(path):
    return requests.get(BASE + path, headers=H, timeout=60)


proc = subprocess.Popen([CVL], cwd=r"D:\软件安装\Midas Civil NX")
time.sleep(25)
try:
    print("new", post("/doc/new").status_code, flush=True)
    t0 = time.time()
    r = post("/doc/open", {"Argument": MODEL}, timeout=120)
    print("open", r.status_code, round(time.time() - t0, 2), r.text[:100], flush=True)
    stag = get("/db/STAG").json()
    stages = list((stag.get("STAG") or {}).keys())
    print("STAG count", len(stages), "sample", json.dumps(stag, ensure_ascii=False)[:400], flush=True)

    t0 = time.time()
    r = post("/doc/ANAL", {"Assign": {}}, timeout=3600)
    print("ANAL", r.status_code, "elapsed", round(time.time() - t0, 2), r.text[:200], flush=True)

    # Table query variants for construction-stage displacements
    variants = [
        {"label": "no-stage-filter", "arg": {"TABLE_NAME": "Displacements", "TABLE_TYPE": "DISPLACEMENTG",
                                             "NODE_ELEMS": {"KEYS": [1, 5246]}, "OPT_CS": True,
                                             "DISP_OPT": "Accumulative"}},
        {"label": "stage-step-list", "arg": {"TABLE_NAME": "Displacements", "TABLE_TYPE": "DISPLACEMENTG",
                                             "NODE_ELEMS": {"KEYS": [1, 5246]}, "OPT_CS": True,
                                             "STAGE_STEP": ["顶推2.7:001(last)"],
                                             "DISP_OPT": "Accumulative"}},
        {"label": "stage-step-dict", "arg": {"TABLE_NAME": "Displacements", "TABLE_TYPE": "DISPLACEMENTG",
                                             "NODE_ELEMS": {"KEYS": [1, 5246]}, "OPT_CS": True,
                                             "STAGE_STEP": stag,
                                             "DISP_OPT": "Accumulative"}},
        {"label": "stress-all", "arg": {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
                                        "NODE_ELEMS": {"KEYS": [864]}, "OPT_CS": True}},
    ]
    for v in variants:
        try:
            r = post("/POST/TABLE", {"Argument": v["arg"]}, timeout=120)
            print("TABLE", v["label"], r.status_code, r.text[:800], flush=True)
        except Exception as e:
            print("TABLE ERR", v["label"], type(e).__name__, e, flush=True)
except Exception as e:
    print("ERR", type(e).__name__, e, flush=True)
finally:
    proc.terminate()
