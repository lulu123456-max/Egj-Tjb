# -*- coding: utf-8 -*-
import time
import requests
import winreg

BASE = "https://moa-engineers.midasit.cn:443/civil"
KEY = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MIDAS\CVLwNX_CH\CONNECTION"), "Key")[0]
H = {"Content-Type": "application/json", "MAPI-Key": KEY}
print(time.strftime("%H:%M:%S"), "send ANAL", flush=True)
try:
    r = requests.post(BASE + "/doc/ANAL", headers=H, json={"Assign": {}}, timeout=7200)
    print(time.strftime("%H:%M:%S"), r.status_code, r.text[:200], flush=True)
except Exception as exc:
    print(time.strftime("%H:%M:%S"), "ANAL exception", type(exc).__name__, exc, flush=True)
