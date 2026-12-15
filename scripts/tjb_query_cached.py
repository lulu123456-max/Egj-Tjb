# -*- coding: utf-8 -*-
"""Open the already-analysed TJB model and probe construction-stage result queries."""
import json, subprocess, time, requests, winreg
CVL = r"D:\软件安装\Midas Civil NX\CVLw.exe"
MODEL = r"C:\Users\wang\Desktop\Midas_Api\models\tjb\TJB.mcb"
BASE = "https://moa-engineers.midasit.cn:443/civil"
KEY = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MIDAS\CVLwNX_CH\CONNECTION"), "Key")[0]
H = {"Content-Type": "application/json", "MAPI-Key": KEY}

def req(method, path, body=None, timeout=120):
    return requests.request(method, BASE + path, headers=H, json=body, timeout=timeout)

proc = subprocess.Popen([CVL], cwd=r"D:\软件安装\Midas Civil NX")
time.sleep(25)
try:
    print("new", req("POST", "/doc/new").status_code, flush=True)
    t0 = time.time()
    print("open", req("POST", "/doc/open", {"Argument": MODEL}, timeout=120).status_code,
          round(time.time() - t0, 1), flush=True)
    stag = req("GET", "/db/STAG").json()
    print("STAG", len(stag.get("STAG", {})), flush=True)
    # list a few stage records and keys
    for k in list((stag.get("STAG") or {}).keys())[:3]:
        print("stage sample", k, json.dumps(stag["STAG"][k], ensure_ascii=False)[:200], flush=True)

    def table(label, arg):
        r = req("POST", "/POST/TABLE", {"Argument": arg}, timeout=120)
        print("TABLE", label, r.status_code, len(r.text), r.text[:400], flush=True)
        return r

    base_disp = {"TABLE_TYPE": "DISPLACEMENTG", "NODE_ELEMS": {"KEYS": [1, 5246]},
                 "OPT_CS": True, "DISP_OPT": "Accumulative"}
    table("disp_all", {"TABLE_NAME": "Displacements", **base_disp})
    table("disp_steplist", {"TABLE_NAME": "Displacements", **base_disp,
                            "STAGE_STEP": ["顶推2.7:001(last)"]})
    table("disp_stage_dict", {"TABLE_NAME": "Displacements", **base_disp,
                              "STAGE_STEP": stag})
    table("stress_all", {"TABLE_NAME": "BeamStress", "TABLE_TYPE": "BEAMSTRESS",
                         "NODE_ELEMS": {"KEYS": [864]}, "OPT_CS": True})
except Exception as e:
    print("ERR", type(e).__name__, e, flush=True)
finally:
    proc.terminate()
