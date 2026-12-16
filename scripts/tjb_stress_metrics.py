# -*- coding: utf-8 -*-
"""Compute per-stage max |combined stress| and max |shear| for the three main groups."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(r"C:\Users\wang\Desktop\Midas_Api")
GROUPS = ("主拱", "系梁", "导梁")


def as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def main():
    tag = sys.argv[1]
    case = ROOT / "runs" / "tjb_simplified" / tag
    stages = json.loads((case / "stages.json").read_text(encoding="utf-8"))
    stage_items = sorted((stages.get("STAG") or {}).values(), key=lambda x: x.get("NO", 0))
    stage_names = [s["NAME"] for s in stage_items]
    result = {"stages": stage_names, "groups": {}}
    for group in GROUPS:
        table = json.loads((case / f"stress_{group}.json").read_text(encoding="utf-8")).get("BeamStress")
        if not table:
            raise RuntimeError(f"no table for {group}")
        head = table["HEAD"]
        idx = {name: head.index(name) for name in head}
        per_stage = {}
        for row in table["DATA"]:
            stage = row[idx["Stage"]]
            if stage not in stage_names:
                continue
            vals = {
                "combined": max(abs(as_float(row[idx[k]])) for k in ("Cb1(-y+z)", "Cb2(+y+z)", "Cb3(+y-z)", "Cb4(-y-z)")),
                "shear": max(abs(as_float(row[idx[k]])) for k in ("Shear-y", "Shear-z")),
            }
            for kind, value in vals.items():
                current = per_stage.get(stage, {}).get(kind)
                if current is None or value > current[0]:
                    per_stage.setdefault(stage, {})[kind] = (
                        value, row[idx["Elem"]], row[idx["Step"]], row[idx["Part"]])
        result["groups"][group] = {
            name: {
                "combined": per_stage[name]["combined"][0],
                "combined_elem": per_stage[name]["combined"][1],
                "combined_step": per_stage[name]["combined"][2],
                "combined_part": per_stage[name]["combined"][3],
                "shear": per_stage[name]["shear"][0],
                "shear_elem": per_stage[name]["shear"][1],
                "shear_step": per_stage[name]["shear"][2],
                "shear_part": per_stage[name]["shear"][3],
            }
            for name in stage_names
        }
    out = case / "metrics.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", out)
    for group in GROUPS:
        vals = result["groups"][group]
        print(group, "combined max", max(v["combined"] for v in vals.values()),
              "shear max", max(v["shear"] for v in vals.values()))


if __name__ == "__main__":
    main()
