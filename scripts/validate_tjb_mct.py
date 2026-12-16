# -*- coding: utf-8 -*-
"""Validate node/element/group references in an MCT file."""
from __future__ import annotations

import re
import sys
from pathlib import Path


def expand(tokens):
    result = set()
    for tok in tokens.replace("\\", " ").split():
        m = re.match(r"^(\d+)to(\d+)(?:by(\d+))?$", tok)
        if m:
            result.update(range(int(m.group(1)), int(m.group(2)) + 1, int(m.group(3) or 1)))
        elif tok.isdigit():
            result.add(int(tok))
    return result


def section(lines, prefix):
    start = next(i for i, l in enumerate(lines) if l.startswith(prefix))
    end = start + 1
    while end < len(lines) and not lines[end].startswith("*"):
        end += 1
    return start + 1, end


def parse_groups(lines):
    start, end = section(lines, "*GROUP")
    blocks = []
    current = []
    for raw in lines[start:end]:
        if not current and (not raw.strip() or raw.lstrip().startswith(";")):
            continue
        current.append(raw)
        if not raw.rstrip().endswith("\\"):
            merged = "".join(x.rstrip()[:-1] if x.rstrip().endswith("\\") else x for x in current)
            parts = merged.split(",", 3)
            if len(parts) >= 3:
                blocks.append((parts[0].strip(), expand(parts[1]), expand(parts[2])))
            current = []
    return blocks


def main(path):
    lines = Path(path).read_bytes().decode("gbk", errors="replace").splitlines()
    node_ids = set()
    for raw in lines[slice(*section(lines, "*NODE"))]:
        s = raw.strip()
        if s and not s.startswith(";") and s.split(",", 1)[0].isdigit():
            node_ids.add(int(s.split(",", 1)[0]))
    elem_ids = set()
    elem_nodes = {}
    for raw in lines[slice(*section(lines, "*ELEMENT"))]:
        s = raw.strip()
        if s and not s.startswith(";"):
            f = [x.strip() for x in s.split(",")]
            if f[0].isdigit():
                eid = int(f[0])
                elem_ids.add(eid)
                elem_nodes[eid] = {int(x) for x in f[4:] if x.isdigit() and int(x) in node_ids}
    groups = parse_groups(lines)
    group_names = {g[0] for g in groups}
    missing_group_nodes = [(g[0], n) for g in groups for n in g[1] if n not in node_ids]
    missing_group_elems = [(g[0], e) for g in groups for e in g[2] if e not in elem_ids]
    missing_elem_nodes = [(e, n) for e, ns in elem_nodes.items() for n in ns if n not in node_ids]
    # constraint
    constraint_nodes = set()
    for raw in lines[slice(*section(lines, "*CONSTRAINT"))]:
        s = raw.strip()
        if s and not s.startswith(";"):
            constraint_nodes |= expand(s.split(",", 1)[0])
    # links
    missing_elastic = []
    for raw in lines[slice(*section(lines, "*ELASTICLINK"))]:
        s = raw.strip()
        if not s or s.startswith(";"):
            continue
        f = [x.strip() for x in s.split(",")]
        if len(f) >= 3 and f[1].isdigit() and f[2].isdigit():
            if int(f[1]) not in node_ids or int(f[2]) not in node_ids:
                missing_elastic.append((f[1], f[2]))
    missing_rigid = []
    for raw in lines[slice(*section(lines, "*RIGIDLINK"))]:
        s = raw.strip()
        if not s or s.startswith(";"):
            continue
        f = [x.strip() for x in s.split(",")]
        if len(f) >= 4 and f[0].isdigit():
            if int(f[0]) not in node_ids:
                missing_rigid.append(("master", f[0]))
            for n in expand(f[2]):
                if n not in node_ids:
                    missing_rigid.append((f[0], n))
    # loads
    missing_load_elems = []
    for sec in ("*BEAMLOAD", "*PRESSURE"):
        for raw in lines[slice(*section(lines, sec))]:
            s = raw.strip()
            if not s or s.startswith(";"):
                continue
            f = [x.strip() for x in s.split(",")]
            ids = expand(f[0])
            for e in ids:
                if e not in elem_ids:
                    missing_load_elems.append((sec, e))
    # boundary and load group names
    bndr = set()
    for raw in lines[slice(*section(lines, "*BNDR-GROUP"))]:
        s = raw.strip()
        if s and not s.startswith(";"):
            for tok in s.split(","):
                if tok.strip():
                    bndr.add(tok.strip())
    loadgrp = set()
    for raw in lines[slice(*section(lines, "*LOAD-GROUP"))]:
        s = raw.strip()
        if s and not s.startswith(";"):
            for tok in s.split(","):
                if tok.strip():
                    loadgrp.add(tok.strip())
    missing_stage_refs = []
    st_start, st_end = section(lines, "*STAGE")
    for raw in lines[st_start:st_end]:
        s = raw.strip()
        if not s or s.startswith(";") or not s.strip() or s.startswith("*"):
            continue
        for key, targets in (("AELEM", group_names), ("DELEM", group_names),
                             ("ABNDR", bndr), ("DBNDR", bndr),
                             ("ALOAD", loadgrp), ("DLOAD", loadgrp)):
            if s.startswith(key + "="):
                text = s[len(key) + 1:]
                parts = [p.strip() for p in text.split(",") if p.strip()]
                if key == "DBNDR":
                    names = parts
                else:
                    names = parts[0::2]
                for name in names:
                    if name not in targets:
                        missing_stage_refs.append((key, name))
    print("nodes", len(node_ids), "elements", len(elem_ids), "groups", len(group_names))
    for label, items in [("group_nodes", missing_group_nodes), ("group_elems", missing_group_elems),
                         ("elem_nodes", missing_elem_nodes), ("elastic", missing_elastic),
                         ("rigid", missing_rigid), ("load_elems", missing_load_elems),
                         ("stage_refs", missing_stage_refs)]:
        print(label, len(items), items[:5])


if __name__ == "__main__":
    main(sys.argv[1])
