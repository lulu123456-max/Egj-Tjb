#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""性能探测离线自检：快速估算、增量并发、轮数、清理、取消和推荐值取用。

不启动真实 MIDAS：
    D:\\python\\python.exe scripts\\check_performance_probe.py
"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from midas_opt.performance_probe import (  # noqa: E402
    load_latest_probe_result,
    recommended_workers_from_latest,
    run_performance_probe,
    run_quick_probe,
)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"  [OK] {message}")


class _OKMonitor:
    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def summary(self) -> dict:
        return {
            "samples": 1,
            "cpu_percent_peak": 25.0,
            "memory_percent_peak": 40.0,
            "memory_available_mb_min": 8000.0,
        }


class _Env:
    def __init__(self, fail_launch_at: int | None = None,
                 cancel_on_instance: int | None = None) -> None:
        self.fail_launch_at = fail_launch_at
        self.cancel_on_instance = cancel_on_instance
        self.cancel_event = threading.Event()
        self.sessions = []
        self.launch_count = 0
        self.shutdown_count = 0
        self.solve_calls = 0
        self.solve_paths: list[Path] = []

    def session_factory(self):
        env = self

        class Session:
            def __init__(self) -> None:
                self.pid = 3000 + len(env.sessions)
                env.sessions.append(self)

            def launch_dedicated(self, timeout_s: float = 90.0):
                env.launch_count += 1
                if env.fail_launch_at == env.launch_count:
                    raise RuntimeError("license busy")
                return {"instance": env.launch_count}

            def shutdown(self) -> None:
                env.shutdown_count += 1

        return Session()

    def solve(self, config, model_path: Path, timeout_s: float) -> None:
        self.solve_calls += 1
        self.solve_paths.append(Path(model_path))
        if self.cancel_on_instance == int(config["instance"]):
            self.cancel_event.set()
        time.sleep(0.005)

    def list_processes(self):
        return [{"pid": 77, "name": "CVLw.exe"}]


def _run(env: _Env, base: Path, output_dir: Path, **kwargs):
    return run_performance_probe(
        base,
        output_dir=output_dir,
        run_dir=output_dir / "run",
        session_factory=env.session_factory,
        solver=env.solve,
        process_lister=env.list_processes,
        resource_monitor_factory=_OKMonitor,
        cancel_event=env.cancel_event,
        **kwargs,
    )


def main() -> int:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        base = root / "probe.mcb"
        base.write_bytes(b"base model")

        print("[0] 快速硬件估算（不启动 MIDAS）")
        quick = run_quick_probe(
            base, max_workers=4, output_dir=root / "out_quick"
        )
        _check(quick["mode"] == "quick", "结果标记为快速估算")
        _check(quick["recommended_workers"] >= 1, "给出至少 1 个 worker")
        _check(quick["max_stable_n"] is None, "快速模式不冒充实测最大并发")
        _check(
            quick["metrics"]["cpu_physical_cores"] >= 1
            and quick["metrics"]["memory_total_gb"] is not None,
            "记录 CPU/内存指标",
        )
        _check(quick["levels"] == [], "快速模式没有启动并发实例")

        print("[1] 增量启动到第 3 个失败，每层 1 轮")
        env = _Env(fail_launch_at=3)
        result = _run(env, base, root / "out1", max_workers=3)
        _check(result["status"] == "completed", "整批结束状态 completed")
        _check(result["max_stable_n"] == 2, "最大稳定并发为 2")
        _check(result["recommended_workers"] == 2, "推荐 worker=2")
        _check(result["levels"][-1]["errors"][0]["kind"] == "license",
               "记录许可错误")
        _check(env.shutdown_count == 3, "启动过的 3 个实例都已关闭")
        _check(result["cleanup"]["leftover_owned_pids"] == [],
               "没有本批实例残留")
        _check(len(set(env.solve_paths)) == 2, "每个实例使用独立模型副本")
        _check(base.read_bytes() == b"base model", "探测模型原文件未被改写")
        _check(result["levels"][0]["resources"]["cpu_percent_peak"] == 25.0,
               "记录 CPU/内存")
        _check(result["existing_midas_before"] == [{"pid": 77, "name": "CVLw.exe"}],
               "报告已有 MIDAS，不关闭它")
        _check(recommended_workers_from_latest(root / "out1") == 2,
               "推荐值可被 #39 直接读取")
        _check(load_latest_probe_result(root / "out1") is not None,
               "最新结果文件可手动刷新")

        print("[2] 每层 2 轮")
        env2 = _Env()
        result2 = _run(env2, base, root / "out_rounds", max_workers=2, rounds=2)
        _check(result2["max_stable_n"] == 2, "2 轮全部成功时最大稳定并发为 2")
        _check(env2.solve_calls == 6, "1 个层级 2 轮 + 2 个层级 2 轮 = 6 次求解")
        _check(all(level["rounds_completed"] == 2 for level in result2["levels"]),
               "每层记录完成轮数")

        print("[3] 取消后停止并清理")
        env3 = _Env(cancel_on_instance=2)
        result3 = _run(env3, base, root / "out_cancel", max_workers=3)
        _check(result3["status"] == "cancelled", "状态为 cancelled")
        _check(result3["max_stable_n"] == 1, "取消前稳定并发为 1")
        _check(result3["levels"][-1]["status"] == "cancelled", "记录取消的层级")
        _check(env3.shutdown_count >= 2, "取消后本批实例全部清理")

        print("[4] 探测模型校验")
        bad = root / "bad.mct"
        bad.write_bytes(b"not mcb")
        try:
            _run(_Env(), bad, root / "out3")
        except ValueError:
            print("  [OK] 非 .mcb 模型被拒绝")
        else:
            raise AssertionError("非 .mcb 模型应被拒绝")

    print("性能探测离线自检通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
