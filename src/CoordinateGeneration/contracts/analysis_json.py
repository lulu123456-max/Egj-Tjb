# -*- coding: utf-8 -*-
"""B -> A / A -> B 的 JSON 契约构造与解析工具。

对应文件：MIDAS_JSON_API_Spec_v1.0.md
"""

import json
import math
from datetime import datetime


SCHEMA_VERSION = "1.0"
MESSAGE_REQUEST = "AnalysisRequest"
MESSAGE_RESPONSE = "AnalysisResponse"


def now_iso():
    """返回带时区偏移的 ISO 8601 时间字符串。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _normalize_piers(piers):
    """把坐标序列规范化为接口要求的 pier 对象列表。"""
    out = []
    for index, pier in enumerate(piers, start=1):
        if isinstance(pier, dict):
            if "x" not in pier or "y" not in pier:
                raise ValueError("pier 字典必须包含 x 和 y")
            item = {
                "pier_id": str(pier.get("pier_id", "P{:02d}".format(index))),
                "x": float(pier["x"]),
                "y": float(pier["y"]),
            }
            for key in ("grid_row", "grid_col", "section_id"):
                if key in pier and pier[key] is not None:
                    item[key] = pier[key]
        else:
            if len(pier) < 2:
                raise ValueError("pier 序列至少包含 x, y 两个值")
            item = {
                "pier_id": "P{:02d}".format(index),
                "x": float(pier[0]),
                "y": float(pier[1]),
            }
            if len(pier) >= 3 and pier[2] is not None:
                item["section_id"] = str(pier[2])
        out.append(item)
    return out


def build_analysis_case(case_id, piers, generation=None, individual_id=None):
    """构造单个候选方案 case。"""
    if not case_id:
        raise ValueError("case_id 不能为空")
    data = {
        "case_id": str(case_id),
        "piers": _normalize_piers(piers),
    }
    if generation is not None:
        data["generation"] = int(generation)
    if individual_id is not None:
        data["individual_id"] = int(individual_id)
    return data


def _normalize_direction(direction):
    if direction is None:
        return {"x": 1.0, "y": 0.0}
    if isinstance(direction, dict):
        x, y = float(direction["x"]), float(direction["y"])
    else:
        x, y = float(direction[0]), float(direction[1])
    norm = math.hypot(x, y)
    if norm <= 1e-12:
        raise ValueError("顶推方向向量不能为零向量")
    return {"x": x / norm, "y": y / norm}


def build_analysis_request(
    task_id,
    project_id,
    cases,
    midas_model_version="MIDAS_V1.0",
    coordinate_system="PROJECT_XY",
    launch_direction=None,
    created_at=None,
):
    """构造 B -> A 的 AnalysisRequest。

    cases 可以是：
    1. build_analysis_case() 生成的 case 字典列表；
    2. 每项为 {"case_id": ..., "piers": ...} 的字典列表；
    3. 每项为坐标点列表的列表，此时自动生成 case_id。
    """
    normalized_cases = []
    for index, case in enumerate(cases, start=1):
        if isinstance(case, dict) and "piers" in case:
            cid = case.get("case_id", "CASE_{:03d}".format(index))
            normalized_cases.append(
                build_analysis_case(
                    cid,
                    case["piers"],
                    generation=case.get("generation"),
                    individual_id=case.get("individual_id"),
                )
            )
        else:
            normalized_cases.append(
                build_analysis_case("CASE_{:03d}".format(index), case)
            )

    if not normalized_cases:
        raise ValueError("cases 不能为空")

    return {
        "schema_version": SCHEMA_VERSION,
        "message_type": MESSAGE_REQUEST,
        "task_id": str(task_id),
        "project_id": str(project_id),
        "sender": "B",
        "receiver": "A",
        "created_at": created_at or now_iso(),
        "units": {
            "coordinate": "m",
            "stress": "MPa",
        },
        "coordinate_system": str(coordinate_system),
        "model_config": {
            "midas_model_version": str(midas_model_version),
            "analysis_scope": "full_launch_process",
            "launch_direction": _normalize_direction(launch_direction),
        },
        "result_definition": {
            "stress_value": "max_absolute_over_all_stages",
        },
        "cases": normalized_cases,
    }


def export_analysis_request(path, request):
    """将 AnalysisRequest 写入 JSON 文件。"""
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(request, fp, ensure_ascii=False, indent=2)
    return path


def parse_analysis_response(response):
    """从 dict / JSON 字符串 / JSON 文件路径中读取 AnalysisResponse。"""
    if isinstance(response, dict):
        data = response
    elif isinstance(response, str) and response.strip().startswith("{"):
        data = json.loads(response)
    else:
        with open(response, "r", encoding="utf-8") as fp:
            data = json.load(fp)

    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("响应协议版本不受支持：{}".format(data.get("schema_version")))
    if data.get("message_type") != MESSAGE_RESPONSE:
        raise ValueError("message_type 不是 AnalysisResponse")
    if "results" not in data or not isinstance(data["results"], list):
        raise ValueError("响应缺少 results 数组")
    return data


def results_by_case_id(response):
    """把响应结果按 case_id 建立索引。"""
    data = parse_analysis_response(response)
    return {item["case_id"]: item for item in data["results"]}
