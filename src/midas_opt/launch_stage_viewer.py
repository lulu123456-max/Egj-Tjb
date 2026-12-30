# -*- coding: utf-8 -*-
"""Build the local HTML viewer for the M2 stage plan."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ._runtime import runtime_paths
from .launch_stage_plan import FIXED_DOF, SLIDING_DOF, LaunchPlanningResult


TEMPLATE_NAME = "launch_stage_viewer.html"


def support_id(index: int) -> str:
    return f"P{index + 1:02d}"


def build_viewer_payload(result: LaunchPlanningResult, *,
                         case_id: str,
                         model_name: str,
                         launch_direction: tuple[float, float],
                         task_id: str | None = None,
                         project_id: str | None = None,
                         source: str = "demo") -> dict[str, Any]:
    """Turn an M2 result into the plain-data contract used by the browser UI."""
    first_group = result.station_groups[0]
    last_group = result.station_groups[-1]
    last_normalized = max(support.x_b for support in result.supports)

    events_by_support: dict[int, dict[str, Any]] = {}
    events: list[dict[str, Any]] = []
    for group_index, group in enumerate(result.events):
        item = {
            "group_index": group_index,
            "distance": group.distance,
            "kind": group.kind,
            "support_indices": [event.support_index for event in group.events],
            "support_ids": [support_id(event.support_index) for event in group.events],
            "items": [
                {
                    "support_index": event.support_index,
                    "support_id": support_id(event.support_index),
                    "kind": event.kind,
                }
                for event in group.events
            ],
        }
        events.append(item)
        for event in group.events:
            events_by_support[event.support_index] = {
                "group_index": group_index,
                "distance": event.distance,
                "kind": event.kind,
            }

    supports: list[dict[str, Any]] = []
    for support in result.supports:
        supports.append({
            "id": support_id(support.index),
            "index": support.index,
            "raw_x": support.x_b + result.station_shift,
            "raw_y": support.y_b,
            "x": support.x_b,
            "y": support.y_b,
            "guide_t": support.guide_t,
            "tie_t": support.tie_t,
            "d_on": support.d_on,
            "d_off": support.d_off,
            "initially_active": support.initially_active,
            "event": events_by_support.get(support.index),
        })

    stages: list[dict[str, Any]] = []
    for stage in result.stages:
        stages.append({
            "index": stage.index,
            "name": stage.name,
            "kind": stage.kind,
            "d": stage.d,
            "active_supports": list(stage.active_supports),
            "active_support_ids": [support_id(i) for i in stage.active_supports],
            "fixed_support": stage.fixed_support,
            "fixed_support_id": (
                support_id(stage.fixed_support)
                if stage.fixed_support is not None else None
            ),
            "event_group_index": stage.event_group_index,
        })

    return {
        "meta": {
            "case_id": case_id,
            "task_id": task_id,
            "project_id": project_id,
            "model_name": model_name,
            "launch_direction": [float(launch_direction[0]), float(launch_direction[1])],
            "model_stage_count": result.model_stage_count,
            "source": source,
            "head_source": result.bridge.head_source,
        },
        "bridge": {
            "tail": result.bridge.tail,
            "head": result.bridge.head,
            "guide_front": result.bridge.guide_front,
        },
        "support_system": {
            "rear": result.support_rear,
            "front": result.support_front,
        },
        "y_mapping": {
            "guide": sorted(
                {support.guide_t for support in result.supports
                 if support.guide_t is not None}
            ),
            "tie": sorted(
                {support.tie_t for support in result.supports
                 if support.tie_t is not None}
            ),
        },
        "normalization": {
            "station_shift": result.station_shift,
            "group_count": len(result.station_groups),
            "first_group_raw_min": first_group.raw_min,
            "first_group_raw_max": first_group.raw_max,
            "first_group_normalized_min": first_group.normalized_min,
            "last_group_raw_min": last_group.raw_min,
            "last_group_raw_max": last_group.raw_max,
            "last_group_normalized_max": last_group.normalized_max,
            "normalized_last_support_x": last_normalized,
        },
        "summary": {
            "support_count": len(result.supports),
            "event_count": result.event_count,
            "stage_count": len(result.stages),
            "launch_end": result.launch_end,
            "fixed_dof": FIXED_DOF,
            "sliding_dof": SLIDING_DOF,
        },
        "supports": supports,
        "events": events,
        "stages": stages,
    }


def render_viewer_html(payload: dict[str, Any]) -> str:
    """Render the self-contained offline HTML page."""
    template = runtime_paths.resource_path(
        "src", "midas_opt", TEMPLATE_NAME).read_text(encoding="utf-8")
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    return template.replace("__M2_VIEWER_DATA__", data)
