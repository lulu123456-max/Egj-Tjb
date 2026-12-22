#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M3 自检/执行入口：通过 MIDAS API 重建模型并生成拼装/拆导梁阶段。

默认只读：打开基础 .mcb 并生成重建计划，不写入 MIDAS、不保存。
加 --apply 才会真正修改当前 MIDAS 模型；加 --output 可把结果另存为 .mcb。
墩位必须明确来源：--request 用 B 的真实方案，--demo 才用 M2 自检演示墩位。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import Pier  # noqa: E402
from src.midas_opt.exchange import parse_analysis_request  # noqa: E402
from src.midas_opt.launch_geometry import (  # noqa: E402
    LaunchModelError,
    ModelLaunchProfile,
)
from src.midas_opt.launch_mapi_rebuild import (  # noqa: E402
    rebuild_launch_model_via_api,
)
from src.midas_opt.mapi_client import ClientAbsent, MapiClient, MapiError  # noqa: E402
from src.midas_opt.config import load_config  # noqa: E402
from src.midas_opt.mapi_model import HttpMapiGateway, MapiModelError  # noqa: E402


def demo_piers() -> tuple[Pier, ...]:
    piers: list[Pier] = []
    for x in (20, 60, 100, 140, 190, 250, 300, 350):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    for x in (200, 240):
        for y in (-15.8, 15.8):
            piers.append(Pier(x=x, y=y))
    return tuple(piers)


def _load_piers(path: Path, case_id: str | None) -> tuple[tuple[Pier, ...], str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return (
            tuple(
                Pier(x=float(item["x"]), y=float(item["y"]))
                for item in data
            ),
            path.name,
        )
    request = parse_analysis_request(data)
    cases = list(request.cases)
    if not cases:
        raise SystemExit("请求文件中没有 cases")
    if case_id:
        cases = [case for case in cases if case.case_id == case_id]
        if not cases:
            raise SystemExit(f"找不到 case_id={case_id!r}")
    if len(cases) > 1:
        available = ", ".join(case.case_id for case in cases[:5])
        raise SystemExit(
            f"请求文件包含多个方案，请用 --case-id 指定；例如：{available}"
        )
    selected = cases[0]
    return tuple(selected.piers), selected.case_id


def _require_connected_model(client: MapiClient) -> None:
    try:
        client.get_db("STAG")
    except ClientAbsent as exc:
        raise SystemExit(
            "MAPI 未连上：请先在 MIDAS Civil NX 里打开一个模型文件"
            "（不能停在开始页），再到 Apps > Connect 连接。\n"
            f"原始错误：{exc}"
        ) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M3 MIDAS API 模型重建")
    parser.add_argument(
        "--model",
        default=str(ROOT / "models" / "tjb_simplify" / "TJB_S35_beams.mcb"),
        help="基础 .mcb（不是 .mct）",
    )
    parser.add_argument("--request", help="AnalysisRequest JSON（按 B 的真实方案）")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="明确使用 M2 自检演示墩位，而不是 B 请求",
    )
    parser.add_argument("--case-id", help="从请求中选择一个 case_id")
    parser.add_argument("--profile", help="可选 launch_profile.json")
    parser.add_argument("--launch-direction", nargs=2, type=float,
                        default=(1.0, 0.0), metavar=("X", "Y"))
    parser.add_argument("--apply", action="store_true",
                        help="真正写入 MIDAS；默认只读预检")
    parser.add_argument("--output", help="通过 API 另存的 .mcb 路径")
    args = parser.parse_args(argv)
    if args.output and not args.apply:
        parser.error("--output 需要与 --apply 一起使用")
    if args.demo and args.request:
        parser.error("--demo 和 --request 只能指定一个")
    if not args.demo and not args.request:
        parser.error("请用 --request 指定 B 的方案，或用 --demo 跑自检演示")
    if args.case_id and not args.request:
        parser.error("--case-id 只能与 --request 一起使用")

    base = Path(args.model)
    if args.apply and args.output:
        Path(args.output).expanduser().resolve().parent.mkdir(
            parents=True, exist_ok=True
        )
    if args.request:
        piers, selected_case = _load_piers(Path(args.request), args.case_id)
        pier_source = f"request={args.request} case_id={selected_case}"
    else:
        piers = demo_piers()
        pier_source = "M2 demo"
    profile = ModelLaunchProfile.load(base, args.profile)
    client = MapiClient(load_config())
    _require_connected_model(client)
    gateway = HttpMapiGateway(client)
    try:
        result = rebuild_launch_model_via_api(
            gateway,
            base,
            piers,
            profile=profile,
            launch_direction=args.launch_direction,
            output_model=args.output if args.apply else None,
            dry_run=not args.apply,
        )
    except (LaunchModelError, MapiModelError, MapiError) as exc:
        code = getattr(exc, "code", "")
        prefix = f"[{code}] " if code else ""
        raise SystemExit(prefix + str(exc)) from exc
    print(f"base={result.base_model}")
    print(f"piers={len(piers)} source={pier_source}")
    print(f"base stages={result.planning.model_stage_count}")
    print(f"M2 launch stages={len(result.planning.stages)}")
    print(f"model stages={len(result.stage_names)}")
    print("stage names:")
    for name in result.stage_names:
        print("  " + name)
    print(f"support states={len(result.support_states)}")
    print(f"new nodes={len(result.new_node_ids)} new elements={len(result.new_element_ids)} "
          f"split elements={len(result.split_elements)}")
    print(f"removed temporary support groups={len(result.removed_support_groups)}")
    if result.output_model:
        print(f"saved and stage/boundary read-back verified={result.output_model}")
    elif args.apply:
        print("模型已写入当前 MIDAS 会话，未另存 .mcb")
    else:
        print("只读预检：未修改 MIDAS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
