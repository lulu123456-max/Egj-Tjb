# -*- coding: utf-8 -*-
"""监控页适应度配置贯通验证（离线，无需 MIDAS / GUI）。

检查 build_snapshot 在传入用户 fitness_config 时，用同一份限值/权重计算
各 case 的 score；省略时用默认配置（向后兼容）。这是 FP-B-03-01 的第 4 项
验收：监控页与求解器的 score 口径必须一致。
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from src.CoordinateGeneration.monitoring.progress_model import build_snapshot  # noqa: E402
from src.CoordinateGeneration.optimization.config import default_fitness_config  # noqa: E402
from src.midas_opt.exchange import request_filename, response_filename  # noqa: E402


EXAMPLES = Path(BASE_DIR) / "examples"
CASE_ID = "C-FIT-01"


def _sample_response(value=200.0):
    """六项力学指标均为 value 的样例响应结果项。"""
    metric = {"value": value, "critical_stage": 1, "critical_section": "S1"}
    return {
        "case_id": CASE_ID,
        "status": "success",
        "mechanics": {
            "guide_beam": {
                "combined_stress_max_abs_mpa": dict(metric),
                "shear_stress_max_abs_mpa": dict(metric),
            },
            "main_girder": {
                "main_arch": {
                    "combined_stress_max_abs_mpa": dict(metric),
                    "shear_stress_max_abs_mpa": dict(metric),
                },
                "tie_beam": {
                    "combined_stress_max_abs_mpa": dict(metric),
                    "shear_stress_max_abs_mpa": dict(metric),
                },
            },
        },
        "error": None,
    }


def _load_example(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def main():
    tmp = Path(tempfile.mkdtemp(prefix="check_monitor_fitness_"))
    try:
        task_id = "TASK-FIT-01"

        # 请求/响应都基于规范样例修改，保留 schema_version 等必需字段。
        request = _load_example("analysis_request_sample.json")
        request["task_id"] = task_id
        request["cases"] = [{
            "case_id": CASE_ID,
            "piers": [{"pier_id": "P01", "x": 125.36, "y": 15.8}],
            "generation": 0,
            "individual_id": 0,
        }]
        response = _load_example("analysis_response_sample.json")
        response["task_id"] = task_id
        response["status"] = "completed"
        response["results"] = [_sample_response(200.0)]
        response["failed_case_ids"] = []

        (tmp / request_filename(task_id)).write_text(
            json.dumps(request, ensure_ascii=False), encoding="utf-8"
        )
        (tmp / response_filename(task_id)).write_text(
            json.dumps(response, ensure_ascii=False), encoding="utf-8"
        )

        # 1. 省略 config：向后兼容，能正常算出 score
        snap_default = build_snapshot(task_id, tmp)
        assert snap_default.found_response, "应找到响应文件"
        assert len(snap_default.cases) == 1, "应解析出一个 case"
        default_score = snap_default.cases[0].score
        assert default_score not in (None, float("inf")), "默认配置应算出有限 score"

        # 2. 传入自定义 config：把第一项限值放宽到 400，score 应下降
        cfg = default_fitness_config()
        cfg["metrics"][0]["limit_mpa"] = 400.0
        cfg["metrics"][0]["limit_source"] = "user_input"
        snap_custom = build_snapshot(task_id, tmp, cfg)
        custom_score = snap_custom.cases[0].score
        assert custom_score < default_score, (
            "传入用户配置后 score 应随限值变化：{:.4f} vs {:.4f}".format(
                custom_score, default_score
            )
        )

        # 3. 传入与默认完全相同的 config：结果应与省略时一致
        snap_same = build_snapshot(task_id, tmp, default_fitness_config())
        assert abs(snap_same.cases[0].score - default_score) < 1e-9, \
            "同配置下 score 应与默认一致"

        print("[1/3] 省略 config 向后兼容 OK")
        print("[2/3] 传入用户 config 改变 score OK")
        print("[3/3] 同配置结果一致 OK")
        print("ALL CHECKS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
