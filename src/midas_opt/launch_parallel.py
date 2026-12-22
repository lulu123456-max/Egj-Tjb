# -*- coding: utf-8 -*-
"""M4 多 MIDAS 实例并行批处理。

每个 worker 使用独立的专用 MIDAS 实例和 MAPI Key，按统一的 case 队列
领取任务；进度边车和最终 ``AnalysisResponse`` 仍按现有契约写出。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .contracts import EvalResult
from .exchange import (
    ParsedRequest,
    build_analysis_response,
    parse_analysis_request,
    parse_analysis_response,
    progress_filename,
    response_filename,
    write_json,
)
from .launch_eval import (
    LaunchEvalError,
    LaunchEvaluator,
    RequestRunResult,
    _failed_result,
    _progress_states,
    _status_for_code,
    _task_error_for,
    _write_progress,
)
from .launch_geometry import ModelLaunchProfile
from .mapi_client import MapiClient
from .mapi_model import HttpMapiGateway
from .midas_session import MidasSession, log_event

DEFAULT_WORKERS = 2
DEFAULT_START_ATTEMPTS = 2
DEFAULT_CASE_ATTEMPTS = 2
PREFLIGHT_SETTLE_S = 1.0
PREFLIGHT_ATTEMPTS = 2


@dataclass
class WorkerSet:
    """本次批处理启动的专用 MIDAS 实例和可用 evaluator。"""

    evaluators: tuple[LaunchEvaluator, ...]
    sessions: tuple[MidasSession, ...]
    failures: tuple[str, ...] = ()
    launch_wall_s: float = 0.0
    preflight_wall_s: float = 0.0

    def close(self) -> None:
        for session in self.sessions:
            try:
                session.shutdown()
            except Exception as exc:  # noqa: BLE001 - 清理失败不覆盖原结果
                log_event(f"关闭专用 MIDAS 实例失败：{type(exc).__name__}: {exc}")

    def __enter__(self) -> "WorkerSet":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _emit(log: Callable[[str], None] | None, message: str) -> None:
    if log is not None:
        try:
            log(message)
        except Exception:  # noqa: BLE001 - 日志回调不能影响批处理
            pass
    log_event(message)


def _new_evaluator(
    config: Any,
    base_model: Path,
    profile: ModelLaunchProfile,
    *,
    run_dir: Path,
    save_models: bool,
    analysis_timeout_s: float,
    table_timeout_s: float,
) -> LaunchEvaluator:
    return LaunchEvaluator(
        HttpMapiGateway(MapiClient(config)),
        base_model,
        profile=profile,
        run_dir=run_dir,
        save_models=save_models,
        analysis_timeout_s=analysis_timeout_s,
        table_timeout_s=table_timeout_s,
    )


def launch_dedicated_evaluators(
    worker_count: int,
    base_model: str | Path,
    *,
    profile: ModelLaunchProfile | None = None,
    run_dir: str | Path = "runs/launch_eval",
    save_models: bool = True,
    analysis_timeout_s: float = 3600.0,
    table_timeout_s: float = 600.0,
    start_attempts: int = DEFAULT_START_ATTEMPTS,
    log: Callable[[str], None] | None = None,
    session_factory: Callable[[], MidasSession] = MidasSession,
) -> WorkerSet:
    """启动最多 ``worker_count`` 个专用实例；单个实例失败不终止其余实例。"""
    count = int(worker_count)
    if count < 1:
        raise ValueError("并行 MIDAS 实例数必须至少为 1")
    base = Path(base_model).expanduser().resolve()
    base_profile = profile or ModelLaunchProfile.load(base)
    run_root = Path(run_dir).expanduser()
    attempts = max(1, int(start_attempts))
    sessions: list[MidasSession] = []
    evaluators: list[LaunchEvaluator] = []
    failures: list[str] = []
    launch_wall_s = 0.0
    preflight_wall_s = 0.0

    for index in range(1, count + 1):
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            session: MidasSession | None = None
            try:
                session = session_factory()
                started = time.perf_counter()
                config = session.launch_dedicated()
                launch_wall_s += time.perf_counter() - started
                evaluator = _new_evaluator(
                    config,
                    base,
                    base_profile,
                    # 每个 worker 独立目录：串行/并行对照或跨 worker
                    # 重试时，不能同时占用同一个 case 的 .mcb/.OUT。
                    run_dir=run_root / f"worker_{index}",
                    save_models=save_models,
                    analysis_timeout_s=analysis_timeout_s,
                    table_timeout_s=table_timeout_s,
                )
                started = time.perf_counter()
                # MIDAS 的 /config/ver 已可用时，工程界面可能还没完全就绪；
                # 立即 /doc/open 会偶发 “The project is not opened”。等待后
                # 重试 preflight，不把这种启动竞态误判成实例不可用。
                time.sleep(PREFLIGHT_SETTLE_S)
                for preflight_try in range(1, PREFLIGHT_ATTEMPTS + 1):
                    try:
                        evaluator.preflight()
                        break
                    except Exception as exc:  # noqa: BLE001 - 启动就绪竞态
                        if preflight_try >= PREFLIGHT_ATTEMPTS:
                            raise
                        _emit(
                            log,
                            f"专用 MIDAS 实例 {index} 预检失败（第 "
                            f"{preflight_try}/{PREFLIGHT_ATTEMPTS} 次）："
                            f"{type(exc).__name__}: {exc}；稍后重试",
                        )
                        time.sleep(PREFLIGHT_SETTLE_S)
                preflight_wall_s += time.perf_counter() - started
            except Exception as exc:  # noqa: BLE001 - 单实例启动失败可重试
                last_error = exc
                if session is not None:
                    try:
                        session.shutdown()
                    except Exception:  # noqa: BLE001 - 保留原始启动错误
                        pass
                _emit(
                    log,
                    f"专用 MIDAS 实例 {index} 第 {attempt}/{attempts} 次启动失败："
                    f"{type(exc).__name__}: {exc}",
                )
                continue
            sessions.append(session)
            evaluators.append(evaluator)
            _emit(log, f"专用 MIDAS 实例 {index} 已就绪")
            break
        else:
            failures.append(
                f"实例 {index} 启动失败：{type(last_error).__name__}: {last_error}"
            )

    return WorkerSet(
        evaluators=tuple(evaluators),
        sessions=tuple(sessions),
        failures=tuple(failures),
        launch_wall_s=launch_wall_s,
        preflight_wall_s=preflight_wall_s,
    )


def _failed_exception_result(parsed: ParsedRequest, case: Any, exc: BaseException) -> EvalResult:
    info = _task_error_for(exc)
    return _failed_result(
        parsed.layout_of(case).layout_id(),
        _status_for_code(str(info["code"])),
        str(info["code"]),
        str(info["message"]),
        recoverable=bool(info["recoverable"]),
        detail=str(info.get("detail") or "") or None,
    )


def run_parallel_analysis_request(
    request: ParsedRequest | Mapping[str, Any] | str | Path,
    evaluators: Sequence[LaunchEvaluator],
    *,
    exchange_dir: str | Path = "runs/exchange",
    on_progress: Callable[[int, int, EvalResult], None] | None = None,
    case_attempts: int = DEFAULT_CASE_ATTEMPTS,
    log: Callable[[str], None] | None = None,
) -> RequestRunResult:
    """用多个已就绪 evaluator 并行处理完整请求。

    case 按原请求顺序记录；重试只针对抛出异常的 case，确定性的几何/分析
    失败直接写入失败结果，不重复消耗求解时间。
    """
    parsed = (
        request if isinstance(request, ParsedRequest)
        else parse_analysis_request(request)
    )
    evaluator_list = tuple(evaluators)
    if not evaluator_list:
        raise LaunchEvalError(
            "没有可用的并行 MIDAS 实例",
            code="MODEL_REBUILD_FAILED", recoverable=True,
        )
    if not parsed.cases:
        raise LaunchEvalError("请求中没有 case", code="INVALID_REQUEST", recoverable=False)

    exchange = Path(exchange_dir).expanduser()
    response_path = exchange / response_filename(parsed.task_id)
    progress_path = exchange / progress_filename(parsed.task_id)
    if response_path.exists():
        raise LaunchEvalError(
            f"最终响应已存在，拒绝覆盖：{response_path}；重算请使用新的 task_id",
            code="FINAL_RESPONSE_EXISTS", recoverable=True,
        )

    states = _progress_states(parsed)
    _write_progress(progress_path, parsed.task_id, states)
    state_by_id = {str(item["case_id"]): item for item in states}
    index_by_id = {
        case.case_id: index for index, case in enumerate(parsed.cases, start=1)
    }
    results: dict[str, EvalResult] = {}
    pending = deque(parsed.cases)
    unfinished = {case.case_id for case in parsed.cases}
    retry_counts = {case.case_id: 0 for case in parsed.cases}
    max_case_attempts = max(1, int(case_attempts))
    condition = threading.Condition(threading.RLock())

    def mark(case_id: str, status: str, elapsed_s: float = 0.0) -> None:
        state = state_by_id[case_id]
        state["status"] = status
        state["elapsed_s"] = round(float(elapsed_s), 3)

    def finish_locked(
        case: Any, result: EvalResult, worker_index: int,
    ) -> None:
        results[case.case_id] = result
        mark(
            case.case_id,
            "success" if result.ok else "failed",
            result.elapsed_s,
        )
        unfinished.discard(case.case_id)
        _write_progress(progress_path, parsed.task_id, states)
        condition.notify_all()

    def worker(evaluator: LaunchEvaluator, worker_index: int) -> None:
        current = None
        try:
            while True:
                with condition:
                    while not pending and unfinished:
                        condition.wait()
                    if not unfinished:
                        return
                    current = pending.popleft()
                    mark(current.case_id, "running", 0.0)
                    _write_progress(progress_path, parsed.task_id, states)

                try:
                    result = evaluator.evaluate_case(parsed, current)
                    error: Exception | None = None
                except Exception as exc:  # noqa: BLE001 - 单案失败不终止整批
                    result = None
                    error = exc

                final_result: EvalResult | None = None
                should_callback = False
                with condition:
                    retryable = error is not None or (
                        result is not None
                        and not result.ok
                        and bool(result.diagnostics.get("recoverable"))
                    )
                    if retryable:
                        retry_counts[current.case_id] += 1
                        if retry_counts[current.case_id] < max_case_attempts:
                            pending.append(current)
                            mark(current.case_id, "queued", 0.0)
                            _write_progress(progress_path, parsed.task_id, states)
                            if error is not None:
                                retry_detail = f"{type(error).__name__}: {error}"
                            else:
                                reason = str(
                                    result.diagnostics.get("reason") or ""
                                ).strip()
                                retry_detail = str(
                                    result.error_code or result.status.value
                                )
                                if reason:
                                    retry_detail += f": {reason}"
                            _emit(
                                log,
                                f"[实例{worker_index}] {current.case_id} 第 "
                                f"{retry_counts[current.case_id] + 1} 次尝试："
                                f"{retry_detail}",
                            )
                            condition.notify_all()
                            current = None
                            continue
                        final_result = (
                            result if result is not None
                            else _failed_exception_result(parsed, current, error)
                        )
                    else:
                        final_result = result

                    finish_locked(current, final_result, worker_index)
                    should_callback = on_progress is not None
                    callback_args = (
                        index_by_id[current.case_id],
                        len(parsed.cases),
                        final_result,
                    )
                    current = None

                if should_callback:
                    try:
                        on_progress(*callback_args)  # type: ignore[misc]
                    except Exception as exc:  # noqa: BLE001 - UI 回调失败不影响结果
                        _emit(log, f"进度回调失败：{type(exc).__name__}: {exc}")
        except BaseException as exc:  # noqa: BLE001 - 防止 worker 异常导致整批悬挂
            with condition:
                if current is not None and current.case_id in unfinished:
                    retry_counts[current.case_id] += 1
                    if retry_counts[current.case_id] < max_case_attempts:
                        pending.append(current)
                        mark(current.case_id, "queued", 0.0)
                        _write_progress(progress_path, parsed.task_id, states)
                    else:
                        finish_locked(
                            current,
                            _failed_exception_result(parsed, current, exc),
                            worker_index,
                        )
                    condition.notify_all()
            _emit(log, f"实例 {worker_index} worker 异常：{type(exc).__name__}: {exc}")

    threads = [
        threading.Thread(
            target=worker,
            args=(evaluator, index),
            name=f"m4-parallel-{index}",
            daemon=False,
        )
        for index, evaluator in enumerate(evaluator_list, start=1)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # 正常路径不会留下 unfinished；这里只防御 worker 在极端情况下退出。
    with condition:
        for case in parsed.cases:
            if case.case_id in unfinished:
                finish_locked(
                    case,
                    _failed_result(
                        parsed.layout_of(case).layout_id(),
                        _status_for_code("UNKNOWN_ERROR"),
                        "UNKNOWN_ERROR",
                        "worker 未返回该 case 的结果",
                        recoverable=True,
                    ),
                    worker_index=0,
                )

    response = build_analysis_response(parsed, results)
    parse_analysis_response(response)
    if response_path.exists():
        raise LaunchEvalError(
            f"最终响应在运行期间被其他进程写出，拒绝覆盖：{response_path}",
            code="FINAL_RESPONSE_EXISTS", recoverable=True,
        )
    write_json(response_path, response)
    return RequestRunResult(
        request=parsed,
        results=results,
        response=response,
        response_path=response_path,
        progress_path=progress_path,
    )


def run_request_with_dedicated_workers(
    request: ParsedRequest | Mapping[str, Any] | str | Path,
    base_model: str | Path,
    *,
    profile: ModelLaunchProfile | None = None,
    workers: int = DEFAULT_WORKERS,
    exchange_dir: str | Path = "runs/exchange",
    run_dir: str | Path = "runs/launch_eval",
    save_models: bool = True,
    analysis_timeout_s: float = 3600.0,
    table_timeout_s: float = 600.0,
    start_attempts: int = DEFAULT_START_ATTEMPTS,
    case_attempts: int = DEFAULT_CASE_ATTEMPTS,
    on_progress: Callable[[int, int, EvalResult], None] | None = None,
    log: Callable[[str], None] | None = None,
    session_factory: Callable[[], MidasSession] = MidasSession,
) -> RequestRunResult:
    """启动专用实例、并行执行请求并在结束时只关闭本批实例。"""
    parsed = (
        request if isinstance(request, ParsedRequest)
        else parse_analysis_request(request)
    )
    requested = int(workers)
    if requested < 1:
        raise LaunchEvalError(
            "并行 MIDAS 实例数必须至少为 1",
            code="UNKNOWN_ERROR", recoverable=False,
        )
    case_count = len(parsed.cases)
    if case_count == 0:
        raise LaunchEvalError("请求中没有 case", code="INVALID_REQUEST", recoverable=False)
    effective_workers = min(requested, case_count)
    if effective_workers != requested:
        _emit(log, f"请求只有 {case_count} 个 case，并行实例数由 {requested} 降为 {effective_workers}")

    exchange = Path(exchange_dir).expanduser()
    if (exchange / response_filename(parsed.task_id)).exists():
        raise LaunchEvalError(
            f"最终响应已存在，拒绝覆盖：{exchange / response_filename(parsed.task_id)}；"
            "重算请使用新的 task_id",
            code="FINAL_RESPONSE_EXISTS", recoverable=True,
        )

    workers_set = launch_dedicated_evaluators(
        effective_workers,
        base_model,
        profile=profile,
        run_dir=run_dir,
        save_models=save_models,
        analysis_timeout_s=analysis_timeout_s,
        table_timeout_s=table_timeout_s,
        start_attempts=start_attempts,
        log=log,
        session_factory=session_factory,
    )
    if not workers_set.evaluators:
        message = "没有可用的专用 MIDAS 实例"
        if workers_set.failures:
            message += "：" + "；".join(workers_set.failures)
        workers_set.close()
        raise LaunchEvalError(message, code="MODEL_REBUILD_FAILED", recoverable=True)

    try:
        return run_parallel_analysis_request(
            parsed,
            workers_set.evaluators,
            exchange_dir=exchange_dir,
            on_progress=on_progress,
            case_attempts=case_attempts,
            log=log,
        )
    finally:
        workers_set.close()


__all__ = [
    "DEFAULT_CASE_ATTEMPTS",
    "DEFAULT_START_ATTEMPTS",
    "DEFAULT_WORKERS",
    "WorkerSet",
    "launch_dedicated_evaluators",
    "run_parallel_analysis_request",
    "run_request_with_dedicated_workers",
]
