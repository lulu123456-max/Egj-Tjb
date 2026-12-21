# -*- coding: utf-8 -*-
"""FP-J-05-01 自检：Spec v1.1 墩位类型契约。

覆盖验收标准：
1. schema_version 严格 1.1，拒绝 1.0 历史报文；
2. 省略 pier_type 默认 temporary，显式 permanent 保留；
3. 非法 pier_type 报 INVALID_PIER_TYPE（代码 + Spec §7 + A 侧要求文档登记）；
4. 同坐标 temporary/permanent 得到不同 layout_id；
5. examples 示例报文、contracts.py、exchange.py 已同步到 v1.1。

运行：python scripts/check_spec_v11.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import (  # noqa: E402
    ERROR_CODES,
    PIER_TYPES,
    SCHEMA_VERSION,
    Layout,
    Pier,
)
from src.midas_opt.exchange import (  # noqa: E402
    ExchangeError,
    build_analysis_request,
    parse_analysis_request,
)

TASK = "TASK-CHECK-V11"
PROJECT = "TiedArchBridge_Push_01"
_failures: list[str] = []


def check(cond: bool, label: str) -> None:
    if cond:
        print(f"[OK] {label}")
    else:
        _failures.append(label)
        print(f"[FAIL] {label}")


def _request() -> dict:
    return build_analysis_request(TASK, PROJECT, [{
        "case_id": "C1",
        "piers": [
            {"pier_id": "P01", "x": 1.0, "y": 2.0, "pier_type": "permanent"},
            {"pier_id": "P02", "x": 3.0, "y": 4.0},
        ],
    }])


def main() -> int:
    # 1. 版本常量与严格校验
    check(SCHEMA_VERSION == "1.1", "SCHEMA_VERSION 为 1.1")
    rec = _request()
    check(rec["schema_version"] == "1.1", "构造的请求带 schema_version=1.1")
    v10 = json.loads(json.dumps(rec))
    v10["schema_version"] = "1.0"
    try:
        parse_analysis_request(v10)
        check(False, "拒绝 schema_version=1.0 历史报文")
    except ExchangeError as exc:
        check(exc.code == "INVALID_SCHEMA_VERSION", "拒绝 schema_version=1.0 历史报文")

    # 2. 缺省 / 显式语义
    check(set(PIER_TYPES) == {"temporary", "permanent"}, "pier_type 取值集合正确")
    parsed = parse_analysis_request(rec)
    check(parsed.cases[0].piers[0].pier_type == "permanent", "显式 permanent 解析后保留")
    check(parsed.cases[0].piers[1].pier_type == "temporary", "缺省 pier_type 解析为 temporary")
    omitted = json.loads(json.dumps(rec))
    for case in omitted["cases"]:
        for pier in case["piers"]:
            pier.pop("pier_type", None)
    parsed_omitted = parse_analysis_request(omitted)
    check(all(p.pier_type == "temporary" for c in parsed_omitted.cases for p in c.piers),
          "v1.1 省略 pier_type 报文默认 temporary")

    # 3. 非法值统一错误码
    check("INVALID_PIER_TYPE" in ERROR_CODES, "INVALID_PIER_TYPE 已登记 contracts.ERROR_CODES")
    bad = json.loads(json.dumps(rec))
    bad["cases"][0]["piers"][0]["pier_type"] = "bogus"
    try:
        parse_analysis_request(bad)
        check(False, "非法 pier_type 解析报错 INVALID_PIER_TYPE")
    except ExchangeError as exc:
        check(exc.code == "INVALID_PIER_TYPE", "非法 pier_type 解析报错 INVALID_PIER_TYPE")

    # 4. 缓存键纳入 pier_type
    a = Layout(piers=(Pier(10.0, 0.0, pier_type="temporary"),))
    b = Layout(piers=(Pier(10.0, 0.0, pier_type="permanent"),))
    check(a.layout_id() != b.layout_id(), "同坐标 temporary/permanent 的 layout_id 不同")

    # 5. 文档与示例同步
    spec_v11 = ROOT / "docs" / "MIDAS_JSON_API_Spec_v1.1.md"
    check(spec_v11.is_file(), "docs/MIDAS_JSON_API_Spec_v1.1.md 存在")
    spec_text = spec_v11.read_text(encoding="utf-8")
    check('"INVALID_PIER_TYPE"' in spec_text or "`INVALID_PIER_TYPE`" in spec_text,
          "Spec §7 登记 INVALID_PIER_TYPE")
    check("pier_type" in spec_text and "permanent" in spec_text, "Spec 含 pier_type 语义说明")
    aside = (ROOT / "docs" / "A_SIDE_DATA_WRITE_REQUIREMENTS.md").read_text(encoding="utf-8")
    check("INVALID_PIER_TYPE" in aside and "pier_type" in aside, "A 侧写入要求已同步字段说明")
    req_sample = json.loads((ROOT / "examples" / "analysis_request_sample.json").read_text(encoding="utf-8"))
    resp_sample = json.loads((ROOT / "examples" / "analysis_response_sample.json").read_text(encoding="utf-8"))
    check(req_sample["schema_version"] == "1.1", "示例请求 schema_version=1.1")
    check(resp_sample["schema_version"] == "1.1", "示例响应 schema_version=1.1")
    check(any(p.get("pier_type") for c in req_sample["cases"] for p in c["piers"]),
          "示例请求含显式 pier_type")

    if _failures:
        print(f"\n共 {len(_failures)} 项失败：{_failures}")
        return 1
    print("\n全部检查通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
