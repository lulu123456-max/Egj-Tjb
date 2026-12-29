# -*- coding: utf-8 -*-
"""方案坐标导出：从推荐方案 payload 生成临时墩 / 永久墩坐标明细。

输入为自动优化结束产出的推荐方案 payload（内存中的 ``finished`` 或
``exports/Recommended_<批次>.json``），输出为 CSV（Excel 可直接打开）或 JSON。
本模块不依赖 Qt，便于单独测试与脚本复用。

坐标约定
--------
- 单位 m，坐标系与交换请求 / 图纸一致（直接取 payload 中的 ``x`` / ``y``）；
- 临时墩按 x 升序、同列 y 升序编号 ``T01``、``T02``…，「列号」为 x 去重后的
  1 基序号；永久墩沿用 payload 的 ``F01``… 编号（缺失时按顺序补号）。
"""
from __future__ import annotations

import csv
import json
import math
import re
from datetime import datetime
from pathlib import Path

CSV_HEADER = ["方案", "墩类型", "墩号", "列号", "X(m)", "Y(m)"]
TEMPORARY_LABEL = "临时墩"
PERMANENT_LABEL = "永久墩"
COORD_DIGITS = 3
_DUPLICATE_RE = re.compile(r"与「(.+?)」相同")


def _number(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def scheme_label(scheme, index: int = 0) -> str:
    label = str((scheme or {}).get("label") or "").strip()
    return label or "方案{}".format(index + 1)


def duplicate_of(scheme) -> str | None:
    """若方案理由标注「与「X」相同」则返回 X，否则返回 None。"""
    matched = _DUPLICATE_RE.search(str((scheme or {}).get("reason") or ""))
    return matched.group(1) if matched else None


def _temporary_piers(scheme) -> list[tuple[float, float]]:
    piers = []
    for item in (scheme or {}).get("piers") or []:
        if str(item.get("pier_type") or "temporary") == "permanent":
            continue
        x, y = _number(item.get("x")), _number(item.get("y"))
        if x is not None and y is not None:
            piers.append((x, y))
    if not piers and (scheme or {}).get("xs"):
        amp = _number(scheme.get("a"))
        if amp is not None:
            for value in scheme.get("xs") or []:
                x = _number(value)
                if x is not None:
                    piers.extend([(x, -amp), (x, amp)])
    piers.sort(key=lambda pair: (round(pair[0], 6), pair[1]))
    return piers


def _permanent_piers(scheme, payload=None) -> list[dict]:
    result = []
    for item in (scheme or {}).get("piers") or []:
        if str(item.get("pier_type") or "") != "permanent":
            continue
        x, y = _number(item.get("x")), _number(item.get("y"))
        if x is not None and y is not None:
            result.append({
                "pier_id": str(item.get("pier_id") or ""),
                "x": x, "y": y,
            })
    if not result:
        for item in (payload or {}).get("permanent_piers") or []:
            x, y = _number(item.get("x")), _number(item.get("y"))
            if x is not None and y is not None:
                result.append({"pier_id": "", "x": x, "y": y})
    for index, item in enumerate(result, start=1):
        if not item["pier_id"]:
            item["pier_id"] = "F{:02d}".format(index)
    return result


def scheme_summary(scheme, payload=None) -> dict:
    """方案摘要：临时墩数、列数、永久墩数与重复说明，供对话框展示。"""
    temporary = _temporary_piers(scheme)
    columns = sorted({round(x, 6) for x, _ in temporary})
    permanent = _permanent_piers(scheme, payload)
    return {
        "label": scheme_label(scheme),
        "temporary_count": len(temporary),
        "column_count": len(columns),
        "permanent_count": len(permanent),
        "duplicate_of": duplicate_of(scheme),
    }


def build_scheme_coordinates(scheme, index: int = 0, include_permanent: bool = True,
                             payload=None) -> dict:
    """把单个方案转为导出用坐标结构。"""
    label = scheme_label(scheme, index)
    temporary = _temporary_piers(scheme)
    columns = sorted({round(x, 6) for x, _ in temporary})
    column_index = {value: seq + 1 for seq, value in enumerate(columns)}
    temporary_items = [
        {
            "id": "T{:02d}".format(seq),
            "column": column_index[round(x, 6)],
            "x": round(x, COORD_DIGITS),
            "y": round(y, COORD_DIGITS),
        }
        for seq, (x, y) in enumerate(temporary, start=1)
    ]
    permanent_items = []
    if include_permanent:
        for seq, item in enumerate(_permanent_piers(scheme, payload), start=1):
            permanent_items.append({
                "id": item["pier_id"] or "F{:02d}".format(seq),
                "x": round(item["x"], COORD_DIGITS),
                "y": round(item["y"], COORD_DIGITS),
            })
    amp = _number((scheme or {}).get("a"))
    spread = _number((scheme or {}).get("spacing_spread"))
    pier_count = (scheme or {}).get("pier_count")
    return {
        "label": label,
        "pier_count": len(temporary) if pier_count is None else pier_count,
        "fitness": _number((scheme or {}).get("fitness")),
        "spacing_spread": None if spread is None else round(spread, COORD_DIGITS),
        "a": None if amp is None else round(amp, COORD_DIGITS),
        "xs": [round(value, COORD_DIGITS) for value in columns],
        "temporary_piers": temporary_items,
        "permanent_piers": permanent_items,
    }


def build_coordinates(payload, indices=None, include_permanent: bool = True) -> list[dict]:
    """按方案下标列表（默认全部）生成坐标结构；越界下标忽略。"""
    scheme_list = (payload or {}).get("schemes") or []
    if indices is None:
        indices = list(range(len(scheme_list)))
    result = []
    for index in indices:
        if isinstance(index, int) and 0 <= index < len(scheme_list):
            result.append(build_scheme_coordinates(
                scheme_list[index], index, include_permanent, payload))
    return result


def coordinate_rows(schemes: list[dict]) -> list[list]:
    """扁平成 CSV 行（临时墩在前、永久墩在后，方案内保持编号顺序）。"""
    rows = []
    for scheme in schemes:
        for pier in scheme.get("temporary_piers") or []:
            rows.append([
                scheme["label"], TEMPORARY_LABEL, pier["id"], pier["column"],
                "{:.3f}".format(pier["x"]), "{:.3f}".format(pier["y"]),
            ])
        for pier in scheme.get("permanent_piers") or []:
            rows.append([
                scheme["label"], PERMANENT_LABEL, pier["id"], "—",
                "{:.3f}".format(pier["x"]), "{:.3f}".format(pier["y"]),
            ])
    return rows


def write_coordinates_csv(schemes: list[dict], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(CSV_HEADER)
        writer.writerows(coordinate_rows(schemes))
    return target


def write_coordinates_json(payload, schemes: list[dict], path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "batch_id": str((payload or {}).get("batch_id") or ""),
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "unit": "m",
        "schemes": schemes,
    }
    target.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def write_coordinates(payload, schemes: list[dict], path: str | Path,
                      fmt: str = "csv") -> Path:
    if fmt and str(fmt).lower() == "json":
        return write_coordinates_json(payload, schemes, path)
    return write_coordinates_csv(schemes, path)


def export_coordinates(payload, indices, path: str | Path, fmt: str = "csv",
                       include_permanent: bool = True) -> Path:
    """一键导出：按方案下标列表写 CSV / JSON；无有效方案时抛 ValueError。"""
    schemes = build_coordinates(payload, indices, include_permanent)
    if not schemes:
        raise ValueError("未选择可导出的方案")
    return write_coordinates(payload, schemes, path, fmt)


def default_filename(payload, fmt: str = "csv") -> str:
    batch = str((payload or {}).get("batch_id") or "推荐方案").strip() or "推荐方案"
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    ext = "json" if str(fmt).lower() == "json" else "csv"
    return "方案坐标_{}_{}.{}".format(batch, stamp, ext)


__all__ = [
    "CSV_HEADER", "TEMPORARY_LABEL", "PERMANENT_LABEL",
    "scheme_label", "duplicate_of", "scheme_summary",
    "build_scheme_coordinates", "build_coordinates", "coordinate_rows",
    "write_coordinates_csv", "write_coordinates_json", "write_coordinates",
    "export_coordinates", "default_filename",
]
