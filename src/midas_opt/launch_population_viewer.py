# -*- coding: utf-8 -*-
"""Build a one-page viewer for an initial population of launch cases."""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from ._runtime import runtime_paths
from .exchange import ParsedRequest
from .launch_geometry import ModelLaunchProfile, SupportYResolver
from .launch_stage_plan import plan_launch_stages
from .launch_stage_viewer import build_viewer_payload, render_viewer_html
from .mct_doc import MctDocument


TEMPLATE_NAME = "launch_population_viewer.html"


def build_population_viewer_payload(
    model: MctDocument,
    request: ParsedRequest,
    *,
    model_name: str,
    source_name: str,
    profile: ModelLaunchProfile | None = None,
    support_y_resolver: SupportYResolver | None = None,
) -> dict[str, Any]:
    """Plan every case in a request and preserve per-case validity."""
    profile = profile or ModelLaunchProfile()
    cases: list[dict[str, Any]] = []
    valid_count = 0
    invalid_count = 0

    for number, case in enumerate(request.cases, start=1):
        entry: dict[str, Any] = {
            "number": number,
            "case_id": case.case_id,
            "generation": case.generation,
            "individual_id": case.individual_id,
            "pier_count": len(case.piers),
            "valid": False,
            "error_code": None,
            "error_message": None,
            "events": None,
            "stages": None,
            "push_distance": None,
            "support_count": None,
            "viewer_b64": None,
        }
        try:
            plan = plan_launch_stages(
                model,
                case.piers,
                profile,
                request.launch_direction,
                support_y_resolver=support_y_resolver,
            )
            payload = build_viewer_payload(
                plan,
                case_id=case.case_id,
                model_name=model_name,
                launch_direction=request.launch_direction,
                task_id=request.task_id,
                project_id=request.project_id,
                source="request",
            )
            viewer_html = render_viewer_html(payload)
            entry.update({
                "valid": True,
                "events": plan.event_count,
                "stages": len(plan.stages),
                "push_distance": plan.launch_end,
                "support_count": len(plan.supports),
                "viewer_b64": base64.b64encode(
                    viewer_html.encode("utf-8")
                ).decode("ascii"),
            })
            valid_count += 1
        except Exception as exc:  # one bad individual must not stop the batch
            entry.update({
                "error_code": getattr(exc, "code", None) or type(exc).__name__,
                "error_message": str(exc),
            })
            invalid_count += 1
        cases.append(entry)

    return {
        "meta": {
            "task_id": request.task_id,
            "project_id": request.project_id,
            "midas_model_version": request.midas_model_version,
            "model_name": model_name,
            "source_name": source_name,
            "launch_direction": [
                float(request.launch_direction[0]),
                float(request.launch_direction[1]),
            ],
            "total": len(request.cases),
            "valid": valid_count,
            "invalid": invalid_count,
        },
        "cases": cases,
    }


def render_population_viewer_html(payload: dict[str, Any]) -> str:
    """Render the offline, single-page population viewer."""
    template = runtime_paths.resource_path(
        "src", "midas_opt", TEMPLATE_NAME).read_text(encoding="utf-8")
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return template.replace("__POPULATION_VIEWER_DATA__", data)
