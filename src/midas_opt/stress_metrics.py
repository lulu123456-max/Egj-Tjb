# -*- coding: utf-8 -*-
"""BeamStress 结果表解析与六项应力指标聚合。

本模块只做纯计算，不碰网络和 MIDAS 会话，便于离线测试：

- 解析 MAPI ``/POST/TABLE`` 返回的 ``HEAD + DATA`` 行表，同时兼容测试中的
  逐行字典；
- 在调用方给定的行集（通常是某个结构组的全部施工阶段）中取最大值；
- 组合应力只使用 ``Cb(min/max)`` 与 ``Cb1~Cb4``，剪应力只使用
  ``Shear-y`` / ``Shear-z``；
- 通过 ``scale`` 把 MAPI 梁应力单位换算成 MPa。
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Mapping, Sequence

from .contracts import MetricValue

#: 六项指标中的“组合应力”口径（docs/MIDAS_API使用笔记.md 第 4 节）。
COMBINED_STRESS_COMPONENTS = (
    "Cb(min/max)",
    "Cb1(-y+z)",
    "Cb2(+y+z)",
    "Cb3(+y-z)",
    "Cb4(-y-z)",
)

#: 剪应力口径。
SHEAR_STRESS_COMPONENTS = ("Shear-y", "Shear-z")

#: MIDAS 模型使用 kN、m 时，应力结果 kN/m² 换算成 MPa 的系数。
STRESS_TO_MPA = 1.0e-3


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _stage_of(row: Mapping[str, Any]) -> str | None:
    for key in ("Stage", "Stage Name", "STAGE"):
        if key in row and row[key] not in (None, ""):
            return str(row[key])
    return None


def beam_stress_rows(payload: Any, table_name: str = "BeamStress") -> list[dict[str, Any]]:
    """把 MAPI 的 BeamStress 响应规整成逐行字典。

    实际响应形如::

        {"BeamStress": {"HEAD": ["Elem", "Stage", ...],
                        "DATA": [["5905", "拼主拱", ...], ...]}}

    也接受 ``HEAD + DATA`` 直接在顶层的响应、以及已经规整过的逐行字典。
    不识别或参数不完整的响应返回空列表，由上层按取数失败处理。
    """

    block: Any = None
    if isinstance(payload, Mapping):
        if table_name in payload:
            block = payload[table_name]
        elif "HEAD" in payload or "DATA" in payload:
            block = payload
    elif isinstance(payload, (list, tuple)):
        block = payload

    if isinstance(block, (list, tuple)):
        return [
            dict(row) for row in block
            if isinstance(row, Mapping)
        ]
    if not isinstance(block, Mapping):
        return []

    data = block.get("DATA")
    if not isinstance(data, (list, tuple)):
        return []

    if not data:
        return []
    if all(isinstance(row, Mapping) for row in data):
        return [dict(row) for row in data]

    head = block.get("HEAD")
    if not isinstance(head, (list, tuple)) or not head:
        return []
    columns = [str(name) for name in head]
    rows: list[dict[str, Any]] = []
    for row in data:
        if isinstance(row, Mapping):
            rows.append(dict(row))
            continue
        if not isinstance(row, (list, tuple)) or len(row) < len(columns):
            continue
        rows.append(dict(zip(columns, row)))
    return rows


def aggregate_max_abs(
    rows: Iterable[Mapping[str, Any]],
    components: Sequence[str],
    *,
    entity_key: str = "Elem",
    stage_index: Mapping[str, int] | None = None,
    scale: float = 1.0,
) -> MetricValue | None:
    """在行集中取指定分量的全过程最大绝对值。

    - ``components`` 中只要有一列在任意一行中出现就参与比较；
    - 结果先乘 ``scale`` 再四舍五入到三位小数；
    - 能对上阶段名称时写 ``critical_stage``，单元号写 ``critical_section``。
    """

    stable_rows = list(rows)
    present = [name for name in components if any(name in row for row in stable_rows)]
    if not present:
        return None

    best: tuple[float, str | None, str | None] | None = None
    for row in stable_rows:
        stage = _stage_of(row)
        element = row.get(entity_key)
        for component in present:
            raw = _to_float(row.get(component))
            if raw is None:
                continue
            score = abs(raw)
            if best is None or score > best[0]:
                best = (
                    score,
                    stage,
                    str(element) if element not in (None, "") else None,
                )
    if best is None:
        return None

    stage_no = None
    if stage_index and best[1] in stage_index:
        stage_no = int(stage_index[best[1]])
    return MetricValue(
        value=round(best[0] * float(scale), 3),
        critical_stage=stage_no,
        critical_section=best[2],
    )


__all__ = [
    "COMBINED_STRESS_COMPONENTS",
    "SHEAR_STRESS_COMPONENTS",
    "STRESS_TO_MPA",
    "aggregate_max_abs",
    "beam_stress_rows",
]
