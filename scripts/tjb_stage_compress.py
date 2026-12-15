# -*- coding: utf-8 -*-
"""Create a 29-stage version of TJB.mct by keeping only pre-pier / on-pier / post-pier stages."""
from __future__ import annotations

import collections
import argparse
from pathlib import Path

ROOT = Path(r"C:\Users\wang\Desktop\Midas_Api")
SRC = ROOT / "models" / "tjb" / "TJB.mct"
OUT = ROOT / "runs" / "tjb_simplified" / "TJB_S29.mct"
KEEP_IDX = [1, 2, 3, 4, 5, 13, 14, 15, 24, 25, 26, 34, 35, 36, 43, 44, 45, 47, 48, 49,
            56, 57, 58, 59, 60, 65, 66, 67, 73]
KEYS = ("NAME", "AELEM", "DELEM", "ABNDR", "DBNDR", "ALOAD", "DLOAD")
TARGET = {"AELEM": "S", "DELEM": "S", "ABNDR": "B", "DBNDR": "B", "ALOAD": "L", "DLOAD": "L"}


def read_lines(path=None):
    return (path or SRC).read_bytes().decode("gbk", errors="replace").splitlines()


def parse_stages(lines):
    start = next(i for i, l in enumerate(lines) if l.startswith("*STAGE"))
    end = start + 1
    while end < len(lines) and not lines[end].startswith("*"):
        end += 1
    block = lines[start:end]
    prefix = []
    stages = []
    cur = None
    last_key = None
    for raw in block:
        s = raw.strip()
        if not stages and not (s and any(s.startswith(k + "=") for k in KEYS)):
            prefix.append(raw)
            continue
        if not s or s.startswith(";"):
            if cur is not None and last_key is not None:
                cur["actions"][last_key][-1] += " "
            continue
        found = next((k for k in KEYS if s.startswith(k + "=")), None)
        if found == "NAME":
            cur = {"name_line": raw, "actions": collections.defaultdict(list), "transitions": []}
            stages.append(cur)
            last_key = "NAME"
        elif found:
            cur["actions"][found].append(s[len(found) + 1:].strip())
            last_key = found
        elif cur is not None and last_key not in (None, "NAME"):
            cur["actions"][last_key][-1] += ", " + s
    return start, end, prefix, stages


def pairs(text, key=None):
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if key == "DBNDR":
        return [(p, "") for p in parts]
    return [(parts[i], parts[i + 1] if i + 1 < len(parts) else "") for i in range(0, len(parts) - 1, 2)]


def simulate(stages, drop=()):
    drop = set(drop)
    active = {"S": set(), "B": set(), "L": set()}
    for st in stages:
        st["active_before"] = {k: set(v) for k, v in active.items()}
        # record every state-changing action (order preserved)
        for key in KEYS[1:]:
            tgt = TARGET[key]
            for text in st["actions"].get(key, []):
                for name, val in pairs(text, key):
                    if name in drop:
                        continue
                    was = name in active[tgt]
                    if key.startswith("D"):
                        active[tgt].discard(name)
                    else:
                        active[tgt].add(name)
                    now = name in active[tgt]
                    if was != now:
                        st["transitions"].append((key, name, val, tgt, "A" if now else "D"))
        st["active"] = {k: set(v) for k, v in active.items()}


def line_for_action(key, items):
    if key == "DBNDR":
        pair_texts = [name for name, _val in items]
    else:
        pair_texts = [f"{name}, {val}" for name, val in items]
    lines = []
    current = "  " + key + "="
    for index, pair in enumerate(pair_texts):
        candidate = current + pair if index == 0 or current.rstrip().endswith("=") or current.rstrip().endswith(" ") else current + ", " + pair
        # For continuation lines the first pair goes after 8-space indent.
        if current.strip() and index > 0 and len(current) + 2 + len(pair) > 90:
            lines.append(current)
            current = "        " + pair
        else:
            if index == 0:
                current = "  " + key + "=" + pair
            elif current.endswith("=") or current.strip() == key:
                current = "        " + pair
            else:
                current = current + ", " + pair
    if current.strip():
        lines.append(current)
    return lines


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", default=str(SRC))
    parser.add_argument("--out", default=str(OUT))
    parser.add_argument("--drop-groups", nargs="*", default=[])
    args = parser.parse_args()
    lines = read_lines(Path(args.src))
    start, end, prefix, stages = parse_stages(lines)
    simulate(stages, drop=args.drop_groups)
    kept = [stages[i - 1] for i in KEEP_IDX]

    # Build a net transition for each kept stage: only groups whose active state
    # differs from the previous kept stage. Intermediate toggles are skipped.
    out_blocks = []
    prev_idx = 0
    prev_active = {"S": set(), "B": set(), "L": set()}
    for idx, st in zip(KEEP_IDX, kept):
        last_transition = {}
        for orig in stages[prev_idx:idx]:
            for key, name, val, tgt, kind in orig["transitions"]:
                last_transition[(tgt, name)] = (key, name, val, tgt, kind)
        collected = collections.defaultdict(list)
        target_active = st["active"]
        for tgt in ("S", "B", "L"):
            for name in sorted(prev_active[tgt] ^ target_active[tgt]):
                transition = last_transition.get((tgt, name))
                if transition is None:
                    raise RuntimeError(f"missing transition for {tgt}:{name} at stage {idx}")
                key, _name, val, _tgt, _kind = transition
                collected[key].append((name, val))
        prev_idx = idx
        prev_active = {k: set(v) for k, v in target_active.items()}
        out_blocks.append(st["name_line"])
        # Order actions as in original key list, grouping activations/deactivations
        for key in KEYS[1:]:
            items = collected.get(key)
            if items:
                out_blocks.extend(line_for_action(key, items))

    # Also filter the stage-color table so it matches the reduced stage list.
    kept_names = {st["name_line"].split("=", 1)[1].split(",")[0].strip() for st in kept}
    color_start = next((k for k, l in enumerate(lines) if l.startswith("*STAGE-COLOR")), None)
    color_end = None
    color_kept = []
    if color_start is not None:
        color_end = color_start + 1
        while color_end < len(lines) and not lines[color_end].startswith("*"):
            color_end += 1
        for l in lines[color_start:color_end]:
            s = l.strip()
            if not s or s.startswith(";") or s.startswith("*"):
                color_kept.append(l)
            elif s.split(",", 1)[0].strip() in kept_names:
                color_kept.append(l)
        new_lines = lines[:start] + prefix + out_blocks + lines[end:color_start] + color_kept + lines[color_end:]
    else:
        new_lines = lines[:start] + prefix + out_blocks + lines[end:]
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(("\n".join(new_lines) + "\n").encode("gbk", errors="replace"))
    print("wrote", out_path, "stages", len(kept), "lines", len(new_lines))
    print("kept names:", [st["name_line"].split("=", 1)[1].split(",")[0].strip() for st in kept])


if __name__ == "__main__":
    main()
