# -*- coding: utf-8 -*-
"""M4 任务检查点、指纹和运行锁的离线测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.midas_opt.contracts import (  # noqa: E402
    REQUIRED_METRICS,
    EvalResult,
    MetricValue,
    Status,
)
from src.midas_opt.exchange import (  # noqa: E402
    build_analysis_request,
    parse_analysis_request,
)
from src.midas_opt.launch_state import (  # noqa: E402
    TaskCheckpoint,
    TaskLock,
    TaskLocked,
    base_model_fingerprint,
    request_fingerprint,
)


def _request():
    return parse_analysis_request(build_analysis_request(
        "TASK-STATE",
        "PROJECT-STATE",
        [
            {
                "case_id": case_id,
                "piers": [{"x": 0.0, "y": -15.8}],
            }
            for case_id in ("C1", "C2", "C3", "C4")
        ],
    ))


def _ok_result(request, case) -> EvalResult:
    return EvalResult(
        layout_id=request.layout_of(case).layout_id(),
        status=Status.OK,
        metrics={
            key: MetricValue(
                value=10.0, critical_stage=1, critical_section="E1"
            )
            for key in REQUIRED_METRICS
        },
        elapsed_s=1.0,
        stage_count=3,
        model_rebuild_success=True,
        solver="MIDAS Civil NX",
    )


class TestTaskCheckpoint(unittest.TestCase):
    def test_records_and_restores_reusable_results_only(self) -> None:
        request = _request()
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "base.mcb"
            base.write_bytes(b"base model")
            path = Path(directory) / "TASK-STATE.json"
            fingerprint = request_fingerprint(request)
            base_fp = base_model_fingerprint(base)
            checkpoint = TaskCheckpoint(
                path=path,
                task_id=request.task_id,
                request_fingerprint=fingerprint,
                base_model_fingerprint=base_fp,
            )
            checkpoint.record("C1", _ok_result(request, request.cases[0]))
            checkpoint.record(
                "C2",
                EvalResult.failed(
                    request.layout_of(request.cases[1]).layout_id(),
                    Status.INVALID_GEOMETRY,
                    error_code="INVALID_COORDINATE",
                    reason="越界",
                    recoverable=False,
                ),
            )
            checkpoint.record(
                "C3",
                EvalResult.failed(
                    request.layout_of(request.cases[2]).layout_id(),
                    Status.FEA_FAILED,
                    error_code="RESULT_EXTRACT_FAILED",
                    reason="取数断线",
                    recoverable=True,
                ),
            )
            checkpoint.record(
                "C4",
                EvalResult.failed(
                    request.layout_of(request.cases[3]).layout_id(),
                    Status.FEA_FAILED,
                    error_code="RESULT_EXTRACT_FAILED",
                    reason="结果文件缺失",
                    recoverable=False,
                ),
            )

            restored = TaskCheckpoint(
                path=path,
                task_id=request.task_id,
                request_fingerprint=fingerprint,
                base_model_fingerprint=base_fp,
            )
            self.assertTrue(restored.load())
            reusable = restored.reusable_results(request)

        self.assertEqual(set(reusable), {"C1", "C2"})
        self.assertTrue(reusable["C1"].ok)
        self.assertEqual(reusable["C2"].error_code, "INVALID_COORDINATE")

    def test_rejects_checkpoint_with_other_request_or_base(self) -> None:
        request = _request()
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / "base.mcb"
            base.write_bytes(b"base model")
            path = Path(directory) / "TASK-STATE.json"
            checkpoint = TaskCheckpoint(
                path=path,
                task_id=request.task_id,
                request_fingerprint=request_fingerprint(request),
                base_model_fingerprint=base_model_fingerprint(base),
            )
            checkpoint.record("C1", _ok_result(request, request.cases[0]))

            other = TaskCheckpoint(
                path=path,
                task_id=request.task_id,
                request_fingerprint="other-request",
                base_model_fingerprint=checkpoint.base_model_fingerprint,
            )
            self.assertFalse(other.load())
            other_base = TaskCheckpoint(
                path=path,
                task_id=request.task_id,
                request_fingerprint=checkpoint.request_fingerprint,
                base_model_fingerprint="other-base",
            )
            self.assertFalse(other_base.load())

    def test_lock_blocks_second_owner_and_releases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "task.lock"
            first = TaskLock(path)
            first.acquire()
            try:
                with self.assertRaises(TaskLocked):
                    TaskLock(path).acquire()
            finally:
                first.release()
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
