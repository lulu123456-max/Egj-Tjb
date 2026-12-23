#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 M2 顶推阶段规划的本地 HTML 看板。

默认使用简化模型和一组演示支墩；也可以用 --request 读取 B 的
AnalysisRequest，并通过 --case-id 选择其中一个方案。

用法:
    python scripts/show_m2_viewer.py
    python scripts/show_m2_viewer.py --request runs/exchange/AnalysisRequest_xxx.json --case-id G0012_I003
    python scripts/show_m2_viewer.py --model models/tjb_simplify/TJB_S35_beams.mct --no-open
"""
from __future__ import annotations

import argparse
import re
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.exchange import ExchangeError, parse_analysis_request  # noqa: E402
from src.midas_opt.launch_geometry import LaunchModelError, ModelLaunchProfile  # noqa: E402
from src.midas_opt.launch_stage_plan import plan_launch_stages  # noqa: E402
from src.midas_opt.launch_stage_viewer import (  # noqa: E402
    build_viewer_payload,
    render_viewer_html,
)
from src.midas_opt.mct_doc import MctDocument  # noqa: E402


DEFAULT_MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


def demo_piers() -> tuple[Pier, ...]:
    """演示布局：首组原始 x=20，末组原始 x=350。"""
    piers: list[Pier] = []
    for x in (20, 60, 100, 140, 190, 250, 300, 350):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    for x in (200, 240):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    return tuple(piers)


def _parse_direction(text: str) -> tuple[float, float]:
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if len(parts) != 2:
        raise ValueError("launch-direction 需要写成 x,y，例如 -1,0")
    return float(parts[0]), float(parts[1])


def _safe_filename(text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_.-]+", "_", text).strip("._")
    return cleaned or "case"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=str(DEFAULT_MODEL),
                        help="MCT 模板路径（默认使用简化模型）")
    parser.add_argument("--profile", default=None, help="可选的 launch_profile.json")
    parser.add_argument("--request", default=None,
                        help="B 的 AnalysisRequest JSON；不传则使用演示布局")
    parser.add_argument("--case-id", default=None,
                        help="多 case 时选择某个 case；不传取第一个")
    parser.add_argument("--launch-direction", default=None,
                        help="没有 --request 时使用的顶推方向 x,y；默认 1,0（B 约定）")
    parser.add_argument("--output", default=None,
                        help="HTML 输出路径；默认写到 runs/m2_viewer/")
    parser.add_argument("--no-open", action="store_true", help="只生成，不打开浏览器")
    args = parser.parse_args()

    try:
        model_path = Path(args.model)
        if not model_path.is_file():
            raise FileNotFoundError(f"找不到模型文件：{model_path}")
        model = MctDocument.read(model_path)
        profile = ModelLaunchProfile.load(model_path, args.profile)

        task_id = project_id = None
        source = "demo"
        case_id = "DEMO"
        launch_direction: tuple[float, float] = (1.0, 0.0)
        piers = demo_piers()

        if args.request:
            request = parse_analysis_request(Path(args.request))
            cases = list(request.cases)
            if args.case_id:
                selected = next((item for item in cases if item.case_id == args.case_id), None)
                if selected is None:
                    available = ", ".join(item.case_id for item in cases)
                    raise ValueError(
                        f"请求中没有 case_id={args.case_id!r}；可选：{available}"
                    )
            else:
                selected = cases[0]
            piers = selected.piers
            case_id = selected.case_id
            task_id = request.task_id
            project_id = request.project_id
            launch_direction = (float(request.launch_direction[0]),
                                float(request.launch_direction[1]))
            source = "request"
        elif args.launch_direction:
            launch_direction = _parse_direction(args.launch_direction)

        plan = plan_launch_stages(model, piers, profile, launch_direction)
        payload = build_viewer_payload(
            plan,
            case_id=case_id,
            model_name=model_path.name,
            launch_direction=launch_direction,
            task_id=task_id,
            project_id=project_id,
            source=source,
        )
        html = render_viewer_html(payload)

        output = Path(args.output) if args.output else (
            ROOT / "runs" / "m2_viewer" / f"{_safe_filename(case_id)}.html"
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(html, encoding="utf-8")

        print(f"case: {case_id} ({source})")
        print(f"model: {model_path}")
        print(f"support groups: {len(plan.station_groups)}  "
              f"bridge tail: {plan.bridge.tail:.3f} m")
        print(f"bridge head L: {plan.bridge.head:.3f} m  "
              f"last support x: {max(s.x_b for s in plan.supports):.3f} m")
        print(f"push distance D: {plan.launch_end:.3f} m  "
              f"events: {plan.event_count}  stages: {len(plan.stages)}")
        print(f"viewer: {output}")

        if not args.no_open:
            webbrowser.open(output.resolve().as_uri())
        return 0
    except (LaunchModelError, ExchangeError, FileNotFoundError, ValueError) as exc:
        code = getattr(exc, "code", "")
        prefix = f"[{code}] " if code else ""
        print(f"{prefix}{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
