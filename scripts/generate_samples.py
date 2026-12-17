# -*- coding: utf-8 -*-
"""生成合作开发版 JSON 占位样例。"""

import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.optimization.exchange_bridge import (  # noqa: E402
    SCHEMA_VERSION,
    build_analysis_case,
    build_analysis_request,
    now_iso,
)
from src.CoordinateGeneration.optimization.config import default_fitness_config  # noqa: E402


EXAMPLES_DIR = os.path.join(BASE_DIR, "examples")


def _metric(value, stage, section):
    return {
        "value": value,
        "critical_stage": stage,
        "critical_section": section,
    }


def _build_sample_response(request):
    first_case = request["cases"][0]
    return {
        "schema_version": SCHEMA_VERSION,
        "message_type": "AnalysisResponse",
        "task_id": request["task_id"],
        "project_id": request["project_id"],
        "sender": "A",
        "receiver": "B",
        "created_at": now_iso(),
        "status": "completed",
        "units": {
            "stress": "MPa",
        },
        "error": None,
        "results": [
            {
                "case_id": first_case["case_id"],
                "status": "success",
                "mechanics": {
                    "guide_beam": {
                        "combined_stress_max_abs_mpa": _metric(
                            154.32, 18, "GB-S07"),
                        "shear_stress_max_abs_mpa": _metric(
                            46.78, 20, "GB-S09"),
                    },
                    "main_girder": {
                        "main_arch": {
                            "combined_stress_max_abs_mpa": _metric(
                                132.45, 22, "MA-S12"),
                            "shear_stress_max_abs_mpa": _metric(
                                38.10, 17, "MA-S09"),
                        },
                        "tie_beam": {
                            "combined_stress_max_abs_mpa": _metric(
                                141.23, 21, "TB-S10"),
                            "shear_stress_max_abs_mpa": _metric(
                                29.87, 19, "TB-S06"),
                        },
                    },
                },
                "analysis_info": {
                    "stage_count": 36,
                    "model_rebuild_success": True,
                    "solver": "MIDAS/Civil",
                    "runtime_seconds": 326.5,
                },
                "error": None,
            }
        ],
        "failed_case_ids": [],
    }


def _write_json(filename, data):
    os.makedirs(EXAMPLES_DIR, exist_ok=True)
    path = os.path.join(EXAMPLES_DIR, filename)
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
    return path


def main():
    # 样例采用“X 等间距点 × Y 两个值”组合：X 取 125.36/165.36（等间距 40m），
    # Y 取 18.50/28.50，笛卡尔积共 4 个墩。
    piers = [
        {"pier_id": "P01", "x": 125.36, "y": 18.50,
         "grid_row": 36, "grid_col": 12},
        {"pier_id": "P02", "x": 125.36, "y": 28.50,
         "grid_row": 56, "grid_col": 12},
        {"pier_id": "P03", "x": 165.36, "y": 18.50,
         "grid_row": 36, "grid_col": 14},
        {"pier_id": "P04", "x": 165.36, "y": 28.50,
         "grid_row": 56, "grid_col": 14},
    ]

    request = build_analysis_request(
        task_id="TASK-20261215-0001",
        project_id="TiedArchBridge_Push_01",
        cases=[
            build_analysis_case(
                "G0012_I003", piers, generation=12, individual_id=3)
        ],
        midas_model_version="MIDAS_V1.0",
        coordinate_system="PROJECT_XY",
        launch_direction=(1.0, 0.0),
        created_at=now_iso(),
    )

    response = _build_sample_response(request)
    fitness_config = default_fitness_config()

    paths = [
        _write_json("analysis_request_sample.json", request),
        _write_json("analysis_response_sample.json", response),
        _write_json("fitness_config_sample.json", fitness_config),
    ]

    for path in paths:
        print(path)


if __name__ == "__main__":
    main()
