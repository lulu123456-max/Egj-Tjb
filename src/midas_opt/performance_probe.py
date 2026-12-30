# -*- coding: utf-8 -*-
"""探测本机可稳定并行的 MIDAS 实例数，并给出 #39 的推荐 worker 数。

从 1 个专用实例开始，逐个增加；每个并发层级让当前全部实例并发做
``rounds`` 轮轻量求解。每个实例只打开探测模型副本并调用一次
``/doc/Anal``，不做 M3 重建，也不跑完整 50 案。

探测只管理本模块自己启动的 ``MidasSession``，不会关闭或复用用户已有
的 MIDAS 窗口；已有实例会在结果里单独报告。
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from ._runtime import runtime_paths
from .mapi_client import MapiClient
from .midas_session import MidasSession

PROJECT_ROOT = runtime_paths.data_dir()
DEFAULT_PROBE_DIR = PROJECT_ROOT / "runs" / "probe"
DEFAULT_MODEL_PATH = (runtime_paths.models_dir() / "tjb_simplify"
                      / "TJB_S35_beams.mcb")
LATEST_RESULT_NAME = "performance_probe_latest.json"
RESULT_SCHEMA = "performance_probe_v1"

DEFAULT_MAX_WORKERS = 4
MAX_WORKERS_LIMIT = 16
DEFAULT_ROUNDS = 1
MAX_ROUNDS = 5
DEFAULT_LAUNCH_TIMEOUT_S = 90.0
DEFAULT_SOLVE_TIMEOUT_S = 900.0
RESOURCE_INTERVAL_S = 0.5
QUICK_CPU_CORES_PER_WORKER = 2
QUICK_MEMORY_GB_PER_WORKER = 6.0
MIDAS_PROCESS_NAMES = {"cvlw.exe", "cvl.exe", "cvlwnx.exe"}

_AUTO_PROBE_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_AUTO_PROBE_CACHE_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now().astimezone()


def _pct(value: float | None) -> float | None:
    if value is None:
        return None
    return round(float(value), 2)


def _psutil():
    try:
        import psutil  # type: ignore[import-not-found]
    except ImportError:
        return None
    return psutil


def _system_facts() -> dict[str, Any]:
    memory_total_mb: float | None = None
    psutil = _psutil()
    if psutil is not None:
        try:
            memory_total_mb = round(psutil.virtual_memory().total / (1024 * 1024), 1)
        except Exception:  # noqa: BLE001
            memory_total_mb = None
    return {"cpu_count": os.cpu_count(), "memory_total_mb": memory_total_mb}


def sample_resources() -> dict[str, Any]:
    """读取一次系统 CPU/内存；缺少 psutil 或读取失败时给 None。"""
    psutil = _psutil()
    if psutil is None:
        return {
            "cpu_percent": None,
            "memory_percent": None,
            "memory_available_mb": None,
        }
    try:
        vm = psutil.virtual_memory()
        return {
            "cpu_percent": _pct(psutil.cpu_percent(interval=None)),
            "memory_percent": _pct(vm.percent),
            "memory_available_mb": round(vm.available / (1024 * 1024), 1),
        }
    except Exception:  # noqa: BLE001
        return {
            "cpu_percent": None,
            "memory_percent": None,
            "memory_available_mb": None,
        }


class SystemResourceMonitor:
    """在一次并发求解期间后台采样，记录 CPU/内存峰值。"""

    def __init__(self, interval_s: float = RESOURCE_INTERVAL_S) -> None:
        self.interval_s = max(0.1, float(interval_s))
        self._samples: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _add_sample(self) -> None:
        sample = sample_resources()
        with self._lock:
            self._samples.append(sample)

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            self._add_sample()

    def start(self) -> None:
        self._samples = []
        self._stop.clear()
        self._add_sample()
        self._thread = threading.Thread(
            target=self._loop, name="performance-probe-resources", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        self._add_sample()

    def summary(self) -> dict[str, Any]:
        with self._lock:
            samples = list(self._samples)
        cpu = [
            float(item["cpu_percent"])
            for item in samples
            if isinstance(item.get("cpu_percent"), (int, float))
        ]
        mem = [
            float(item["memory_percent"])
            for item in samples
            if isinstance(item.get("memory_percent"), (int, float))
        ]
        available = [
            float(item["memory_available_mb"])
            for item in samples
            if isinstance(item.get("memory_available_mb"), (int, float))
        ]
        return {
            "samples": len(samples),
            "cpu_percent_peak": round(max(cpu), 2) if cpu else None,
            "memory_percent_peak": round(max(mem), 2) if mem else None,
            "memory_available_mb_min": round(min(available), 1) if available else None,
        }


def detect_midas_processes() -> list[dict[str, Any]]:
    """返回当前已有的 MIDAS 窗口进程，仅用于报告，不触碰它们。"""
    psutil = _psutil()
    if psutil is None:
        return []
    found: list[dict[str, Any]] = []
    try:
        for process in psutil.process_iter(["pid", "name"]):
            info = process.info
            name = str(info.get("name") or "")
            if name.lower() not in MIDAS_PROCESS_NAMES:
                continue
            found.append({"pid": int(info.get("pid", 0)), "name": name})
    except Exception:  # noqa: BLE001
        return found
    return sorted(found, key=lambda item: item["pid"])


def _error_kind(exc: BaseException) -> str:
    text = str(exc).lower()
    if "license" in text or "许可" in text:
        return "license"
    if "permission" in text or "权限" in text or "access is denied" in text:
        return "permission"
    if "login" in text or "登录" in text:
        return "login"
    if "timeout" in text or "timed out" in text or "超时" in text:
        return "timeout"
    if "client does not exist" in text or "client absent" in text:
        return "client_absent"
    return "other"


def _error_record(
    exc: BaseException, phase: str, instance: int | None = None,
) -> dict[str, Any]:
    return {
        "phase": phase,
        "instance": instance,
        "kind": _error_kind(exc),
        "type": type(exc).__name__,
        "message": str(exc)[:1000],
    }


def _solve_with_mapi(config: Any, model_path: Path, timeout_s: float) -> None:
    client = MapiClient(config)
    client.open_model(str(Path(model_path).resolve()))
    client.analyse(timeout=timeout_s)


def _solve_one(
    solver: Callable[[Any, Path, float], Any],
    worker: Mapping[str, Any],
    timeout_s: float,
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        solver(worker["config"], worker["model_path"], timeout_s)
        ok = True
        error = None
    except Exception as exc:  # noqa: BLE001
        ok = False
        error = _error_record(exc, "solve", int(worker["instance"]))
    return {
        "instance": int(worker["instance"]),
        "ok": ok,
        "elapsed_s": round(time.perf_counter() - started, 3),
        "error": error,
    }


def _run_solve_round(
    active: list[dict[str, Any]],
    solver: Callable[[Any, Path, float], Any],
    timeout_s: float,
) -> tuple[list[dict[str, Any]], float]:
    started = time.perf_counter()
    by_instance: dict[int, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=len(active)) as pool:
        future_map = {
            pool.submit(_solve_one, solver, worker, timeout_s): worker
            for worker in active
        }
        for future in as_completed(future_map):
            item = future.result()
            by_instance[int(item["instance"])] = item
    ordered = [
        by_instance[worker["instance"]] for worker in active
        if worker["instance"] in by_instance
    ]
    return ordered, time.perf_counter() - started


def _shutdown_session(session: Any) -> BaseException | None:
    try:
        session.shutdown()
        return None
    except Exception as exc:  # noqa: BLE001
        return exc


def _existing_snapshot(
    process_lister: Callable[[], list[dict[str, Any]]],
    errors: list[dict[str, Any]],
    phase: str,
) -> list[dict[str, Any]]:
    try:
        return list(process_lister())
    except Exception as exc:  # noqa: BLE001
        errors.append(_error_record(exc, phase))
        return []


def _mtime_ns(path: str | Path) -> int:
    try:
        return int(Path(path).stat().st_mtime_ns)
    except OSError:
        return 0


def _load_probe_file(path: str | Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _result_matches_model(result: Mapping[str, Any], model: Path) -> bool:
    raw = result.get("model_path")
    if not raw:
        return False
    try:
        return Path(str(raw)).expanduser().resolve() == model
    except OSError:
        return False


def _quick_system_metrics() -> dict[str, Any]:
    """只读硬件指标，不启动 MIDAS。"""
    logical_default = os.cpu_count() or 1
    physical = logical_default
    logical = logical_default
    cpu_percent: float | None = None
    memory_total_gb: float | None = None
    memory_available_gb: float | None = None
    memory_percent: float | None = None
    psutil = _psutil()
    if psutil is not None:
        try:
            physical = int(psutil.cpu_count(logical=False) or logical_default)
            logical = int(psutil.cpu_count(logical=True) or physical)
            vm = psutil.virtual_memory()
            memory_total_gb = round(vm.total / (1024 ** 3), 2)
            memory_available_gb = round(vm.available / (1024 ** 3), 2)
            memory_percent = _pct(vm.percent)
            cpu_percent = _pct(psutil.cpu_percent(interval=0.2))
        except Exception:  # noqa: BLE001 - 快速估算失败时降级为 CPU 核数
            pass
    return {
        "cpu_physical_cores": physical,
        "cpu_logical_cores": logical,
        "cpu_percent": cpu_percent,
        "memory_total_gb": memory_total_gb,
        "memory_available_gb": memory_available_gb,
        "memory_percent": memory_percent,
    }


def run_quick_probe(
    model_path: str | Path = DEFAULT_MODEL_PATH,
    *,
    max_workers: int = DEFAULT_MAX_WORKERS,
    reserve_workers: int = 0,
    output_dir: str | Path = DEFAULT_PROBE_DIR,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """秒级 CPU/内存估算，不启动或分析 MIDAS。

    这是自动 M4 的默认模式；它给出推荐 worker 数，不是实测最大稳定
    并发。需要真实逐级测试时显式使用 ``run_performance_probe``。
    """
    if isinstance(max_workers, bool) or not isinstance(max_workers, int):
        raise ValueError("max_workers 必须是整数")
    if not 1 <= max_workers <= MAX_WORKERS_LIMIT:
        raise ValueError(f"max_workers 必须在 1 到 {MAX_WORKERS_LIMIT} 之间")
    if reserve_workers < 0:
        raise ValueError("reserve_workers 不能为负数")

    started = time.perf_counter()
    created_at = _now()
    stamp = created_at.strftime("%Y%m%d-%H%M%S")
    out_dir = Path(output_dir).expanduser().resolve()
    errors: list[dict[str, Any]] = []
    existing = _existing_snapshot(
        detect_midas_processes, errors, "list_existing_quick"
    )
    metrics = _quick_system_metrics()
    metrics["existing_midas_count"] = len(existing)
    cpu_cap = max(1, int(metrics["cpu_physical_cores"]) // QUICK_CPU_CORES_PER_WORKER)
    available_gb = metrics.get("memory_available_gb")
    if isinstance(available_gb, (int, float)):
        memory_cap = max(1, int(float(available_gb) // QUICK_MEMORY_GB_PER_WORKER))
    else:
        memory_cap = max_workers
    estimated = max(1, min(max_workers, cpu_cap, memory_cap))
    recommended = max(1, estimated - reserve_workers)
    finished_at = _now()
    result: dict[str, Any] = {
        "schema": RESULT_SCHEMA,
        "mode": "quick",
        "task_id": f"PROBE-QUICK-{stamp}",
        "created_at": created_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "status": "completed",
        "model_path": str(Path(model_path).expanduser().resolve()),
        "max_workers_requested": max_workers,
        "reserve_workers": reserve_workers,
        "max_stable_n": None,
        "recommended_workers": recommended,
        "source": "cpu_memory_metrics",
        "metrics": metrics,
        "recommendation": {
            "basis": (
                f"物理核/{QUICK_CPU_CORES_PER_WORKER}、"
                f"可用内存/{QUICK_MEMORY_GB_PER_WORKER:g}GB，取较小值并受最大并发限制"
            ),
            "cpu_cap": cpu_cap,
            "memory_cap": memory_cap,
            "max_workers_cap": max_workers,
            "reserve_workers": reserve_workers,
        },
        "existing_midas_before": existing,
        "existing_midas_after": existing,
        "levels": [],
        "cancelled": False,
        "errors": errors,
        "cleanup": {
            "instances_started": 0,
            "shutdown_errors": [],
            "leftover_owned_pids": [],
        },
        "launch_times_s": [],
        "duration_s": round(time.perf_counter() - started, 3),
    }
    emit = progress or (lambda _message: None)
    emit(
        f"快速估算：物理核 {metrics['cpu_physical_cores']}，"
        f"可用内存 {metrics.get('memory_available_gb')}GB，"
        f"已有 MIDAS {len(existing)} 个；推荐 {recommended} 个 worker"
    )
    dated = out_dir / f"performance_probe_{stamp}.json"
    latest = out_dir / LATEST_RESULT_NAME
    result["result_path"] = str(dated)
    result["latest_path"] = str(latest)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(result, ensure_ascii=False, indent=2)
        dated.write_text(payload, encoding="utf-8")
        latest.write_text(payload, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        errors.append(_error_record(exc, "write_result"))
    return result


def load_latest_probe_result(
    output_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    directory = Path(output_dir) if output_dir else DEFAULT_PROBE_DIR
    try:
        payload = json.loads(
            (directory / LATEST_RESULT_NAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def recommended_workers_from_latest(
    output_dir: str | Path | None = None,
) -> int:
    """读取最近一次探测的推荐值；自动 M4 路径会现场探测，本函数供手动复用。"""
    result = load_latest_probe_result(output_dir)
    if result is None:
        raise ValueError(
            "没有找到性能探测结果；请先运行 scripts/run_performance_probe.py"
        )
    value = result.get("recommended_workers")
    if not isinstance(value, (int, float)) or int(value) < 1:
        raise ValueError("最新性能探测结果没有可用的推荐 worker 数")
    return int(value)


def probe_workers_for_run(
    model_path: str | Path = DEFAULT_MODEL_PATH,
    *,
    max_workers: int = DEFAULT_MAX_WORKERS,
    rounds: int = DEFAULT_ROUNDS,
    reserve_workers: int = 0,
    progress: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> int:
    """M4 自动执行前的快速性能估算；返回可直接使用的 worker 数。

    默认只读取 CPU/内存指标，不启动 MIDAS；需要实际测量时在独立窗口
    或 CLI 手动选择深度探测。

    同一个 Python 进程里，首次自动调用会真正探测；之后相同模型和探测
    参数直接复用结果。若用户手动刷新了更新的探测结果，下一次自动调用
    会采用更新后的推荐值。遗传算法多次调用 M4 时不会反复估算。
    """
    model = Path(model_path).expanduser().resolve()
    try:
        model_stat = model.stat()
    except OSError:
        model_identity = None
    else:
        model_identity = (str(model), model_stat.st_mtime_ns, model_stat.st_size)
    cache_key = (
        (model_identity, int(max_workers), int(rounds), int(reserve_workers))
        if model_identity is not None else None
    )
    if cache_key is not None:
        with _AUTO_PROBE_CACHE_LOCK:
            cached = _AUTO_PROBE_CACHE.get(cache_key)
            cached = dict(cached) if cached is not None else None
        if cached is not None:
            latest_path = Path(cached.get("latest_path") or "")
            latest_mtime = _mtime_ns(latest_path)
            if latest_mtime > int(cached.get("latest_mtime_ns") or 0):
                latest = _load_probe_file(latest_path)
                if latest is not None and _result_matches_model(latest, model):
                    value = latest.get("recommended_workers")
                    if isinstance(value, (int, float)) and int(value) >= 1:
                        workers = int(value)
                        cached["workers"] = workers
                        cached["latest_mtime_ns"] = latest_mtime
                        with _AUTO_PROBE_CACHE_LOCK:
                            _AUTO_PROBE_CACHE[cache_key] = cached
                        if progress is not None:
                            progress(
                                f"检测到更新的性能探测结果，采用推荐 {workers} 个 worker"
                            )
                        return workers
            if progress is not None:
                progress(
                    f"复用本程序已估算的推荐 worker：{cached.get('workers')}"
                )
            return int(cached["workers"])

    result = run_quick_probe(
        model_path,
        max_workers=max_workers,
        reserve_workers=reserve_workers,
        progress=progress,
    )
    workers = int(result.get("recommended_workers") or 0)
    if workers < 1:
        detail = result.get("result_path") or result.get("latest_path") or ""
        raise RuntimeError(
            f"自动性能估算未得到可用 worker 数（status={result.get('status')}）"
            + (f"；结果文件：{detail}" if detail else "")
        )
    latest_path_value = result.get("latest_path") or str(
        DEFAULT_PROBE_DIR / LATEST_RESULT_NAME
    )
    if cache_key is not None:
        with _AUTO_PROBE_CACHE_LOCK:
            _AUTO_PROBE_CACHE[cache_key] = {
                "workers": workers,
                "latest_path": latest_path_value,
                "latest_mtime_ns": _mtime_ns(Path(latest_path_value)),
            }
    if progress is not None:
        progress(
            f"自动性能估算完成：推荐 {workers} 个 worker"
            + (f"；结果 {result['latest_path']}" if result.get("latest_path") else "")
        )
    return workers


def run_performance_probe(
    model_path: str | Path = DEFAULT_MODEL_PATH,
    *,
    max_workers: int = DEFAULT_MAX_WORKERS,
    rounds: int = DEFAULT_ROUNDS,
    reserve_workers: int = 0,
    launch_timeout_s: float = DEFAULT_LAUNCH_TIMEOUT_S,
    solve_timeout_s: float = DEFAULT_SOLVE_TIMEOUT_S,
    output_dir: str | Path = DEFAULT_PROBE_DIR,
    run_dir: str | Path | None = None,
    session_factory: Callable[[], Any] | None = None,
    solver: Callable[[Any, Path, float], Any] | None = None,
    process_lister: Callable[[], list[dict[str, Any]]] | None = None,
    resource_monitor_factory: Callable[[], Any] | None = None,
    cancel_event: threading.Event | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """增量探测最大稳定并发实例数，并写入带时间戳的结果文件。"""
    model = Path(model_path).expanduser()
    if not model.is_file():
        raise FileNotFoundError(f"找不到探测模型：{model}")
    if model.suffix.lower() != ".mcb":
        raise ValueError(f"探测模型必须是 .mcb 文件：{model.name}")
    model = model.resolve()
    if isinstance(max_workers, bool) or not isinstance(max_workers, int):
        raise ValueError("max_workers 必须是整数")
    if not 1 <= max_workers <= MAX_WORKERS_LIMIT:
        raise ValueError(f"max_workers 必须在 1 到 {MAX_WORKERS_LIMIT} 之间")
    if isinstance(rounds, bool) or not isinstance(rounds, int):
        raise ValueError("rounds 必须是整数")
    if not 1 <= rounds <= MAX_ROUNDS:
        raise ValueError(f"rounds 必须在 1 到 {MAX_ROUNDS} 之间")
    if reserve_workers < 0:
        raise ValueError("reserve_workers 不能为负数")
    if launch_timeout_s <= 0 or solve_timeout_s <= 0:
        raise ValueError("超时时间必须大于 0")

    session_factory = session_factory or MidasSession
    solver = solver or _solve_with_mapi
    process_lister = process_lister or detect_midas_processes
    resource_monitor_factory = resource_monitor_factory or SystemResourceMonitor
    cancel_event = cancel_event or threading.Event()
    emit = progress or (lambda _message: None)

    started_at = _now()
    stamp = started_at.strftime("%Y%m%d-%H%M%S")
    out_dir = Path(output_dir).expanduser().resolve()
    work_root = (
        Path(run_dir).expanduser().resolve()
        if run_dir is not None else out_dir / f"run_{stamp}"
    )
    work_root.mkdir(parents=True, exist_ok=True)

    errors: list[dict[str, Any]] = []
    existing_before = _existing_snapshot(process_lister, errors, "list_existing_before")
    facts = _system_facts()
    result: dict[str, Any] = {
        "schema": RESULT_SCHEMA,
        "mode": "deep",
        "task_id": f"PROBE-{stamp}",
        "created_at": started_at.isoformat(timespec="seconds"),
        "finished_at": None,
        "status": "failed",
        "model_path": str(model),
        "max_workers_requested": max_workers,
        "rounds_requested": rounds,
        "reserve_workers": reserve_workers,
        "launch_timeout_s": float(launch_timeout_s),
        "solve_timeout_s": float(solve_timeout_s),
        "run_dir": str(work_root),
        "cpu_count": facts["cpu_count"],
        "memory_total_mb": facts["memory_total_mb"],
        "existing_midas_before": existing_before,
        "existing_midas_after": [],
        "levels": [],
        "max_stable_n": 0,
        "recommended_workers": 0,
        "reached_max_workers": False,
        "cancelled": False,
        "errors": errors,
        "cleanup": {
            "instances_started": 0,
            "shutdown_errors": [],
            "leftover_owned_pids": [],
        },
        "duration_s": 0.0,
        "launch_times_s": [],
    }

    emit(
        f"开始探测：模型 {model.name}，最大测试并发 {max_workers}，"
        f"每层 {rounds} 轮，已有 MIDAS 进程 {len(existing_before)} 个"
    )
    if existing_before:
        detail = "、".join(
            f"{item.get('name', 'MIDAS')}(PID {item.get('pid', '?')})"
            for item in existing_before
        )
        emit(f"检测到已有 MIDAS：{detail}；探测不会关闭它们")

    sessions: list[Any] = []
    sessions_lock = threading.Lock()
    stop_watcher = threading.Event()

    def watch_cancel() -> None:
        while not stop_watcher.is_set():
            if cancel_event.wait(0.2):
                with sessions_lock:
                    owned = list(sessions)
                for session in owned:
                    _shutdown_session(session)
                return

    watcher = threading.Thread(
        target=watch_cancel, name="performance-probe-cancel", daemon=True
    )
    watcher.start()

    active: list[dict[str, Any]] = []
    owned_pids: list[int] = []
    max_stable_n = 0
    work_started = time.perf_counter()

    try:
        for n in range(1, max_workers + 1):
            if cancel_event.is_set():
                break
            emit(f"正在测试第 {n} 个实例（当前并发数 {n}）")
            level: dict[str, Any] = {
                "instances": n,
                "status": "failed",
                "rounds_requested": rounds,
                "rounds_completed": 0,
                "success_count": 0,
                "failure_count": 0,
                "success_rate": 0.0,
                "launch_s": None,
                "pid": None,
                "solve_wall_s": None,
                "solve_times_s": [],
                "round_results": [],
                "resources": {
                    "cpu_percent_peak": None,
                    "memory_percent_peak": None,
                    "memory_available_mb_min": None,
                },
                "errors": [],
            }

            session = None
            launch_started = time.perf_counter()
            try:
                session = session_factory()
                with sessions_lock:
                    sessions.append(session)
                config = session.launch_dedicated(timeout_s=float(launch_timeout_s))
                launch_s = time.perf_counter() - launch_started
            except Exception as exc:  # noqa: BLE001
                launch_s = time.perf_counter() - launch_started
                level["launch_s"] = round(launch_s, 3)
                result["launch_times_s"].append(round(launch_s, 3))
                level["errors"].append(_error_record(exc, "launch", n))
                level["status"] = "cancelled" if cancel_event.is_set() else "failed"
                level["failure_count"] = 1
                result["levels"].append(level)
                emit(
                    f"第 {n} 个实例启动失败（{launch_s:.1f}s）："
                    f"{type(exc).__name__}: {exc}"
                )
                break

            pid = getattr(session, "pid", None)
            if isinstance(pid, int):
                owned_pids.append(pid)
            level["pid"] = pid
            level["launch_s"] = round(launch_s, 3)
            result["launch_times_s"].append(round(launch_s, 3))
            emit(f"第 {n} 个实例启动成功（单实例启动 {launch_s:.1f}s）")

            if cancel_event.is_set():
                level["status"] = "cancelled"
                result["levels"].append(level)
                break

            try:
                worker_dir = work_root / f"worker_{n}"
                worker_dir.mkdir(parents=True, exist_ok=True)
                worker_model = worker_dir / model.name
                shutil.copy2(model, worker_model)
            except Exception as exc:  # noqa: BLE001
                level["errors"].append(_error_record(exc, "model_copy", n))
                level["status"] = "failed"
                result["levels"].append(level)
                emit(f"准备第 {n} 个实例的探测模型失败：{exc}")
                break

            active.append({
                "instance": n,
                "config": config,
                "model_path": worker_model,
            })

            monitor = None
            monitor_error: Exception | None = None
            try:
                monitor = resource_monitor_factory()
                monitor.start()
            except Exception as exc:  # noqa: BLE001
                monitor_error = exc
                monitor = None

            round_results: list[dict[str, Any]] = []
            try:
                for round_no in range(1, rounds + 1):
                    if cancel_event.is_set():
                        break
                    emit(
                        f"第 {n} 个并发层级的第 {round_no}/{rounds} 轮求解开始"
                    )
                    try:
                        ordered, round_wall = _run_solve_round(
                            active, solver, float(solve_timeout_s)
                        )
                    except Exception as exc:  # noqa: BLE001
                        round_results.append({
                            "round": round_no,
                            "success_count": 0,
                            "failure_count": n,
                            "round_wall_s": 0.0,
                            "solve_times_s": [],
                            "errors": [_error_record(exc, "solve_round", n)],
                        })
                        break
                    round_errors = [
                        item["error"] for item in ordered if item["error"]
                    ]
                    success = sum(1 for item in ordered if item["ok"])
                    round_results.append({
                        "round": round_no,
                        "success_count": success,
                        "failure_count": n - success,
                        "round_wall_s": round(round_wall, 3),
                        "solve_times_s": [item["elapsed_s"] for item in ordered],
                        "errors": round_errors,
                    })
                    emit(
                        f"{n} 个并发第 {round_no} 轮：成功 {success}/{n}，"
                        f"耗时 {round_wall:.1f}s"
                    )
                    if success != n:
                        break
                    if cancel_event.is_set():
                        break
            finally:
                if monitor is not None:
                    try:
                        monitor.stop()
                        level["resources"] = monitor.summary()
                    except Exception as exc:  # noqa: BLE001
                        monitor_error = monitor_error or exc
                if monitor_error is not None:
                    level["errors"].append(_error_record(monitor_error, "resources", n))

            level["rounds_completed"] = len(round_results)
            level["round_results"] = round_results
            level["solve_times_s"] = [
                elapsed
                for item in round_results
                for elapsed in item.get("solve_times_s", [])
            ]
            level["solve_wall_s"] = round(
                sum(float(item.get("round_wall_s") or 0.0) for item in round_results),
                3,
            )
            for item in round_results:
                level["errors"].extend(item.get("errors", []))
            level["success_count"] = sum(
                int(item.get("success_count") or 0) for item in round_results
            )
            level["failure_count"] = sum(
                int(item.get("failure_count") or 0) for item in round_results
            )
            attempts = level["success_count"] + level["failure_count"]
            level["success_rate"] = (
                round(level["success_count"] / attempts, 4) if attempts else 0.0
            )
            result["levels"].append(level)

            if cancel_event.is_set():
                level["status"] = "cancelled"
                break
            if (
                level["rounds_completed"] != rounds
                or level["success_count"] != n * rounds
            ):
                level["status"] = "failed"
                break

            level["status"] = "passed"
            max_stable_n = n
            emit(f"{n} 个实例连续 {rounds} 轮全部稳定；继续增加并发实例")

        if max_stable_n == max_workers:
            result["reached_max_workers"] = True
        result["max_stable_n"] = max_stable_n
        result["recommended_workers"] = (
            max(1, max_stable_n - reserve_workers) if max_stable_n > 0 else 0
        )
        result["cancelled"] = bool(cancel_event.is_set())
        if cancel_event.is_set():
            result["status"] = "cancelled"
        elif max_stable_n > 0:
            result["status"] = "completed"
        else:
            result["status"] = "failed"
        emit(
            f"探测结束：最大稳定并发 {max_stable_n}，"
            f"推荐 worker {result['recommended_workers']}"
        )
    finally:
        stop_watcher.set()
        watcher.join(timeout=5.0)
        cleanup_errors: list[dict[str, Any]] = []
        with sessions_lock:
            owned_sessions = list(sessions)
        total_shutdown = 0
        for session in owned_sessions:
            total_shutdown += 1
            error = _shutdown_session(session)
            if error is not None:
                cleanup_errors.append(_error_record(error, "shutdown"))
        own_pid_set = set(owned_pids)
        existing_after = _existing_snapshot(
            process_lister, errors, "list_existing_after"
        )
        leftover = sorted(
            int(item.get("pid"))
            for item in existing_after
            if isinstance(item.get("pid"), int)
            and int(item.get("pid")) in own_pid_set
        )
        result["cleanup"] = {
            "instances_started": total_shutdown,
            "shutdown_errors": cleanup_errors,
            "leftover_owned_pids": leftover,
        }
        result["existing_midas_after"] = existing_after
        result["duration_s"] = round(time.perf_counter() - work_started, 3)

    finished_at = _now()
    result["finished_at"] = finished_at.isoformat(timespec="seconds")
    if result["cancelled"]:
        result["status"] = "cancelled"
    elif result.get("max_stable_n", 0) > 0:
        result["status"] = "completed"
    else:
        result["status"] = "failed"

    dated_path = out_dir / f"performance_probe_{stamp}.json"
    latest_path = out_dir / LATEST_RESULT_NAME
    result["result_path"] = str(dated_path)
    result["latest_path"] = str(latest_path)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(result, ensure_ascii=False, indent=2)
        dated_path.write_text(payload, encoding="utf-8")
        latest_path.write_text(payload, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        errors.append(_error_record(exc, "write_result"))
    return result


__all__ = [
    "DEFAULT_LAUNCH_TIMEOUT_S",
    "DEFAULT_MAX_WORKERS",
    "DEFAULT_MODEL_PATH",
    "DEFAULT_PROBE_DIR",
    "DEFAULT_ROUNDS",
    "DEFAULT_SOLVE_TIMEOUT_S",
    "MAX_ROUNDS",
    "MAX_WORKERS_LIMIT",
    "PROJECT_ROOT",
    "RESULT_SCHEMA",
    "SystemResourceMonitor",
    "detect_midas_processes",
    "load_latest_probe_result",
    "probe_workers_for_run",
    "recommended_workers_from_latest",
    "run_performance_probe",
    "run_quick_probe",
    "sample_resources",
]
