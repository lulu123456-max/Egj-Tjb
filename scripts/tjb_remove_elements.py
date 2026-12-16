# -*- coding: utf-8 -*-
"""Remove four secondary deck groups from TJB.mct (73-stage intermediate output).

Removes elements/nodes/groups and load lines belonging to:
  悬挑桥面板, 中间桥面板, 标准悬挑, 标准横梁
Also drops elastic/rigid links that reference removed nodes.
"""
from __future__ import annotations

import re
import argparse
from pathlib import Path

ROOT = Path(r"C:\Users\wang\Desktop\Midas_Api")
SRC = ROOT / "models" / "tjb" / "TJB.mct"
OUT = ROOT / "runs" / "tjb_simplified" / "TJB_red73.mct"
DROP_GROUPS = {"悬挑桥面板", "中间桥面板", "标准悬挑", "标准横梁"}


def expand(tokens: str) -> set[int]:
    result = set()
    for tok in tokens.replace("\\", " ").split():
        m = re.match(r"^(\d+)to(\d+)(?:by(\d+))?$", tok)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            step = int(m.group(3) or 1)
            result.update(range(a, b + 1, step))
        elif tok.isdigit():
            result.add(int(tok))
    return result


def section_bounds(lines, prefix):
    start = next(i for i, l in enumerate(lines) if l.startswith(prefix))
    end = start + 1
    while end < len(lines) and not lines[end].startswith("*"):
        end += 1
    return start, end


def parse_groups(lines):
    start, end = section_bounds(lines, "*GROUP")
    blocks = []
    current = []
    for idx in range(start + 1, end):
        raw = lines[idx]
        s = raw.rstrip()
        if not current:
            if not s.strip() or s.lstrip().startswith(";"):
                continue
        current.append(raw)
        if not s.endswith("\\"):
            merged = "".join(x.rstrip()[:-1] if x.rstrip().endswith("\\") else x for x in current)
            parts = merged.split(",", 3)
            if len(parts) >= 3:
                name = parts[0].strip()
                nodes = expand(parts[1])
                elems = expand(parts[2])
                blocks.append({"name": name, "nodes": nodes, "elems": elems, "lines": current})
            current = []
    return start, end, blocks


def main():
    global DROP_GROUPS, SRC, OUT
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", default=str(SRC))
    parser.add_argument("--out", default=str(OUT))
    parser.add_argument("--drop-groups", nargs="+", required=True)
    args = parser.parse_args()
    SRC = Path(args.src)
    OUT = Path(args.out)
    DROP_GROUPS = set(args.drop_groups)
    lines = SRC.read_bytes().decode("gbk", errors="replace").splitlines()
    gstart, gend, groups = parse_groups(lines)
    cand_elems = set()
    retained_group_nodes = set()
    for g in groups:
        if g["name"] in DROP_GROUPS:
            cand_elems |= g["elems"]
        else:
            retained_group_nodes |= g["nodes"]

    # element section: map id -> node ids (all numeric fields after section field)
    estart, eend = section_bounds(lines, "*ELEMENT")
    retained_elem_nodes = set()
    for raw in lines[estart + 1:eend]:
        s = raw.strip()
        if not s or s.startswith(";") or s.startswith("*"):
            continue
        fields = [f.strip() for f in s.split(",")]
        if len(fields) < 5 or not fields[0].isdigit():
            continue
        eid = int(fields[0])
        if eid in cand_elems:
            continue
        for f in fields[4:]:
            if f.isdigit() and int(f) > 0:
                retained_elem_nodes.add(int(f))

    # constraint nodes
    cstart, cend = section_bounds(lines, "*CONSTRAINT")
    constraint_nodes = set()
    for raw in lines[cstart + 1:cend]:
        s = raw.strip()
        if not s or s.startswith(";"):
            continue
        field = s.split(",", 1)[0]
        for tok in field.split():
            m = re.match(r"^(\d+)to(\d+)$", tok)
            if m:
                constraint_nodes.update(range(int(m.group(1)), int(m.group(2)) + 1))
            elif tok.isdigit():
                constraint_nodes.add(int(tok))

    keep_nodes = retained_elem_nodes | constraint_nodes | retained_group_nodes
    print(f"candidate elements={len(cand_elems)} retained elements={len(retained_elem_nodes)}")
    print(f"keep nodes={len(keep_nodes)} (elem {len(retained_elem_nodes)}, constraints {len(constraint_nodes)})")

    out = []
    i = 0
    n = len(lines)
    section = None
    while i < n:
        raw = lines[i]
        s = raw.strip()
        if raw.startswith("*"):
            section = raw.split()[0]
            out.append(raw)
            i += 1
            continue
        if section == "*GROUP":
            # handled by block scan below; skip this code path
            pass
        if section == "*NODE":
            if s and not s.startswith(";"):
                first = s.split(",", 1)[0].strip()
                if first.isdigit() and int(first) not in keep_nodes:
                    i += 1
                    continue
            out.append(raw)
            i += 1
            continue
        if section == "*ELEMENT":
            if s and not s.startswith(";"):
                first = s.split(",", 1)[0].strip()
                if first.isdigit() and int(first) in cand_elems:
                    i += 1
                    continue
            out.append(raw)
            i += 1
            continue
        if section in ("*BEAMLOAD", "*PRESSURE"):
            if s and not s.startswith(";"):
                parts = raw.split(",", 1)
                tokens = parts[0].split()
                ids = set()
                ok = True
                for tok in tokens:
                    if re.match(r"^\d+to\d+(?:by\d+)?$", tok) or tok.isdigit():
                        ids |= expand(tok)
                    else:
                        ok = False
                        break
                if ok and ids & cand_elems:
                    remaining = ids - cand_elems
                    if not remaining:
                        i += 1
                        continue
                    raw = " ".join(str(x) for x in sorted(remaining)) + ("," + parts[1] if len(parts) > 1 else "")
            out.append(raw)
            i += 1
            continue
        if section == "*ELASTICLINK":
            if s and not s.startswith(";"):
                fields = [f.strip() for f in s.split(",")]
                if len(fields) >= 3 and fields[1].isdigit() and fields[2].isdigit():
                    if int(fields[1]) not in keep_nodes or int(fields[2]) not in keep_nodes:
                        i += 1
                        continue
            out.append(raw)
            i += 1
            continue
        if section == "*RIGIDLINK":
            if s and not s.startswith(";"):
                fields = [f.strip() for f in s.split(",")]
                if len(fields) >= 4 and fields[0].isdigit():
                    if int(fields[0]) not in keep_nodes:
                        i += 1
                        continue
                    slave_ids = []
                    for tok in fields[2].split():
                        if re.match(r"^\d+to\d+(?:by\d+)?$", tok) or tok.isdigit():
                            slave_ids.extend(sorted(expand(tok)))
                        else:
                            slave_ids.append(tok)
                    kept_slaves = [t for t in slave_ids if not str(t).isdigit() or int(t) in keep_nodes]
                    if not kept_slaves:
                        i += 1
                        continue
                    fields[2] = " ".join(str(t) for t in kept_slaves)
                    raw = ", ".join(fields)
            out.append(raw)
            i += 1
            continue
        out.append(raw)
        i += 1

    # Remove dropped group blocks from the output's GROUP section while preserving comments.
    gstart2, gend2 = section_bounds(out, "*GROUP")
    filtered = out[:gstart2 + 1]
    idx = gstart2 + 1
    while idx < gend2:
        raw = out[idx]
        if not raw.strip() or raw.lstrip().startswith(";"):
            filtered.append(raw)
            idx += 1
            continue
        block = []
        while idx < gend2:
            block.append(out[idx])
            if not out[idx].rstrip().endswith("\\"):
                idx += 1
                break
            idx += 1
        merged = "".join(x.rstrip()[:-1] if x.rstrip().endswith("\\") else x for x in block)
        name = merged.split(",", 1)[0].strip()
        if name not in DROP_GROUPS:
            filtered.extend(block)
    filtered.extend(out[gend2:])
    out = filtered

    # Remove tapered-section groups that would be left with no valid elements.
    ts_start, ts_end = section_bounds(out, "*TS-GROUP")
    ts_out = out[:ts_start + 1]
    idx = ts_start + 1
    while idx < ts_end:
        raw = out[idx]
        if not raw.strip() or raw.lstrip().startswith(";"):
            ts_out.append(raw)
            idx += 1
            continue
        block = []
        while idx < ts_end:
            block.append(out[idx])
            if not out[idx].rstrip().endswith("\\"):
                idx += 1
                break
            idx += 1
        merged = "".join(x.rstrip()[:-1] if x.rstrip().endswith("\\") else x for x in block)
        fields = [x.strip() for x in merged.split(",")]
        elems = expand(fields[1]) if len(fields) > 1 else set()
        if elems - cand_elems:
            ts_out.extend(block)
    ts_out.extend(out[ts_end:])
    out = ts_out
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(("\n".join(out) + "\n").encode("gbk", errors="replace"))
    print("wrote", OUT, "lines", len(out))


if __name__ == "__main__":
    main()
