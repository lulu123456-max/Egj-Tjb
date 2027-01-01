# -*- coding: utf-8 -*-
"""Read and write the live MIDAS model through MAPI.

The automatic launch-model builder must not write or import an MCT file.
This module gives it a small, testable gateway to MIDAS' DB endpoints and an
API-backed model snapshot that the existing M1/M2 geometry code can consume.

Only DB collections needed by the launch builder are read.  The raw payloads
are kept so edits can be sent back through the same MAPI endpoints without
losing fields the M3 planner does not understand.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence

from .mct_doc import Element, GroupInfo, Node


class MapiModelError(ValueError):
    """The live MIDAS model cannot be read or written as required."""


class MapiGateway(Protocol):
    """Minimal MAPI surface used by the M3 rebuild."""

    def open_model(self, path: str) -> Any: ...

    def save_as(self, path: str) -> Any: ...

    def get_db(self, code: str) -> dict[str, Any]: ...

    def put_db(self, code: str, assignments: dict[str, Any]) -> Any: ...

    def delete_db(self, code: str) -> Any: ...

    def delete_db_items(self, code: str, ids: Sequence[int]) -> Any: ...


class HttpMapiGateway:
    """MAPI gateway implemented on top of the project's HTTP client."""

    def __init__(self, client: Any) -> None:
        self.client = client

    def open_model(self, path: str) -> Any:
        return self.client.open_model(path)

    def save_as(self, path: str) -> Any:
        return self.client.save_as(path)

    def get_db(self, code: str) -> dict[str, Any]:
        return self.client.get_db(code)

    def put_db(self, code: str, assignments: dict[str, Any]) -> Any:
        return self.client.call("Put", f"/db/{code}", {"Assign": assignments})

    def delete_db(self, code: str) -> Any:
        return self.client.call("Delete", f"/db/{code}")

    def delete_db_items(self, code: str, ids: Sequence[int]) -> Any:
        # The documented per-record deletion route is /db/<table>/<id>.
        # Do one request per ID; the number of temporary support groups is
        # modest and a single failed request is easier to recover from.
        result: Any = None
        for item_id in ids:
            result = self.client.call("Delete", f"/db/{code}/{int(item_id)}")
        return result

    def analyse(
        self,
        timeout: float | None = None,
        *,
        progress_probe: Any | None = None,
        stall_timeout_s: float | None = None,
        completion_probe: Any | None = None,
        completion_settle_s: float = 0.0,
    ) -> Any:
        return self.client.analyse(
            timeout=timeout,
            progress_probe=progress_probe,
            stall_timeout_s=stall_timeout_s,
            completion_probe=completion_probe,
            completion_settle_s=completion_settle_s,
        )

    def post_table(self, argument: dict[str, Any], *,
                   timeout: float | None = None) -> Any:
        return self.client.post_table(argument, timeout=timeout)


def _inner(payload: Any, key: str) -> dict[str, Any]:
    if isinstance(payload, dict):
        value = payload.get(key)
        if isinstance(value, dict):
            return value
        # A few MAPI versions wrap GET responses this way.
        assign = payload.get("Assign")
        if isinstance(assign, dict):
            return assign
    return {}


def _items(payload: Any, key: str) -> dict[str, dict[str, Any]]:
    raw = _inner(payload, key)
    return {str(key_): value for key_, value in raw.items() if isinstance(value, dict)}


def _as_int_list(value: Any) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        value = [value]
    out: list[int] = []
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number:
            out.append(number)
    return out


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@dataclass
class MapiRawModel:
    """Raw DB collections of the currently open MIDAS model.

    Keys stay exactly as returned by MAPI (normally strings) so an update can
    be sent back without inventing new IDs.
    """

    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    elements: dict[str, dict[str, Any]] = field(default_factory=dict)
    groups: dict[str, dict[str, Any]] = field(default_factory=dict)
    constraints: dict[str, dict[str, Any]] = field(default_factory=dict)
    boundary_groups: dict[str, dict[str, Any]] = field(default_factory=dict)
    stages: dict[str, dict[str, Any]] = field(default_factory=dict)
    beam_loads: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def read(cls, gateway: MapiGateway) -> "MapiRawModel":
        return cls(
            nodes=_items(gateway.get_db("NODE"), "NODE"),
            elements=_items(gateway.get_db("ELEM"), "ELEM"),
            groups=_items(gateway.get_db("GRUP"), "GRUP"),
            constraints=_items(gateway.get_db("CONS"), "CONS"),
            boundary_groups=_items(gateway.get_db("BNGR"), "BNGR"),
            stages=_items(gateway.get_db("STAG"), "STAG"),
            beam_loads=_items(gateway.get_db("BMLD"), "BMLD"),
        )

    # ---------------------------------------------------------------- views
    def geometry_model(self) -> "MapiGeometryModel":
        return MapiGeometryModel.from_raw(self)

    def group_name_to_id(self) -> dict[str, str]:
        return {
            str(item.get("NAME", "")).strip(): key
            for key, item in self.boundary_groups.items()
            if str(item.get("NAME", "")).strip()
        }

    def group_dofs(self) -> dict[str, set[str]]:
        """Return the constraint patterns currently assigned to each group."""
        result: dict[str, set[str]] = {}
        for entry in self.constraints.values():
            for item in entry.get("ITEMS", []) or []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("GROUP_NAME", "")).strip()
                dof = str(item.get("CONSTRAINT", "")).strip()
                if name:
                    result.setdefault(name, set()).add(dof)
        return result

    def stage_records(self) -> list[dict[str, Any]]:
        """Return construction stages sorted by ``NO``."""
        return sorted(
            (item for item in self.stages.values() if isinstance(item, dict)),
            key=lambda item: (
                int(item.get("NO", 0) or 0),
                str(item.get("NAME", "")),
            ),
        )


class MapiGeometryModel:
    """API-backed snapshot with the fields consumed by M1/M2.

    It deliberately implements only the small surface used by
    ``launch_geometry`` and ``launch_stage_plan``.  M2 itself remains unaware
    of whether the geometry came from MCT or MAPI.
    """

    def __init__(
        self,
        nodes: dict[int, Node],
        elements: dict[int, Element],
        groups: dict[str, GroupInfo],
        stages: Sequence[dict[str, Any]],
        *,
        raw: MapiRawModel | None = None,
    ) -> None:
        self.nodes = nodes
        self.elements = elements
        self.groups = groups
        self.stages = tuple(stages)
        self.raw = raw

    @classmethod
    def from_raw(cls, raw: MapiRawModel) -> "MapiGeometryModel":
        nodes: dict[int, Node] = {}
        for key, item in raw.nodes.items():
            try:
                node_id = int(key)
            except (TypeError, ValueError):
                continue
            nodes[node_id] = Node(
                node_id,
                _num(item.get("X")),
                _num(item.get("Y")),
                _num(item.get("Z")),
            )

        elements: dict[int, Element] = {}
        for key, item in raw.elements.items():
            try:
                element_id = int(key)
            except (TypeError, ValueError):
                continue
            node_ids = tuple(_as_int_list(item.get("NODE")))
            if not node_ids:
                continue
            type_ = str(item.get("TYPE", "")).upper()
            elements[element_id] = Element(
                id=element_id,
                type=type_,
                mat=int(item.get("MATL", 0) or 0),
                sect=int(item.get("SECT", 0) or 0),
                ni=node_ids[0],
                nj=node_ids[1] if len(node_ids) > 1 else node_ids[0],
                angle=_num(item.get("ANGLE")),
                sub=int(item.get("STYPE", 0) or 0),
                nodes=node_ids,
            )

        groups: dict[str, GroupInfo] = {}
        for item in raw.groups.values():
            name = str(item.get("NAME", "")).strip()
            if not name:
                continue
            groups[name] = GroupInfo(
                name=name,
                nodes=set(_as_int_list(item.get("N_LIST"))),
                elems=set(_as_int_list(item.get("E_LIST"))),
                plane=str(item.get("P_TYPE", "0")),
            )

        return cls(nodes, elements, groups, raw.stage_records(), raw=raw)

    # --------------------------------------------------------------- M1/M2 API
    def node(self, node_id: int) -> Node:
        try:
            return self.nodes[int(node_id)]
        except KeyError as exc:
            raise KeyError(f"节点 {node_id} 不存在") from exc

    def beam_ends(self, element_id: int) -> tuple[Node, Node]:
        element = self.elements.get(int(element_id))
        if element is None or not element.is_beam:
            raise MapiModelError(f"单元 {element_id} 不是梁单元")
        return self.node(element.ni), self.node(element.nj)

    def max_node_id(self) -> int:
        return max(self.nodes) if self.nodes else 0

    def max_element_id(self) -> int:
        return max(self.elements) if self.elements else 0

    def element_is_beam(self, element_id: int) -> bool:
        element = self.elements.get(int(element_id))
        return bool(element and element.is_beam)

    def groups_with_element(self, element_id: int) -> list[GroupInfo]:
        return [
            group for group in self.groups.values()
            if int(element_id) in group.elems
        ]


def read_api_model(gateway: MapiGateway, base_model: str) -> tuple[MapiRawModel, MapiGeometryModel]:
    """Open the base model and read both raw and geometry views.

    ``base_model`` is the authoritative ``.mcb`` file, not an MCT export.
    """

    gateway.open_model(str(base_model))
    raw = MapiRawModel.read(gateway)
    geometry = raw.geometry_model()
    referenced_nodes = {
        node_id for group in geometry.groups.values() for node_id in group.nodes
    }
    referenced_elements = {
        element_id for group in geometry.groups.values() for element_id in group.elems
    }
    missing_nodes = referenced_nodes - set(geometry.nodes)
    missing_elements = referenced_elements - set(geometry.elements)
    if missing_nodes or missing_elements:
        raise MapiModelError(
            "MAPI 当前显示施工阶段返回的模型不完整：结构组引用的节点/单元缺失"
            f"（节点 {len(missing_nodes)} 个、单元 {len(missing_elements)} 个）。"
            "请把 MIDAS 的当前显示阶段切回基础/Base Stage 后重试。"
        )
    return raw, geometry


__all__ = [
    "HttpMapiGateway",
    "MapiGateway",
    "MapiGeometryModel",
    "MapiModelError",
    "MapiRawModel",
    "read_api_model",
]
