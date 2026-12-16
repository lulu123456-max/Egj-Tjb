# -*- coding: utf-8 -*-
"""Read-only reader for the parts of an MCT template we need.

The automatic launch-model builder uses a base MCT as a template.  This
module understands nodes, beam/plate connectivity, structure groups,
constraints, boundary groups and construction-stage actions.  Everything
else is kept in the original section text for later writing passes.

This module deliberately does not write or mutate a model yet; the write
back and mesh-editing primitives belong to the rebuild module.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


class MctError(ValueError):
    """The MCT template does not have the structure required by the builder."""


_ID_RANGE = re.compile(r"^(\d+)to(\d+)(?:by(\d+))?$", re.IGNORECASE)


def expand_ids(text: str) -> set[int]:
    """Expand MIDAS id lists such as ``1 2to5 10to20by2``."""
    out: set[int] = set()
    for token in text.replace("\\", " ").replace(",", " ").split():
        token = token.strip()
        if not token:
            continue
        match = _ID_RANGE.match(token)
        if match:
            start, stop = int(match.group(1)), int(match.group(2))
            step = int(match.group(3) or 1)
            if step <= 0:
                raise MctError(f"非法 ID 步长：{token!r}")
            out.update(range(start, stop + 1, step))
        elif token.isdigit():
            out.add(int(token))
        else:
            raise MctError(f"无法解析 MIDAS 编号列表：{token!r}")
    return out


@dataclass
class Section:
    name: str
    header: str
    body: list[str]


@dataclass(frozen=True)
class Node:
    id: int
    x: float
    y: float
    z: float


@dataclass
class Element:
    id: int
    type: str
    mat: int
    sect: int
    ni: int
    nj: int
    angle: float = 0.0
    sub: int = 0
    raw: str = ""
    nodes: tuple[int, ...] = ()

    @property
    def is_beam(self) -> bool:
        return self.type.upper() == "BEAM"


@dataclass
class GroupInfo:
    name: str
    nodes: set[int]
    elems: set[int]
    plane: str = ""
    extra_fields: list[str] = field(default_factory=list)


@dataclass
class ConstraintRow:
    nodes: set[int]
    dof: str
    group: str


@dataclass
class BoundaryGroup:
    name: str
    rest: str = ""


@dataclass
class Stage:
    name: str
    name_line: str
    actions: dict[str, list[str]]
    action_order: list[str]


def _section_name(header: str) -> str:
    head = header.split(";", 1)[0].strip()
    if not head:
        return ""
    return head.split()[0].rstrip(",").upper()


def _logical_lines(lines: Iterable[str]) -> list[str]:
    """Join MIDAS backslash continuations while preserving data order."""
    out: list[str] = []
    buf = ""
    for raw in lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith(";"):
            continue
        if stripped.endswith("\\"):
            buf += stripped[:-1].rstrip() + " "
        else:
            out.append((buf + stripped).strip())
            buf = ""
    if buf.strip():
        out.append(buf.strip())
    return out


class MctDocument:
    """Parsed, read-only MCT template."""

    def __init__(self, text: str, *, source: str | Path | None = None,
                 encoding: str = "gbk") -> None:
        self.source = Path(source) if source is not None else None
        self.encoding = encoding
        self.text = text
        self.preamble: list[str] = []
        self.sections: list[Section] = []
        self._parse_sections()
        self.nodes: dict[int, Node] = {}
        self.elements: dict[int, Element] = {}
        self.groups: dict[str, GroupInfo] = {}
        self.constraints: list[ConstraintRow] = []
        self.boundary_groups: list[BoundaryGroup] = []
        self.stages: list[Stage] = []
        self.stage_prefix: list[str] = []
        self._parse_model()

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------
    @classmethod
    def read(cls, path: str | Path, *, encoding: str = "gbk") -> "MctDocument":
        return cls(Path(path).read_bytes().decode(encoding, errors="replace"),
                   source=path, encoding=encoding)

    def _parse_sections(self) -> None:
        lines = self.text.splitlines()
        current: Section | None = None
        i = 0
        while i < len(lines) and not lines[i].startswith("*"):
            self.preamble.append(lines[i])
            i += 1
        while i < len(lines):
            line = lines[i]
            if line.startswith("*"):
                current = Section(_section_name(line), line, [])
                self.sections.append(current)
            elif current is None:
                self.preamble.append(line)
            else:
                current.body.append(line)
            i += 1

    def section(self, name: str) -> Section | None:
        target = name.upper()
        for section in self.sections:
            if section.name == target:
                return section
        return None

    def sections_named(self, name: str) -> list[Section]:
        target = name.upper()
        return [s for s in self.sections if s.name == target]

    def _parse_model(self) -> None:
        node_section = self._require_section("*NODE")
        for line in _logical_lines(node_section.body):
            fields = [x.strip() for x in line.split(",")]
            if len(fields) >= 4 and fields[0].isdigit():
                self.nodes[int(fields[0])] = Node(
                    int(fields[0]), float(fields[1]), float(fields[2]), float(fields[3])
                )

        elem_section = self._require_section("*ELEMENT")
        for raw in elem_section.body:
            line = raw.strip()
            if not line or line.startswith(";"):
                continue
            fields = [x.strip() for x in line.split(",")]
            if not fields[0].isdigit():
                continue
            eid = int(fields[0])
            etype = fields[1].upper()
            if etype == "BEAM" and len(fields) >= 8:
                self.elements[eid] = Element(
                    eid, etype, int(fields[2]), int(fields[3]),
                    int(fields[4]), int(fields[5]), float(fields[6]), int(fields[7]),
                    raw=raw, nodes=tuple(int(value) for value in fields[4:6]),
                )
            else:
                if etype in ("PLATE", "PLANE", "WALL") and len(fields) >= 8:
                    conn = tuple(int(value) for value in fields[4:8])
                elif etype in ("TRUSS", "TENSTRUSS", "CABLE") and len(fields) >= 6:
                    conn = tuple(int(value) for value in fields[4:6])
                else:
                    conn = ()
                self.elements[eid] = Element(
                    eid, etype, int(fields[2]) if len(fields) > 2 else 0,
                    int(fields[3]) if len(fields) > 3 else 0,
                    int(fields[4]) if len(fields) > 4 else 0,
                    int(fields[5]) if len(fields) > 5 else 0,
                    raw=raw, nodes=conn,
                )

        group_section = self._require_section("*GROUP")
        for line in _logical_lines(group_section.body):
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 4 or not parts[0]:
                continue
            name = parts[0]
            self.groups[name] = GroupInfo(
                name, expand_ids(parts[1]), expand_ids(parts[2]),
                parts[3], parts[4:] if len(parts) > 4 else [],
            )

        cons_section = self._require_section("*CONSTRAINT")
        for line in _logical_lines(cons_section.body):
            fields = [x.strip() for x in line.split(",")]
            if len(fields) < 3:
                continue
            self.constraints.append(ConstraintRow(expand_ids(fields[0]), fields[1], fields[2]))

        bndr_section = self.section("*BNDR-GROUP")
        if bndr_section is not None:
            for line in _logical_lines(bndr_section.body):
                fields = [x.strip() for x in line.split(",")]
                if fields and fields[0]:
                    self.boundary_groups.append(
                        BoundaryGroup(fields[0], ", ".join(fields[1:]) if len(fields) > 1 else "")
                    )

        self._parse_stages()

    def _require_section(self, name: str) -> Section:
        section = self.section(name)
        if section is None:
            raise MctError(f"MCT 中缺少 {name} 段")
        return section

    def _parse_stages(self) -> None:
        section = self.section("*STAGE")
        if section is None:
            raise MctError("MCT 中缺少 *STAGE 段")
        keys = ("NAME", "AELEM", "DELEM", "ABNDR", "DBNDR", "ALOAD", "DLOAD")
        prefix: list[str] = []
        stages: list[Stage] = []
        current: Stage | None = None
        last_key: str | None = None
        saw_data = False
        for raw in section.body:
            stripped = raw.strip()
            if not saw_data and not any(stripped.startswith(k + "=") for k in keys):
                prefix.append(raw)
                continue
            if not stripped or stripped.startswith(";"):
                if current is not None and last_key not in (None, "NAME"):
                    current.actions[last_key][-1] += " "
                continue
            found = next((k for k in keys if stripped.startswith(k + "=")), None)
            if found == "NAME":
                name = stripped.split("=", 1)[1].split(",", 1)[0].strip()
                current = Stage(name, raw, {}, [])
                stages.append(current)
                last_key = "NAME"
                saw_data = True
            elif found:
                assert current is not None
                current.actions.setdefault(found, []).append(stripped[len(found) + 1:].strip())
                current.action_order.append(found)
                last_key = found
            elif current is not None and last_key not in (None, "NAME"):
                current.actions[last_key][-1] += ", " + stripped
        self.stage_prefix = prefix
        self.stages = stages

    # ------------------------------------------------------------------
    # Geometry and compatibility helpers
    # ------------------------------------------------------------------
    def node(self, node_id: int) -> Node:
        try:
            return self.nodes[int(node_id)]
        except KeyError as exc:
            raise MctError(f"引用了不存在的节点 {node_id}") from exc

    def beam_ends(self, element_id: int) -> tuple[Node, Node]:
        element = self.elements[int(element_id)]
        if not element.is_beam:
            raise MctError(f"单元 {element_id} 不是梁单元")
        return self.node(element.ni), self.node(element.nj)

    def max_node_id(self) -> int:
        return max(self.nodes) if self.nodes else 0

    def max_element_id(self) -> int:
        return max(self.elements) if self.elements else 0

    def element_is_beam(self, element_id: int) -> bool:
        element = self.elements.get(int(element_id))
        return bool(element and element.is_beam)

    def groups_with_element(self, element_id: int) -> list[GroupInfo]:
        return [group for group in self.groups.values() if element_id in group.elems]

    @staticmethod
    def pair_actions(text: str) -> list[tuple[str, str]]:
        parts = [part.strip() for part in text.split(",") if part.strip()]
        return [(parts[i], parts[i + 1] if i + 1 < len(parts) else "")
                for i in range(0, len(parts) - 1, 2)]

    @staticmethod
    def list_actions(text: str) -> list[str]:
        return [part.strip() for part in text.split(",") if part.strip()]


def read_mct(path: str | Path, *, encoding: str = "gbk") -> MctDocument:
    return MctDocument.read(path, encoding=encoding)
