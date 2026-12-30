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
    metric_trace_filename,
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
from .launch_state import (
    TaskCheckpoint,
    TaskLock,
    TaskLocked,
    base_model_fingerprint,
    request_fingerprint,
    safe_component,
)
from .mapi_client import ClientAbsent, MapiClient
from .mapi_model import HttpMapiGateway
from .metric_trace import append_trace_line, reset_trace_file
from .midas_session import MidasSession, log_event

DEFAULT_WORKERS = 2
DEFAULT_START_ATTEMPTS = 2
DEFAULT_CASE_ATTEMPTS = 2
DEFAULT_WORKER_RESTARTS = 3
PREFLIGHT_SETTLE_S = 1.0
PREFLIGHT_ATTEMPTS = 2

CANCEL_CODE = "CANCELLED"


def _cancelled(cancel_event: threading.Event | None) -> bool:
    """协作式取消：置位 ``cancel_event`` 表示调用方要求尽快停止本批计算。"""
    return cancel_event is not None and cancel_event.is_set()


def _sleep_or_cancel(
    seconds: float, cancel_event: threading.Event | None,
) -> bool:
    """等待 ``seconds`` 秒；期间收到取消则提前返回 True。"""
    if seconds <= 0:
        return _cancelled(cancel_event)
    if cancel_event is None:
        time.sleep(seconds)
        return False
    return cancel_event.wait(seconds)


class _EvaluationCancelled(Exception):
    """内部信号：专用实例启动/预检阶段收到取消。"""

_CLIENT_LOSS_MARKERS = (
    "client does not exist",
    "client disconnected",
    "client absent",
    "clientabsent",
    "云端没有连上的 midas 客户端",
    "connection aborted",
    "remote end closed connection",
    "remotedisconnected",
    "connection reset by peer",
)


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
                _close_worker_session(session)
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


def _close_worker_session(session: Any) -> None:
    """关闭单个 worker 会话，避免触发同进程其他实例的孤儿清理。"""

    if isinstance(session, MidasSession):
        session.close_dedicated_instance()
    else:
        session.shutdown()


def _worker_failure_text(
    error: BaseException | None, result: EvalResult | None,
) -> str:
    if error is not None:
        return f"{type(error).__name__}: {error}"
    if result is None:
        return ""
    parts = [str(result.error_code or "")]
    for key in ("reason", "detail", "message"):
        value = result.diagnostics.get(key)
        if value:
            parts.append(str(value))
    return " ".join(part for part in parts if part)


def _is_worker_connection_loss(
    error: BaseException | None, result: EvalResult | None,
) -> bool:
    """判断一次失败是否由 worker 的 MAPI 客户端掉线引起。"""

    if error is None and (result is None or result.ok):
        return False
    if isinstance(error, ClientAbsent):
        return True
    text = _worker_failure_text(error, result).lower()
    return any(marker in text for marker in _CLIENT_LOSS_MARKERS)


def _new_evaluator(
    config: Any,
    base_model: Path,
    profile: ModelLaunchProfile,
    *,
    run_dir: Path,
    case_root: str | Path | None = None,
    save_models: bool,
    analysis_timeout_s: float,
    table_timeout_s: float,
) -> LaunchEvaluator:
    return LaunchEvaluator(
        HttpMapiGateway(MapiClient(config)),
        base_model,
        profile=profile,
        run_dir=run_dir,
        case_root=case_root,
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
    first_worker_index: int = 1,
    case_root: str | Path | None = None,
    cancel_event: threading.Event | None = None,
) -> WorkerSet:
    """启动最多 ``worker_count`` 个专用实例；单个实例失败不终止其余实例。

    传入 ``cancel_event`` 时会在实例之间与预检等待期间检查取消，命中后
    立即关闭已启动的实例并返回已就绪的部分（可能为空）。
    """
    count = int(worker_count)
    if count < 1:
        raise ValueError("并行 MIDAS 实例数必须至少为 1")
    first_index = int(first_worker_index)
    if first_index < 1:
        raise ValueError("worker 起始编号必须至少为 1")
    base = Path(base_model).expanduser().resolve()
    base_profile = profile or ModelLaunchProfile.load(base)
    run_root = Path(run_dir).expanduser()
    attempts = max(1, int(start_attempts))
    sessions: list[MidasSession] = []
    evaluators: list[LaunchEvaluator] = []
    failures: list[str] = []
    launch_wall_s = 0.0
    preflight_wall_s = 0.0

    for index in range(first_index, first_index + count):
        if _cancelled(cancel_event):
            break
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            if _cancelled(cancel_event):
                break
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
                    case_root=case_root,
                    save_models=save_models,
                    analysis_timeout_s=analysis_timeout_s,
                    table_timeout_s=table_timeout_s,
                )
                started = time.perf_counter()
                # MIDAS 的 /config/ver 已可用时，工程界面可能还没完全就绪；
                # 立即 /doc/open 会偶发 “The project is not opened”。等待后
                # 重试 preflight，不把这种启动竞态误判成实例不可用。
                _sleep_or_cancel(PREFLIGHT_SETTLE_S, cancel_event)
                if _cancelled(cancel_event):
                    raise _EvaluationCancelled()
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
                        _sleep_or_cancel(PREFLIGHT_SETTLE_S, cancel_event)
                        if _cancelled(cancel_event):
                            raise _EvaluationCancelled()
                preflight_wall_s += time.perf_counter() - started
            except _EvaluationCancelled:
                if session is not None:
                    try:
                        _close_worker_session(session)
                    except Exception:  # noqa: BLE001 - 取消路径只求尽快释放
                        pass
                break
            except Exception as exc:  # noqa: BLE001 - 单实例启动失败可重试
                last_error = exc
                if session is not None:
                    try:
                        _close_worker_session(session)
                    except Exception:  # noqa: BLE001 - 保留原始启动错误
                        pass
                _emit(
                    log,
                    f"专用 MIDAS 实例 {index} 第 {attempt}/{attempts} 次启动失败："
                    f"{type(exc).__name__}: {exc}",
                )
                continue
            if _cancelled(cancel_event):
                try:
                    _close_worker_session(session)
                except Exception:  # noqa: BLE001 - 取消路径只求尽快释放
                    pass
                break
            sessions.append(session)
            evaluators.append(evaluator)
            _emit(log, f"专用 MIDAS 实例 {index} 已就绪")
            break
        else:
            if _cancelled(cancel_event):
                break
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
    worker_replacer: Callable[[int, Any], Any | None] | None = None,
    worker_restarts: int = DEFAULT_WORKER_RESTARTS,
    initial_results: Mapping[str, EvalResult] | None = None,
    result_recorder: Callable[[str, EvalResult], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> RequestRunResult:
    """用多个已就绪 evaluator 并行处理完整请求。

    case 按原请求顺序记录；重试只针对抛出异常的 case，确定性的几何/分析
    失败直接写入失败结果，不重复消耗求解时间。

    提供 ``worker_replacer`` 时，检测到 MAPI 客户端掉线会先让当前 case
    重新排队，再调用它重启对应实例；正常恢复不计入 case 重试次数。

    传入 ``cancel_event`` 时，置位后各 worker 不再领取新 case，并尽快
    退出（在途请求需由调用方终止对应实例来打断）；此时不写最终响应，
    抛出 ``code=CANCELLED`` 的 :class:`LaunchEvalError`，已完成结果保留
    在检查点中，可用同一 task_id 断点续算。
    """
    parsed = (
        request if isinstance(request, ParsedRequest)
        else parse_analysis_request(request)
    )
    if _cancelled(cancel_event):
        raise LaunchEvalError(
            "M4 计算已取消，已完成结果已保存，可断点续算",
            code=CANCEL_CODE, recoverable=True,
        )
    evaluator_list = tuple(evaluators)
    if not parsed.cases:
        raise LaunchEvalError("请求中没有 case", code="INVALID_REQUEST", recoverable=False)

    exchange = Path(exchange_dir).expanduser()
    response_path = exchange / response_filename(parsed.task_id)
    progress_path = exchange / progress_filename(parsed.task_id)
    trace_path: Path | None = exchange / metric_trace_filename(parsed.task_id)
    if response_path.exists():
        raise LaunchEvalError(
            f"最终响应已存在，拒绝覆盖：{response_path}；重算请使用新的 task_id",
            code="FINAL_RESPONSE_EXISTS", recoverable=True,
        )
    try:
        reset_trace_file(trace_path)
    except Exception as exc:  # noqa: BLE001 - 轨迹失败不能阻断主响应
        trace_path = None
        _emit(log, f"初始化 MetricTrace 文件失败：{type(exc).__name__}: {exc}")

    def append_trace_for(case_id: str, result: EvalResult) -> None:
        if trace_path is None or not result.ok or result.metric_trace is None:
            return
        try:
            append_trace_line(trace_path, result.metric_trace)
        except Exception as exc:  # noqa: BLE001 - 轨迹失败不能影响主响应
            _emit(
                log,
                f"追加 MetricTrace 失败（{case_id}）：{type(exc).__name__}: {exc}",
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
    max_worker_restarts = max(0, int(worker_restarts))
    worker_restart_counts = {
        index: 0 for index in range(1, len(evaluator_list) + 1)
    }
    condition = threading.Condition(threading.RLock())

    def mark(case_id: str, status: str, elapsed_s: float = 0.0) -> None:
        state = state_by_id[case_id]
        state["status"] = status
        state["elapsed_s"] = round(float(elapsed_s), 3)

    if initial_results:
        for case in parsed.cases:
            saved = initial_results.get(case.case_id)
            if saved is None:
                continue
            layout_id = parsed.layout_of(case).layout_id()
            if saved.layout_id != layout_id:
                continue
            results[case.case_id] = saved
            append_trace_for(case.case_id, saved)
            unfinished.discard(case.case_id)
            mark(
                case.case_id,
                "success" if saved.ok else "failed",
                saved.elapsed_s,
            )
        pending = deque(
            case for case in parsed.cases if case.case_id not in results
        )
        _write_progress(progress_path, parsed.task_id, states)

    if unfinished and not evaluator_list:
        raise LaunchEvalError(
            "没有可用的并行 MIDAS 实例",
            code="MODEL_REBUILD_FAILED", recoverable=True,
        )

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
        if result_recorder is not None:
            try:
                result_recorder(case.case_id, result)
            except Exception as exc:  # noqa: BLE001 - 检查点失败不能吞结果
                _emit(
                    log,
                    f"写 {case.case_id} 任务检查点失败：{type(exc).__name__}: {exc}",
                )
        append_trace_for(case.case_id, result)
        condition.notify_all()

    def worker(evaluator: LaunchEvaluator, worker_index: int) -> None:
        current = None
        try:
            while True:
                with condition:
                    while (not pending and unfinished
                           and not _cancelled(cancel_event)):
                        condition.wait(timeout=0.2)
                    if _cancelled(cancel_event) or not unfinished:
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

                if _cancelled(cancel_event):
                    # 取消后不记录在途结果，已完成部分保留在检查点
                    with condition:
                        condition.notify_all()
                    return

                if (
                    worker_replacer is not None
                    and _is_worker_connection_loss(error, result)
                ):
                    if _cancelled(cancel_event):
                        return
                    case_id = current.case_id
                    with condition:
                        if current.case_id not in results:
                            pending.appendleft(current)
                            mark(current.case_id, "queued", 0.0)
                            _write_progress(progress_path, parsed.task_id, states)
                            condition.notify_all()
                        worker_restart_counts[worker_index] = (
                            worker_restart_counts.get(worker_index, 0) + 1
                        )
                        restart_number = worker_restart_counts[worker_index]
                    current = None
                    detail = _worker_failure_text(error, result)
                    _emit(
                        log,
                        f"[实例{worker_index}] {case_id} 检测到 MIDAS "
                        f"连接断开：{detail}；方案已重新排队",
                    )
                    if restart_number > max_worker_restarts:
                        _emit(
                            log,
                            f"实例 {worker_index} 重启次数已达上限 "
                            f"{max_worker_restarts}，停止该实例",
                        )
                        return
                    _emit(log, f"[实例{worker_index}] 正在重启专用 MIDAS 实例")
                    if _cancelled(cancel_event):
                        return
                    replacement = worker_replacer(worker_index, evaluator)
                    if replacement is None:
                        _emit(log, f"实例 {worker_index} 重启失败，停止该实例")
                        return
                    evaluator = replacement
                    _emit(log, f"[实例{worker_index}] 已重启，继续处理队列")
                    continue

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
            if _cancelled(cancel_event):
                return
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

    if _cancelled(cancel_event):
        with condition:
            has_unfinished = bool(unfinished)
        if has_unfinished:
            # 不写最终响应：同一 task_id 可凭检查点续算剩余 case
            raise LaunchEvalError(
                "M4 计算已取消，已完成结果已保存，可断点续算",
                code=CANCEL_CODE, recoverable=True,
            )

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
    worker_restarts: int = DEFAULT_WORKER_RESTARTS,
    on_progress: Callable[[int, int, EvalResult], None] | None = None,
    log: Callable[[str], None] | None = None,
    session_factory: Callable[[], MidasSession] = MidasSession,
    cancel_event: threading.Event | None = None,
) -> RequestRunResult:
    """启动专用实例、并行执行请求并在结束时只关闭本批实例。

    传入 ``cancel_event`` 时，置位后会关闭本批专用实例以打断在途 MAPI
    调用，并抛出 ``code=CANCELLED`` 的 :class:`LaunchEvalError`；不写最终
    响应，已完成 case 留在检查点中供同一 task_id 续算。
    """
    parsed = (
        request if isinstance(request, ParsedRequest)
        else parse_analysis_request(request)
    )
    if _cancelled(cancel_event):
        raise LaunchEvalError(
            "M4 计算已取消，已完成结果已保存，可断点续算",
            code=CANCEL_CODE, recoverable=True,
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

    base_path = Path(base_model).expanduser().resolve()
    if not base_path.is_file():
        raise LaunchEvalError(
            f"基础模型不存在：{base_path}",
            code="MODEL_REBUILD_FAILED", recoverable=True,
        )
    run_root = Path(run_dir).expanduser().resolve()
    state_root = run_root / "m4_state"
    case_root = state_root / "cases"
    task_dir = state_root / "tasks"
    safe_task = safe_component(parsed.task_id)
    checkpoint = TaskCheckpoint(
        path=task_dir / f"{safe_task}.json",
        task_id=parsed.task_id,
        request_fingerprint=request_fingerprint(parsed),
        base_model_fingerprint=base_model_fingerprint(base_path),
    )
    task_lock = TaskLock(task_dir / f"{safe_task}.lock")
    try:
        task_lock.acquire()
    except TaskLocked as exc:
        raise LaunchEvalError(
            str(exc), code="UNKNOWN_ERROR", recoverable=True
        ) from exc

    workers_set: WorkerSet | None = None
    sessions_by_index: dict[int, Any] = {}
    sessions_lock = threading.Lock()

    def close_worker_session(session: Any) -> None:
        try:
            _close_worker_session(session)
        except Exception as exc:  # noqa: BLE001 - 清理失败不覆盖原结果
            _emit(
                log,
                f"关闭专用 MIDAS 实例失败：{type(exc).__name__}: {exc}",
            )

    # 取消监视：置位后立刻关闭本批专用实例，打断在途 analyse/post_table 等
    # 阻塞调用，让 worker 线程能在秒级退出（否则单案最长等 3600s）。
    stop_watching = threading.Event()
    watcher: threading.Thread | None = None
    if cancel_event is not None:
        cancel_signal = cancel_event

        def watch_cancel() -> None:
            while not stop_watching.is_set():
                if cancel_signal.wait(0.2):
                    with sessions_lock:
                        doomed = list(sessions_by_index.values())
                        sessions_by_index.clear()
                    for session in doomed:
                        close_worker_session(session)
                    return

        watcher = threading.Thread(
            target=watch_cancel, name="m4-cancel-watch", daemon=True,
        )
        watcher.start()

    try:
        if _cancelled(cancel_event):
            raise LaunchEvalError(
                "M4 计算已取消，已完成结果已保存，可断点续算",
                code=CANCEL_CODE, recoverable=True,
            )
        checkpoint.load()
        initial_results = checkpoint.reusable_results(parsed)
        if initial_results:
            _emit(
                log,
                f"任务 {parsed.task_id} 从 checkpoint 恢复："
                f"已完成 {len(initial_results)}/{case_count} 个 case，跳过重算",
            )

        def record_result(case_id: str, result: EvalResult) -> None:
            checkpoint.record(case_id, result)

        if len(initial_results) >= case_count:
            return run_parallel_analysis_request(
                parsed,
                (),
                exchange_dir=exchange_dir,
                on_progress=on_progress,
                case_attempts=case_attempts,
                log=log,
                initial_results=initial_results,
                result_recorder=record_result,
                cancel_event=cancel_event,
            )

        workers_set = launch_dedicated_evaluators(
            effective_workers,
            base_model,
            profile=profile,
            run_dir=run_dir,
            case_root=case_root,
            save_models=save_models,
            analysis_timeout_s=analysis_timeout_s,
            table_timeout_s=table_timeout_s,
            start_attempts=start_attempts,
            log=log,
            session_factory=session_factory,
            cancel_event=cancel_event,
        )
        if _cancelled(cancel_event):
            workers_set.close()
            raise LaunchEvalError(
                "M4 计算已取消，已完成结果已保存，可断点续算",
                code=CANCEL_CODE, recoverable=True,
            )
        if not workers_set.evaluators:
            message = "没有可用的专用 MIDAS 实例"
            if workers_set.failures:
                message += "：" + "；".join(workers_set.failures)
            workers_set.close()
            raise LaunchEvalError(
                message, code="MODEL_REBUILD_FAILED", recoverable=True
            )

        with sessions_lock:
            sessions_by_index.update({
                index: session
                for index, session in enumerate(workers_set.sessions, start=1)
            })

        def replace_worker(index: int, _failed_evaluator: Any) -> Any | None:
            if _cancelled(cancel_event):
                return None
            with sessions_lock:
                old_session = sessions_by_index.pop(index, None)
            if old_session is not None:
                close_worker_session(old_session)
            _emit(log, f"[实例{index}] 正在启动替换的专用 MIDAS 实例")
            try:
                replacement = launch_dedicated_evaluators(
                    1,
                    base_model,
                    profile=profile,
                    run_dir=run_dir,
                    case_root=case_root,
                    save_models=save_models,
                    analysis_timeout_s=analysis_timeout_s,
                    table_timeout_s=table_timeout_s,
                    start_attempts=start_attempts,
                    log=log,
                    session_factory=session_factory,
                    first_worker_index=index,
                    cancel_event=cancel_event,
                )
            except Exception as exc:  # noqa: BLE001 - 单个实例重启失败由批次处理
                _emit(
                    log,
                    f"[实例{index}] 替换实例启动异常："
                    f"{type(exc).__name__}: {exc}",
                )
                return None
            if _cancelled(cancel_event):
                for session in replacement.sessions:
                    close_worker_session(session)
                return None
            if not replacement.evaluators:
                detail = "；".join(replacement.failures) or "未返回可用 evaluator"
                _emit(log, f"[实例{index}] 替换实例启动失败：{detail}")
                return None
            with sessions_lock:
                sessions_by_index[index] = replacement.sessions[0]
            return replacement.evaluators[0]

        return run_parallel_analysis_request(
            parsed,
            workers_set.evaluators,
            exchange_dir=exchange_dir,
            on_progress=on_progress,
            case_attempts=case_attempts,
            log=log,
            worker_replacer=replace_worker,
            worker_restarts=worker_restarts,
            initial_results=initial_results,
            result_recorder=record_result,
            cancel_event=cancel_event,
        )
    finally:
        stop_watching.set()
        if watcher is not None:
            watcher.join(timeout=1.0)
        with sessions_lock:
            active_sessions = list(sessions_by_index.values())
            sessions_by_index.clear()
        for session in active_sessions:
            close_worker_session(session)
        task_lock.release()


__all__ = [
    "CANCEL_CODE",
    "DEFAULT_CASE_ATTEMPTS",
    "DEFAULT_START_ATTEMPTS",
    "DEFAULT_WORKER_RESTARTS",
    "DEFAULT_WORKERS",
    "WorkerSet",
    "launch_dedicated_evaluators",
    "run_parallel_analysis_request",
    "run_request_with_dedicated_workers",
]
