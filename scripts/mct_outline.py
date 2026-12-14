#!/usr/bin/env python3
"""打印 MIDAS Civil 文本模型（.mct）的骨架与基线指纹。

纯文本解析，不调用 MIDAS，也不需要安装 MIDAS。
用途是确认协作者拿到的是同一份基准模型。

用法:
    python scripts/mct_outline.py models/tjb/TJB.mct
    python scripts/mct_outline.py models/tjb/TJB.mct --stages
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
NODE_RE = re.compile(rf"^\s*(\d+)\s*,\s*({NUMBER})\s*,\s*({NUMBER})\s*,\s*({NUMBER})\s*$")
ELEM_RE = re.compile(r"^\s*(\d+)\s*,")
STAGE_RE = re.compile(r"^\s*NAME\s*=", re.IGNORECASE)


def read_text(path: Path) -> tuple[str, str]:
    """按 UTF-8 → GBK 顺序尝试解码，返回 (文本, 编码名)。"""
    data = path.read_bytes()
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1"), "latin-1"


def split_sections(text: str) -> list[tuple[str, str, list[str]]]:
    """按 *KEYWORD 切段，返回 [(keyword, 标题行, 数据行), ...]。"""
    sections: list[tuple[str, str, list[str]]] = []
    current: tuple[str, str, list[str]] | None = None
    for line in text.splitlines():
        if line.startswith("*"):
            parts = line[1:].split()
            keyword = parts[0].upper() if parts else ""
            current = (keyword, line.strip(), [])
            sections.append(current)
        elif current is not None:
            current[2].append(line)
    return sections


def first_data_line(lines: list[str]) -> str:
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith(";"):
            return stripped
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="打印 .mct 模型骨架与基线指纹")
    parser.add_argument("mct", type=Path, help="MCT 文本模型路径")
    parser.add_argument("--stages", action="store_true", help="列出全部施工阶段名称")
    args = parser.parse_args()

    if not args.mct.is_file():
        parser.error(f"文件不存在: {args.mct}")

    text, encoding = read_text(args.mct)
    sections = split_sections(text)

    nodes: list[tuple[float, float, float]] = []
    element_count = 0
    stages: list[str] = []
    version = ""
    unit = ""

    for keyword, _header, lines in sections:
        if keyword == "VERSION":
            version = first_data_line(lines)
        elif keyword == "UNIT":
            unit = first_data_line(lines)
        elif keyword == "NODE":
            for line in lines:
                match = NODE_RE.match(line)
                if match:
                    nodes.append((
                        float(match.group(2)),
                        float(match.group(3)),
                        float(match.group(4)),
                    ))
        elif keyword == "ELEMENT":
            for line in lines:
                if ELEM_RE.match(line) and not line.lstrip().startswith(";"):
                    element_count += 1
        elif keyword == "STAGE":
            for line in lines:
                if STAGE_RE.match(line):
                    stages.append(line.split("=", 1)[1].split(",", 1)[0].strip())

    print(f"文件      : {args.mct}")
    print(f"编码      : {encoding}")
    print(f"版本      : {version}")
    print(f"单位      : {unit}")
    print(f"段数      : {len(sections)}")
    print(f"节点数    : {len(nodes)}")
    print(f"单元数    : {element_count}")
    print(f"施工阶段  : {len(stages)}")

    if nodes:
        xs = [node[0] for node in nodes]
        ys = [node[1] for node in nodes]
        zs = [node[2] for node in nodes]
        print(
            f"坐标范围  : X[{min(xs):.2f}, {max(xs):.2f}]  "
            f"Y[{min(ys):.2f}, {max(ys):.2f}]  Z[{min(zs):.2f}, {max(zs):.2f}]"
        )

    if stages:
        if args.stages:
            print("\n施工阶段列表:")
            for index, name in enumerate(stages, 1):
                print(f"  {index:>2}. {name}")
        else:
            print(f"阶段示例  : {', '.join(stages[:5])} ... {', '.join(stages[-3:])}"
                  "（--stages 查看全部）")

    print("\n段骨架:")
    for _keyword, header, _lines in sections:
        print(f"  {header}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
