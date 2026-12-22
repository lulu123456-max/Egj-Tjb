#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FP 自检：多 MIDAS 实例并行 M4 的分发、重试、汇总和实例清理。

离线运行，不启动 MIDAS：
    D:\\python\\python.exe scripts\\check_parallel_m4.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from midas_opt import launch_parallel  # noqa: E402
from midas_opt.config import MapiConfig  # noqa: E402
from midas_opt.contracts import (  # noqa: E402
    REQUIRED_METRICS,
    EvalResult,
    MetricValue,
    Status,
)
from midas_opt.exchange import (  # noqa: E402
    build_analysis_request,
    parse_analysis_request,
    progress_filename,
    response_filename,
)
from midas_opt.launch_parallel import (  # noqa: E402
    launch_dedicated_evaluators,
    run_parallel_analysis_request,
)


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  [OK] " + message)


def _request(case_ids: tuple[str, ...]):
    return parse_analysis_request(build_analysis_request(
        "TASK-PARALLEL-SELFCHECK",
        "PROJECT-PARALLEL-SELFCHECK",
        [{"case_id": case_id, "piers": [
            {"x": 0.0, "y": -15.8}, {"x": 20.0, "y": 15.8},
        ]} for case_id in case_ids],
    ))


class FakeEvaluator:
    def __init__(self, *, fail_once=(), barrier=None):
        self.fail_once = set(fail_once)
        self.barrier = barrier
        self.wait = False
        self.seen: list[str] = []
        self.lock = threading.Lock()

    def evaluate_case(self, request, case):
        with self.lock:
            self.seen.append(case.case_id)
            if case.case_id in self.fail_once:
                self.fail_once.remove(case.case_id)
                raise RuntimeError("transient " + case.case_id)
        time.sleep(0.01)
        if self.barrier is not None and not self.wait:
            self.wait = True
            self.barrier.wait(timeout=5)
        return EvalResult(
            layout_id=request.layout_of(case).layout_id(),
            status=Status.OK,
            metrics={
                key: MetricValue(10.0, 1, "E1") for key in REQUIRED_METRICS
            },
            elapsed_s=0.01,
            stage_count=3,
            model_rebuild_success=True,
            solver="MIDAS Civil NX",
        )


class FakeSession:
    def __init__(self):
        self.launch_calls = 0
        self.shutdown_calls = 0

    def launch_dedicated(self):
        self.launch_calls += 1
        return MapiConfig(key="fake-key")

    def shutdown(self):
        self.shutdown_calls += 1


def check_parallel_dispatch() -> None:
    print("[1] 并行分发与结果汇总")
    request = _request(("C1", "C2", "C3", "C4", "C5", "C6"))
    barrier = threading.Barrier(2)
    evaluators = (
        FakeEvaluator(barrier=barrier),
        FakeEvaluator(barrier=barrier),
    )
    with tempfile.TemporaryDirectory() as tmp:
        outcome = run_parallel_analysis_request(
            request, evaluators, exchange_dir=tmp
        )
        raw = json.loads(
            (Path(tmp) / response_filename(request.task_id)).read_text(
                encoding="utf-8"
            )
        )
        progress = json.loads(
            (Path(tmp) / progress_filename(request.task_id)).read_text(
                encoding="utf-8"
            )
        )
    _check(len(outcome.results) == 6, "六个 case 全部返回")
    _check(
        [item["case_id"] for item in raw["results"]]
        == [f"C{i}" for i in range(1, 7)],
        "最终响应按 case_id 完整输出且无重复",
    )
    _check(
        [item["status"] for item in progress["cases"]] == ["success"] * 6,
        "进度边车六个 case 全部完成",
    )
    _check(all(evaluator.seen for evaluator in evaluators), "两个 worker 都参与处理")
    _check(
        sorted(cid for evaluator in evaluators for cid in evaluator.seen)
        == [f"C{i}" for i in range(1, 7)],
        "case 不重不漏",
    )


def check_retry_and_case_failure() -> None:
    print("[2] 单案异常重试与失败隔离")
    request = _request(("C1", "C2"))
    evaluator = FakeEvaluator(fail_once={"C1"})
    with tempfile.TemporaryDirectory() as tmp:
        outcome = run_parallel_analysis_request(
            request, (evaluator,), exchange_dir=tmp, case_attempts=2
        )
    _check(evaluator.seen.count("C1") == 2, "异常 case 重试一次")
    _check(outcome.results["C1"].ok, "重试成功后正常回填")
    _check(evaluator.seen.count("C2") == 1, "其他 case 没有被重复执行")


def check_worker_cleanup() -> None:
    print("[3] 专用实例启动与清理")
    sessions: list[FakeSession] = []

    class Factory:
        def __call__(self):
            session = FakeSession()
            sessions.append(session)
            return session

    fake_evaluator = Mock()
    fake_evaluator.preflight = Mock()
    with patch.object(
        launch_parallel, "_new_evaluator", return_value=fake_evaluator
    ), patch.object(launch_parallel.time, "sleep"):
        workers = launch_dedicated_evaluators(
            2, "offline.mcb", profile=object(),
            run_dir=tempfile.gettempdir(), session_factory=Factory(),
        )
    _check(len(workers.evaluators) == 2, "启动两个独立 worker")
    _check(len(sessions) == 2, "两个 worker 各有一个独立会话")
    workers.close()
    _check(
        [session.shutdown_calls for session in sessions] == [1, 1],
        "批处理结束只关闭本批两个实例",
    )


def main() -> int:
    check_parallel_dispatch()
    check_retry_and_case_failure()
    check_worker_cleanup()
    print("并行 M4 离线自检通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
