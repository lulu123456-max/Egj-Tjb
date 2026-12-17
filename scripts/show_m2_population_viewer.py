#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成一个可切换全部初始种群方案的 M2 看板。

用法:
    python scripts/show_m2_population_viewer.py --request GA_InitialPopulation(3).json
    python scripts/show_m2_population_viewer.py --request <request.json> --no-open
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

from src.midas_opt.exchange import ExchangeError, parse_analysis_request  # noqa: E402
from src.midas_opt.launch_geometry import LaunchModelError, ModelLaunchProfile  # noqa: E402
from src.midas_opt.launch_population_viewer import (  # noqa: E402
    build_population_viewer_payload,
    render_population_viewer_html,
)
from src.midas_opt.mct_doc import MctDocument  # noqa: E402


DEFAULT_MODEL = ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mct"


def _safe_filename(text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_.-]+", "_", text).strip("._")
    return cleaned or "population"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=str(DEFAULT_MODEL),
                        help="MCT 模板路径（默认使用简化模型）")
    parser.add_argument("--profile", default=None, help="可选的 launch_profile.json")
    parser.add_argument("--request", required=True,
                        help="B 的 AnalysisRequest JSON（支持多 case 初始种群）")
    parser.add_argument("--output", default=None, help="HTML 输出路径")
    parser.add_argument("--no-open", action="store_true", help="只生成，不打开浏览器")
    args = parser.parse_args()

    try:
        model_path = Path(args.model)
        request_path = Path(args.request)
        if not model_path.is_file():
            raise FileNotFoundError(f"找不到模型文件：{model_path}")
        if not request_path.is_file():
            raise FileNotFoundError(f"找不到请求文件：{request_path}")

        model = MctDocument.read(model_path)
        profile = ModelLaunchProfile.load(model_path, args.profile)
        request = parse_analysis_request(request_path)

        payload = build_population_viewer_payload(
            model,
            request,
            profile=profile,
            model_name=model_path.name,
            source_name=request_path.name,
        )
        html = render_population_viewer_html(payload)

        output = Path(args.output) if args.output else (
            ROOT / "runs" / "m2_viewer" /
            f"{_safe_filename(request_path.stem)}_population.html"
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(html, encoding="utf-8")

        meta = payload["meta"]
        print(f"request: {request_path}")
        print(f"model: {model_path}")
        print(f"cases: {meta['total']}  valid: {meta['valid']}  invalid: {meta['invalid']}")
        invalid = [item for item in payload["cases"] if not item["valid"]]
        for item in invalid:
            print(f"  invalid #{item['number']} {item['case_id']}: "
                  f"{item['error_code']} {item['error_message']}")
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
