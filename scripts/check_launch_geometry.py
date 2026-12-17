#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M1 自检：MCT 读取、支承梁识别和支墩落点校验。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.launch_geometry import (  # noqa: E402
    LaunchModelError,
    ModelLaunchProfile,
    build_support_index,
    launch_frame,
    locate_supports,
)
from src.midas_opt.mct_doc import MctDocument  # noqa: E402


MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


def main() -> int:
    model = MctDocument.read(MODEL)
    assert len(model.nodes) == 2969
    assert len(model.elements) == 3029
    assert len(model.stages) == 35
    assert all(element.is_beam for element in model.elements.values())
    for name in ("主拱", "系梁", "导梁"):
        assert name in model.groups and model.groups[name].elems
    print(f"model: nodes={len(model.nodes)} elements={len(model.elements)} "
          f"stages={len(model.stages)} groups={len(model.groups)}")

    profile = ModelLaunchProfile()
    frame = launch_frame(model, profile, (-1.0, 0.0))
    support_index = build_support_index(model, profile, frame)
    assert len(support_index.lines["tie"]) == 2
    assert len(support_index.lines["guide"]) == 2
    assert abs(frame.origin[0] - 156.85) < 1e-6
    assert abs(frame.origin[1] - 15.8) < 1e-6

    piers = []
    for x in (20, 60, 100, 140, 190, 250, 300, 350):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    for x in (200, 240):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    supports = locate_supports(piers, model, profile, frame, support_index)
    assert len(supports) == 20
    assert supports[0].kind == "tie"
    assert supports[-1].kind == "tie"
    assert abs(supports[-1].guide_t - 14.764) < 1e-6
    assert abs(supports[-1].tie_t - 15.8) < 1e-6
    try:
        locate_supports((Pier(x=20.0, y=0.0),), model, profile, frame, support_index)
    except LaunchModelError as exc:
        assert exc.code == "INVALID_COORDINATE"
    else:
        raise AssertionError("不在支承线上的支墩应被拒绝")
    print(f"frame origin={frame.origin} tie_lines={len(support_index.lines['tie'])} "
          f"guide_lines={len(support_index.lines['guide'])} supports={len(supports)}")
    print("M1 self-check OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
