# -*- coding: utf-8 -*-
"""M4 持久化资料：请求指纹、任务检查点和单任务运行锁。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .contracts import EvalResult
from .exchange import ParsedRequest, read_json, write_json

TASK_CHECKPOINT_SCHEMA = "m4_task_checkpoint_v1"
TASK_LOCK_SCHEMA = "m4_task_lock_v1"
_SAFE_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class TaskLocked(RuntimeError):
    """同一个 task 已经有另一个 A 侧进程在跑。"""


def safe_component(value: str) -> str:
    cleaned = _SAFE_PATH_CHARS.sub("_", str(value)).strip().rstrip(".")
    return cleaned or "case"


def request_fingerprint(request: ParsedRequest) -> str:
    """只对会影响计算结果的请求字段做指纹。"""

    payload = {
        "task_id": request.task_id,
        "project_id": request.project_id,
        "midas_model_version": request.midas_model_version,
        "coordinate_system": request.coordinate_system,
        "launch_direction": list(request.launch_direction),
        "cases": [
            {
                "case_id": case.case_id,
                "generation": case.generation,
                "individual_id": case.individual_id,
                "piers": [
                    {
                        "x": pier.x,
                        "y": pier.y,
                        "section_id": pier.section_id,
                        "pier_type": pier.pier_type,
                        "pier_id": pier.pier_id,
                    }
                    for pier in case.piers
                ],
            }
            for case in request.cases
        ],
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def base_model_fingerprint(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).expanduser().open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil  # type: ignore[import-not-found]
    except ImportError:
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    try:
        return bool(psutil.pid_exists(pid))
    except Exception:  # noqa: BLE001 - 进程探测失败时保守认为还活着
        return True


class TaskLock:
    """用独占锁文件阻止同一个 task 被两个进程同时执行。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._token = ""
        self._held = False

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        token = f"{os.getpid()}-{time.time_ns()}"
        for _ in range(2):
            try:
                descriptor = os.open(
                    self.path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o600,
                )
            except FileExistsError:
                holder = ""
                tid = 0
                try:
                    holder = self.path.read_text(encoding="utf-8").strip()
                    payload = json.loads(holder)
                    if isinstance(payload, dict):
                        tid = int(payload.get("pid") or 0)
                except (OSError, ValueError, TypeError):
                    holder = ""
                if tid and _process_alive(tid):
                    raise TaskLocked(
                        f"任务 {self.path.name} 正在由 PID {tid} 执行，不能并发重跑"
                    )
                try:
                    self.path.unlink()
                except OSError:
                    raise TaskLocked(
                        f"任务锁文件无法清理：{self.path}"
                    )
                continue
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(
                        {
                            "schema": TASK_LOCK_SCHEMA,
                            "pid": os.getpid(),
                            "started_at": time.time(),
                            "token": token,
                        },
                        stream,
                    )
                    stream.flush()
                    os.fsync(stream.fileno())
            except BaseException:
                try:
                    self.path.unlink()
                except OSError:
                    pass
                raise
            self._token = token
            self._held = True
            return
        raise TaskLocked(f"任务锁竞争失败：{self.path}")

    def release(self) -> None:
        if not self._held:
            return
        self._held = False
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(payload, dict) and payload.get("token") == self._token:
            try:
                self.path.unlink()
            except OSError:
                pass

    def __enter__(self) -> "TaskLock":
        self.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


@dataclass
class TaskCheckpoint:
    """任务级结果检查点；每个 case 完成后原子落盘。"""

    path: Path
    task_id: str
    request_fingerprint: str
    base_model_fingerprint: str
    results: dict[str, dict[str, Any]] = field(default_factory=dict)
    _lock: threading.Lock = field(
        default_factory=threading.Lock, init=False, repr=False
    )

    def load(self) -> bool:
        if not self.path.is_file():
            return False
        try:
            payload = read_json(self.path)
        except Exception:  # noqa: BLE001 - 坏检查点当作没有
            return False
        if not isinstance(payload, Mapping):
            return False
        if payload.get("schema") != TASK_CHECKPOINT_SCHEMA:
            return False
        if payload.get("task_id") != self.task_id:
            return False
        if payload.get("request_fingerprint") != self.request_fingerprint:
            return False
        if payload.get("base_model_fingerprint") != self.base_model_fingerprint:
            return False
        raw_results = payload.get("results")
        if not isinstance(raw_results, Mapping):
            return False
        results: dict[str, dict[str, Any]] = {}
        for case_id, raw in raw_results.items():
            if isinstance(case_id, str) and isinstance(raw, Mapping):
                results[case_id] = dict(raw)
        self.results = results
        return True

    def _payload(self) -> dict[str, Any]:
        return {
            "schema": TASK_CHECKPOINT_SCHEMA,
            "task_id": self.task_id,
            "request_fingerprint": self.request_fingerprint,
            "base_model_fingerprint": self.base_model_fingerprint,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "results": self.results,
        }

    def record(self, case_id: str, result: EvalResult) -> None:
        with self._lock:
            self.results[case_id] = result.to_dict()
            write_json(self.path, self._payload())

    def reusable_results(
        self, request: ParsedRequest,
    ) -> dict[str, EvalResult]:
        """返回可以跳过重算的结果：成功或不可恢复的终态失败。"""

        cases = {case.case_id: case for case in request.cases}
        reusable: dict[str, EvalResult] = {}
        for case_id, raw in self.results.items():
            case = cases.get(case_id)
            if case is None:
                continue
            layout_id = request.layout_of(case).layout_id()
            if str(raw.get("layout_id") or "") != layout_id:
                continue
            try:
                result = EvalResult.from_dict(
                    raw, layout_id=layout_id, cached=True
                )
            except Exception:  # noqa: BLE001 - 单条坏记录重算该案
                continue
            if (
                result.ok
                or (
                    not bool(result.diagnostics.get("recoverable"))
                    and result.error_code not in {
                        "RESULT_EXTRACT_FAILED",
                        "LOAD_CASE_MISSING",
                    }
                )
            ):
                reusable[case_id] = result
        return reusable
