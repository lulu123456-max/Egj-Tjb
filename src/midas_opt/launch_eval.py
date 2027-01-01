# -*- coding: utf-8 -*-
"""M4：逐案重建顶推模型、运行 MIDAS 分析并回填六项应力结果。

本模块不生成 MCT。每个 case 都在 MAPI 中重新打开基础 .mcb，用 M3
 的 API 重建流程生成对应模型，再运行 ``/doc/Anal`` 并从 BeamStress
 表提取六项应力。批处理层负责进度边车、最终 AnalysisResponse 和
  错误处理。
"""
from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from .contracts import (
    ERROR_CODES,
    EvalResult,
    MetricValue,
    REQUIRED_METRICS,
    Status,
)
from .exchange import (
    CaseRequest,
    ParsedRequest,
    build_analysis_response,
    build_progress_payload,
    parse_analysis_request,
    parse_analysis_response,
    metric_trace_filename,
    progress_filename,
    response_filename,
    write_json,
)
from .launch_geometry import LaunchModelError, ModelLaunchProfile
from .launch_mapi_rebuild import rebuild_launch_model_via_api
from .launch_state import (
    base_model_fingerprint,
    request_fingerprint,
    safe_component,
)
from .mapi_client import ClientAbsent, MapiError, MapiProgressTimeout
from .mapi_model import (
    MapiGateway,
    MapiModelError,
    MapiRawModel,
    read_api_model,
)
from .metric_trace import (
    append_trace_line,
    build_trace_line,
    reset_trace_file,
    trace_exceeds_main,
    trace_metadata_from_planning,
)
from .midas_session import log_event
from .stress_metrics import (
    COMBINED_STRESS_COMPONENTS,
    SHEAR_STRESS_COMPONENTS,
    STRESS_TO_MPA,
    aggregate_max_abs,
    beam_stress_rows,
)

TABLE_STRESS = "BeamStress"
LOAD_CASE = "合计(CS)"
SOLVER_NAME = "MIDAS Civil NX"
ANALYSIS_RESULT_RETRY_S = 5.0
ANALYSIS_RESULT_WAIT_S = 300.0
ANALYSIS_MARKER_SCHEMA = "m4_case_analysis_v1"
DEFAULT_ANALYSIS_TIMEOUT_S = 4 * 3600.0
DEFAULT_ANALYSIS_STALL_TIMEOUT_S = 30 * 60.0
DEFAULT_ANALYSIS_COMPLETION_SETTLE_S = 20.0
ANALYSIS_COMPLETION_MARKER = "TOTAL ELAPSED TIME"
_ANALYSIS_PROGRESS_FILES = (
    "model.OUT", "model.CA6", "model.CA1", "model.TD1",
)
CLIENT_LOSS_MARKERS = (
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

#: 结构组与 AnalysisResponse.mechanics 路径的对应关系。组名必须与模型规范一致。
BRANCHES: tuple[tuple[str, str], ...] = (
    ("guide_beam", "导梁"),
    ("main_girder.main_arch", "主拱"),
    ("main_girder.tie_beam", "系梁"),
)

_SAFE_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class LaunchEvalError(RuntimeError):
    """M4 批处理或预检不能继续时抛出的任务级错误。"""

    def __init__(self, message: str, *, code: str = "UNKNOWN_ERROR",
                 recoverable: bool = True) -> None:
        super().__init__(message)
        self.code = code
        self.recoverable = bool(recoverable)


class MapiEvaluationGateway(MapiGateway, Protocol):
    """M3 重建网关之外，M4 还需要分析和导表能力。"""

    def analyse(
        self, timeout: float | None = None, *,
        progress_probe: Callable[[], Any] | None = None,
        stall_timeout_s: float | None = None,
        completion_probe: Callable[[], bool] | None = None,
        completion_settle_s: float = 0.0,
    ) -> Any: ...

    def post_table(self, argument: dict[str, Any], *,
                   timeout: float | None = None) -> Any: ...


class _ExtractionError(RuntimeError):
    """结果表或模型阶段/结构组不满足 M4 取数前提。"""


@dataclass(frozen=True)
class RequestRunResult:
    """一次完整批处理写出的文件与结果。"""

    request: ParsedRequest
    results: Mapping[str, EvalResult]
    response: Mapping[str, Any]
    response_path: Path
    progress_path: Path


def _safe_component(value: str) -> str:
    cleaned = _SAFE_PATH_CHARS.sub("_", str(value)).strip().rstrip(".")
    return cleaned or "case"


def _analysis_progress_probe(model_path: Path) -> Callable[[], tuple[Any, ...]]:
    """返回 MIDAS 分析输出快照；文件大小或修改时间变化即视为有进展。"""
    case_dir = model_path.parent

    def probe() -> tuple[Any, ...]:
        snapshot: list[tuple[str, int, int]] = []
        for name in _ANALYSIS_PROGRESS_FILES:
            try:
                stat = (case_dir / name).stat()
            except OSError:
                continue
            snapshot.append((name, int(stat.st_size), int(stat.st_mtime_ns)))
        return tuple(snapshot)

    return probe


def _analysis_completion_probe(
    model_path: Path,
    baseline: Sequence[tuple[Any, ...]],
) -> Callable[[], bool]:
    """分析输出已经写完（OUT 尾部出现总耗时、CA6 已生成）且不同于请求前。"""
    case_dir = model_path.parent
    baseline_map = {
        str(item[0]): (int(item[1]), int(item[2]))
        for item in baseline
        if len(item) >= 3
    }
    out_path = case_dir / "model.OUT"
    ca6_path = case_dir / "model.CA6"

    def probe() -> bool:
        try:
            out_stat = out_path.stat()
            ca6_stat = ca6_path.stat()
        except OSError:
            return False
        if out_stat.st_size <= 0 or ca6_stat.st_size <= 0:
            return False
        if baseline_map.get(out_path.name) == (
            int(out_stat.st_size), int(out_stat.st_mtime_ns)
        ):
            return False
        if baseline_map.get(ca6_path.name) == (
            int(ca6_stat.st_size), int(ca6_stat.st_mtime_ns)
        ):
            return False
        try:
            with out_path.open("rb") as stream:
                stream.seek(max(0, out_stat.st_size - 65536))
                tail = stream.read().decode("utf-8", "ignore")
        except OSError:
            return False
        return ANALYSIS_COMPLETION_MARKER in tail

    return probe


def _as_elements(value: Any) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        value = [value]
    elements: set[int] = set()
    for item in value:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number > 0:
            elements.add(number)
    return sorted(elements)


def _is_timeout(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "timeout" in text or "timed out" in text or "超时" in text


def _status_for_code(code: str) -> Status:
    if code == "INVALID_COORDINATE":
        return Status.INVALID_GEOMETRY
    if code in ("MODEL_REBUILD_FAILED", "LOAD_CASE_MISSING"):
        return Status.MODEL_NOT_READY
    if code == "SOLVER_FAILED":
        return Status.FEA_FAILED
    return Status.FEA_FAILED


def _failed_result(
    layout_id: str,
    status: Status,
    code: str,
    message: str,
    *,
    elapsed_s: float = 0.0,
    detail: str | None = None,
    recoverable: bool | None = None,
    stage_count: int | None = None,
    model_rebuild_success: bool | None = None,
    solver: str | None = None,
) -> EvalResult:
    diagnostics: dict[str, Any] = {"reason": str(message)}
    if detail:
        diagnostics["detail"] = str(detail)
    if recoverable is not None:
        diagnostics["recoverable"] = bool(recoverable)
    return EvalResult(
        layout_id=layout_id,
        status=status,
        metrics={},
        elapsed_s=round(float(elapsed_s), 3),
        diagnostics=diagnostics,
        error_code=code,
        stage_count=stage_count,
        model_rebuild_success=model_rebuild_success,
        solver=solver,
    )


def _task_error_for(exc: BaseException) -> dict[str, Any]:
    """把预检/基础设施异常翻译成 AnalysisResponse.error。"""

    raw_code = getattr(exc, "code", None)
    if isinstance(exc, ClientAbsent):
        code = "MODEL_REBUILD_FAILED"
        recoverable = True
    elif isinstance(exc, MapiProgressTimeout):
        code = "SOLVER_FAILED"
        recoverable = True
    elif isinstance(exc, LaunchEvalError):
        code = raw_code if isinstance(raw_code, str) else "UNKNOWN_ERROR"
        recoverable = exc.recoverable
    elif isinstance(exc, LaunchModelError):
        code = raw_code if isinstance(raw_code, str) else "MODEL_REBUILD_FAILED"
        recoverable = code != "INVALID_COORDINATE"
    elif isinstance(exc, (MapiModelError, MapiError)):
        code = "MODEL_REBUILD_FAILED"
        recoverable = True
    else:
        code = "UNKNOWN_ERROR"
        recoverable = True

    if code not in ERROR_CODES:
        code = "UNKNOWN_ERROR"
    message = str(exc) or type(exc).__name__
    return {
        "code": code,
        "message": message,
        "detail": type(exc).__name__,
        "recoverable": bool(recoverable),
    }


def _analysis_failure_text(payload: Any) -> str | None:
    """识别 MAPI 以 HTTP 200 返回的分析失败消息。"""

    if isinstance(payload, Mapping):
        error = payload.get("error") or payload.get("errors")
        if error:
            return str(error)
        message = payload.get("message")
        if isinstance(message, str):
            lower = message.lower()
            if ("fail" in lower or "error" in lower) and "complete" not in lower:
                return message
    elif isinstance(payload, str):
        lower = payload.lower()
        if ("fail" in lower or "error" in lower) and "complete" not in lower:
            return payload
    return None


class LaunchEvaluator:
    """逐案 M3 重建 + MIDAS 求解 + BeamStress 六项指标提取。"""

    def __init__(
        self,
        gateway: MapiEvaluationGateway,
        base_model: str | Path,
        *,
        profile: ModelLaunchProfile | None = None,
        run_dir: str | Path = "runs/launch_eval",
        case_root: str | Path | None = None,
        save_models: bool = True,
        analysis_timeout_s: float = DEFAULT_ANALYSIS_TIMEOUT_S,
        analysis_stall_timeout_s: float = DEFAULT_ANALYSIS_STALL_TIMEOUT_S,
        analysis_completion_settle_s: float = DEFAULT_ANALYSIS_COMPLETION_SETTLE_S,
        table_timeout_s: float = 600.0,
        solver: str = SOLVER_NAME,
    ) -> None:
        self.gateway = gateway
        self.base_model = Path(base_model).expanduser().resolve()
        self.profile = profile
        # MAPI ``/doc/open`` needs an absolute path.  A relative run_dir
        # would make the copied base model a relative path and MIDAS rejects
        # it with "The project is not opened".
        self.run_dir = Path(run_dir).expanduser().resolve()
        self.case_root = (
            Path(case_root).expanduser().resolve()
            if case_root is not None
            else None
        )
        self._base_fingerprint: str | None = None
        self.save_models = bool(save_models)
        self.analysis_timeout_s = float(analysis_timeout_s)
        self.analysis_stall_timeout_s = float(analysis_stall_timeout_s)
        self.analysis_completion_settle_s = float(analysis_completion_settle_s)
        self.table_timeout_s = float(table_timeout_s)
        self.solver = str(solver)

    # ------------------------------------------------------------ preflight
    def preflight(self) -> None:
        """检查基础模型可读、MAPI 连接可用、三组监控构件存在。"""

        if not self.base_model.is_file():
            raise LaunchEvalError(
                f"基础模型不存在：{self.base_model}",
                code="MODEL_REBUILD_FAILED", recoverable=True,
            )
        if self.base_model.suffix.lower() != ".mcb":
            raise LaunchEvalError(
                "M4 只接受 .mcb 基础模型，不接受 .mct",
                code="MODEL_REBUILD_FAILED", recoverable=True,
            )
        raw, _geometry = read_api_model(
            self.gateway,
            str(self._isolated_base_copy("preflight")),
        )
        groups = self._groups_by_name(raw)
        missing = [name for _, name in BRANCHES if not groups.get(name)]
        if missing:
            raise LaunchEvalError(
                "基础模型缺少 M4 需要的结构组或组为空：" + "、".join(missing),
                code="MODEL_REBUILD_FAILED", recoverable=True,
            )

    # --------------------------------------------------------------- single
    def evaluate_case(self, request: ParsedRequest, case: CaseRequest) -> EvalResult:
        """运行一个方案；单案错误转换成 EvalResult，任务级断连向上抛。"""

        started = time.perf_counter()
        layout_id = request.layout_of(case).layout_id()
        model_path = self._case_model_path(request.task_id, case.case_id)
        stage_count: int | None = None
        rebuild_success = False
        solver: str | None = None

        marker = self._load_analysis_marker(request, case, model_path)
        if marker is not None:
            log_event(f"复用已分析模型重取：{request.task_id}/{case.case_id}")
            try:
                return self._extract_saved_case(
                    request, case, marker, model_path, started
                )
            except ClientAbsent:
                raise
            except Exception as exc:  # noqa: BLE001 - 复用失败可回退完整重算
                if self._is_connection_error(exc):
                    raise
                log_event(
                    f"已分析模型重取失败，回退完整重算：{request.task_id}/{case.case_id}："
                    f"{type(exc).__name__}: {exc}"
                )
                self._invalidate_analysis_marker(
                    request.task_id, case.case_id
                )

        try:
            working_base = self._isolated_base_copy(
                f"{request.task_id}-{case.case_id}"
            )
            if self.save_models:
                model_path.parent.mkdir(parents=True, exist_ok=True)
            result = rebuild_launch_model_via_api(
                self.gateway,
                working_base,
                case.piers,
                profile=self.profile,
                launch_direction=request.launch_direction,
                output_model=model_path if self.save_models else None,
                verify_saved=self.save_models,
            )
            planning = getattr(result, "planning", None)
            trace_meta: dict[str, Any] | None = None
            if planning is not None:
                try:
                    trace_meta = trace_metadata_from_planning(planning)
                except Exception as exc:  # noqa: BLE001 - 轨迹失败不影响主流程
                    log_event(
                        f"生成 MetricTrace 元数据失败（{case.case_id}）："
                        f"{type(exc).__name__}: {exc}"
                    )
            rebuild_success = True
            stage_count = len(result.stage_names)
        except ClientAbsent:
            raise
        except LaunchModelError as exc:
            code = exc.code if exc.code in ERROR_CODES else "MODEL_REBUILD_FAILED"
            return _failed_result(
                layout_id, _status_for_code(code), code, str(exc),
                elapsed_s=time.perf_counter() - started,
                detail=exc.detail,
                recoverable=code != "INVALID_COORDINATE",
                model_rebuild_success=False,
            )
        except MapiModelError as exc:
            return _failed_result(
                layout_id, Status.MODEL_NOT_READY, "MODEL_REBUILD_FAILED",
                str(exc), elapsed_s=time.perf_counter() - started,
                recoverable=True, model_rebuild_success=False,
            )
        except MapiError as exc:
            return _failed_result(
                layout_id, Status.MODEL_NOT_READY, "MODEL_REBUILD_FAILED",
                str(exc), elapsed_s=time.perf_counter() - started,
                recoverable=True, model_rebuild_success=False,
            )
        except Exception as exc:
            return _failed_result(
                layout_id, Status.MODEL_NOT_READY, "UNKNOWN_ERROR",
                f"{type(exc).__name__}: {exc}",
                elapsed_s=time.perf_counter() - started,
                recoverable=True, model_rebuild_success=False,
            )

        # 分析前必须先保存模型（save_models 默认打开）；避免 MIDAS 弹保存框。
        try:
            progress_probe = _analysis_progress_probe(model_path)
            completion_probe = _analysis_completion_probe(
                model_path, progress_probe()
            )
            response = self.gateway.analyse(
                timeout=self.analysis_timeout_s,
                progress_probe=progress_probe,
                stall_timeout_s=self.analysis_stall_timeout_s,
                completion_probe=completion_probe,
                completion_settle_s=self.analysis_completion_settle_s,
            )
            failure = _analysis_failure_text(response)
            if failure:
                return _failed_result(
                    layout_id, Status.FEA_FAILED, "SOLVER_FAILED", failure,
                    elapsed_s=time.perf_counter() - started,
                    recoverable=False, stage_count=stage_count,
                    model_rebuild_success=True, solver=self.solver,
                )
            solver = self.solver
            self._write_analysis_marker(
                request, case, model_path, tuple(result.stage_names), solver,
                trace_meta=trace_meta,
            )
        except (ClientAbsent, MapiProgressTimeout):
            raise
        except MapiError as exc:
            return _failed_result(
                layout_id,
                Status.TIMEOUT if _is_timeout(exc) else Status.FEA_FAILED,
                "SOLVER_FAILED", str(exc),
                elapsed_s=time.perf_counter() - started,
                recoverable=_is_timeout(exc), stage_count=stage_count,
                model_rebuild_success=True, solver=self.solver,
            )
        except Exception as exc:
            return _failed_result(
                layout_id, Status.FEA_FAILED, "UNKNOWN_ERROR",
                f"{type(exc).__name__}: {exc}",
                elapsed_s=time.perf_counter() - started,
                recoverable=True, stage_count=stage_count,
                model_rebuild_success=True, solver=self.solver,
            )

        try:
            raw = MapiRawModel.read(self.gateway)
            metrics, stage_count, stage_metrics = self._collect_metrics(
                raw, tuple(result.stage_names), timeout_s=self.table_timeout_s,
            )
        except ClientAbsent:
            raise
        except _ExtractionError as exc:
            return _failed_result(
                layout_id, Status.FEA_FAILED, "RESULT_EXTRACT_FAILED",
                str(exc), elapsed_s=time.perf_counter() - started,
                recoverable=False, stage_count=stage_count,
                model_rebuild_success=True, solver=solver,
            )
        except MapiError as exc:
            text = str(exc).lower()
            missing_load = "load case" in text or "loadcase" in text or "荷载工况" in text
            return _failed_result(
                layout_id, Status.FEA_FAILED,
                "LOAD_CASE_MISSING" if missing_load else "RESULT_EXTRACT_FAILED",
                str(exc), elapsed_s=time.perf_counter() - started,
                recoverable=True, stage_count=stage_count,
                model_rebuild_success=True, solver=solver,
            )
        except Exception as exc:
            return _failed_result(
                layout_id, Status.FEA_FAILED, "RESULT_EXTRACT_FAILED",
                f"{type(exc).__name__}: {exc}",
                elapsed_s=time.perf_counter() - started,
                recoverable=True, stage_count=stage_count,
                model_rebuild_success=True, solver=solver,
            )

        missing = [key for key in REQUIRED_METRICS if key not in metrics]
        if missing:
            return _failed_result(
                layout_id, Status.FEA_FAILED, "RESULT_EXTRACT_FAILED",
                "分析成功但未取出全部六项应力指标：" + "、".join(missing),
                elapsed_s=time.perf_counter() - started,
                recoverable=False, stage_count=stage_count,
                model_rebuild_success=True, solver=solver,
            )
        trace_line = self._trace_line_for_case(
            request, case, trace_meta, stage_metrics, metrics
        )
        return EvalResult(
            layout_id=layout_id,
            status=Status.OK,
            metrics=metrics,
            elapsed_s=round(time.perf_counter() - started, 3),
            stage_count=stage_count,
            model_rebuild_success=True,
            solver=solver,
            metric_trace=trace_line,
        )

    # ------------------------------------------------------------- internals
    def _case_dir(self, task_id: str, case_id: str) -> Path:
        root = self.case_root if self.case_root is not None else self.run_dir
        return (
            root
            / _safe_component(task_id)
            / _safe_component(case_id)
        )

    def _case_model_path(self, task_id: str, case_id: str) -> Path:
        return self._case_dir(task_id, case_id) / "model.mcb"

    def _analysis_marker_path(self, task_id: str, case_id: str) -> Path:
        return self._case_dir(task_id, case_id) / "analysis.json"

    def _base_hash(self) -> str:
        if self._base_fingerprint is None:
            try:
                self._base_fingerprint = base_model_fingerprint(self.base_model)
            except OSError:
                return ""
        return self._base_fingerprint

    def _write_analysis_marker(
        self,
        request: ParsedRequest,
        case: CaseRequest,
        model_path: Path,
        stage_names: Sequence[str],
        solver: str,
        *,
        trace_meta: Mapping[str, Any] | None = None,
    ) -> None:
        if not self.save_models:
            return
        base_fp = self._base_hash()
        if not base_fp:
            return
        marker = {
            "schema": ANALYSIS_MARKER_SCHEMA,
            "task_id": request.task_id,
            "case_id": case.case_id,
            "layout_id": request.layout_of(case).layout_id(),
            "request_fingerprint": request_fingerprint(request),
            "base_model_fingerprint": base_fp,
            "stage_names": [str(name) for name in stage_names],
            "model_path": str(model_path.resolve()),
            "solver": solver,
            "completed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        if trace_meta is not None:
            marker["metric_trace"] = dict(trace_meta)
        try:
            write_json(self._analysis_marker_path(request.task_id, case.case_id), marker)
        except Exception as exc:  # noqa: BLE001 - 标记失败不影响本次求解
            log_event(f"写分析完成标记失败（{case.case_id}）：{type(exc).__name__}: {exc}")

    def _load_analysis_marker(
        self,
        request: ParsedRequest,
        case: CaseRequest,
        model_path: Path,
    ) -> dict[str, Any] | None:
        if not self.save_models:
            return None
        marker_path = self._analysis_marker_path(request.task_id, case.case_id)
        if not marker_path.is_file():
            return None
        try:
            marker = json.loads(marker_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(marker, dict):
            return None
        base_fp = self._base_hash()
        if not base_fp:
            return None
        if marker.get("schema") != ANALYSIS_MARKER_SCHEMA:
            return None
        if marker.get("task_id") != request.task_id:
            return None
        if marker.get("case_id") != case.case_id:
            return None
        if marker.get("layout_id") != request.layout_of(case).layout_id():
            return None
        if marker.get("request_fingerprint") != request_fingerprint(request):
            return None
        if marker.get("base_model_fingerprint") != base_fp:
            return None
        marker_model = str(marker.get("model_path") or "")
        if not marker_model or Path(marker_model).resolve() != model_path.resolve():
            return None
        stage_names = marker.get("stage_names")
        if (
            not isinstance(stage_names, list)
            or not stage_names
            or not all(isinstance(name, str) and name.strip() for name in stage_names)
        ):
            return None
        if not model_path.is_file():
            return None
        ca6_path = model_path.with_suffix(".CA6")
        try:
            if not ca6_path.is_file() or ca6_path.stat().st_size <= 0:
                return None
        except OSError:
            return None
        return marker

    def _invalidate_analysis_marker(self, task_id: str, case_id: str) -> None:
        try:
            self._analysis_marker_path(task_id, case_id).unlink()
        except OSError:
            pass

    @staticmethod
    def _is_connection_error(exc: BaseException) -> bool:
        if isinstance(exc, ClientAbsent):
            return True
        text = f"{type(exc).__name__}: {exc}".lower()
        return any(marker in text for marker in CLIENT_LOSS_MARKERS)

    def _extract_saved_case(
        self,
        request: ParsedRequest,
        case: CaseRequest,
        marker: dict[str, Any],
        model_path: Path,
        started: float,
    ) -> EvalResult:
        stage_names = tuple(str(name) for name in marker["stage_names"])
        self.gateway.open_model(str(model_path))
        raw = MapiRawModel.read(self.gateway)
        metrics, stage_count, stage_metrics = self._collect_metrics(
            raw, stage_names, timeout_s=self.table_timeout_s
        )
        missing = [key for key in REQUIRED_METRICS if key not in metrics]
        if missing:
            raise _ExtractionError(
                "复用已分析模型时缺少六项应力指标：" + "、".join(missing)
            )
        trace_line = self._trace_line_for_case(
            request, case, marker.get("metric_trace"), stage_metrics, metrics
        )
        return EvalResult(
            layout_id=request.layout_of(case).layout_id(),
            status=Status.OK,
            metrics=metrics,
            elapsed_s=round(time.perf_counter() - started, 3),
            diagnostics={"reused_analysis": True},
            stage_count=stage_count,
            model_rebuild_success=True,
            solver=str(marker.get("solver") or self.solver),
            metric_trace=trace_line,
        )

    @staticmethod
    def _trace_line_for_case(
        request: ParsedRequest,
        case: CaseRequest,
        trace_meta: Any,
        stage_metrics: Mapping[str, Mapping[str, MetricValue]],
        metrics: Mapping[str, MetricValue],
    ) -> dict[str, Any] | None:
        """按已取回的逐阶段指标生成 MetricTrace 行；失败只记日志不影响主响应。"""
        if not isinstance(trace_meta, Mapping):
            return None
        try:
            line = build_trace_line(request.task_id, case, trace_meta, stage_metrics)
        except Exception as exc:  # noqa: BLE001 - 旁路失败不能阻断主响应
            log_event(
                f"生成 MetricTrace 失败（{case.case_id}）："
                f"{type(exc).__name__}: {exc}"
            )
            return None
        if line is None:
            return None
        try:
            for key, trace_value, main_value in trace_exceeds_main(line, metrics):
                log_event(
                    f"MetricTrace envelope 超过主响应（{case.case_id}，{key}："
                    f"轨迹 {trace_value} > 主响应 {main_value}），请核查"
                )
        except Exception as exc:  # noqa: BLE001 - 仅日志提示
            log_event(
                f"MetricTrace 与主响应核对失败（{case.case_id}）："
                f"{type(exc).__name__}: {exc}"
            )
        return line

    def _isolated_base_copy(self, label: str) -> Path:
        """每次打开 MIDAS 前复制一份基础模型，避免 MIDAS 自动保存污染原文件。"""
        directory = self.run_dir / "_base_copies"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{_safe_component(label)}-{uuid.uuid4().hex}.mcb"
        shutil.copy2(self.base_model, target)
        return target

    @staticmethod
    def _groups_by_name(raw: MapiRawModel) -> dict[str, list[int]]:
        result: dict[str, list[int]] = {}
        for item in raw.groups.values():
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("NAME", "")).strip()
            if not name:
                continue
            result.setdefault(name, []).extend(_as_elements(item.get("E_LIST")))
        return {name: sorted(set(values)) for name, values in result.items()}

    def _collect_metrics(
        self,
        raw: MapiRawModel,
        expected_stage_names: Sequence[str],
        *,
        timeout_s: float,
    ) -> tuple[dict[str, MetricValue], int, dict[str, dict[str, MetricValue]]]:
        stages = raw.stage_records()
        stage_names: list[str] = []
        stage_index: dict[str, int] = {}
        for stage in stages:
            name = str(stage.get("NAME", "")).strip()
            try:
                number = int(stage.get("NO", 0) or 0)
            except (TypeError, ValueError):
                number = 0
            if not name or number <= 0:
                raise _ExtractionError("模型施工阶段名称或编号不合法")
            if name in stage_index:
                raise _ExtractionError(f"模型存在重复施工阶段名称：{name}")
            stage_names.append(name)
            stage_index[name] = number
        if not stage_names:
            raise _ExtractionError("分析后的模型没有施工阶段")

        expected = [str(name).strip() for name in expected_stage_names]
        if len(expected) != len(stage_names) or set(expected) != set(stage_names):
            raise _ExtractionError(
                "分析后模型的施工阶段与 M3 重建阶段不一致："
                f"M3={expected}，当前={stage_names}"
            )

        all_groups = self._groups_by_name(raw)
        metrics: dict[str, MetricValue] = {}
        stage_metrics: dict[str, dict[str, MetricValue]] = {
            name: {} for name in stage_names
        }
        for branch, group_name in BRANCHES:
            elements = all_groups.get(group_name)
            if not elements:
                raise _ExtractionError(f"结果表所需结构组缺失或为空：{group_name}")
            argument = {
                "TABLE_NAME": TABLE_STRESS,
                "TABLE_TYPE": "BEAMSTRESS",
                "NODE_ELEMS": {"KEYS": elements},
                "LOAD_CASE_NAMES": [LOAD_CASE],
                "OPT_CS": True,
            }
            payload = self._post_table_after_analysis(
                argument, timeout_s=timeout_s
            )
            rows = beam_stress_rows(payload, TABLE_STRESS)
            stage_rows = [
                row for row in rows
                if str(row.get("Stage", "")).strip() in stage_index
            ]
            if not stage_rows:
                raise _ExtractionError(f"{group_name} 的 BeamStress 结果为空")

            seen = {str(row.get("Stage", "")).strip() for row in stage_rows}
            missing_stages = sorted(set(stage_index) - seen)
            if missing_stages:
                preview = "、".join(missing_stages[:5])
                raise _ExtractionError(
                    f"{group_name} 的 BeamStress 缺少阶段结果：{preview}"
                )

            rows_by_stage: dict[str, list[dict[str, Any]]] = {
                name: [] for name in stage_names
            }
            for row in stage_rows:
                rows_by_stage[str(row.get("Stage", "")).strip()].append(row)
            for stage_name in stage_names:
                subset = rows_by_stage[stage_name]
                combined_at = aggregate_max_abs(
                    subset, COMBINED_STRESS_COMPONENTS,
                    stage_index=stage_index, scale=STRESS_TO_MPA,
                )
                shear_at = aggregate_max_abs(
                    subset, SHEAR_STRESS_COMPONENTS,
                    stage_index=stage_index, scale=STRESS_TO_MPA,
                )
                if combined_at is not None:
                    stage_metrics[stage_name][
                        f"{branch}.combined_stress_max_abs_mpa"
                    ] = combined_at
                if shear_at is not None:
                    stage_metrics[stage_name][
                        f"{branch}.shear_stress_max_abs_mpa"
                    ] = shear_at

            combined = aggregate_max_abs(
                stage_rows, COMBINED_STRESS_COMPONENTS,
                stage_index=stage_index, scale=STRESS_TO_MPA,
            )
            shear = aggregate_max_abs(
                stage_rows, SHEAR_STRESS_COMPONENTS,
                stage_index=stage_index, scale=STRESS_TO_MPA,
            )
            if combined is None:
                raise _ExtractionError(f"{group_name} 缺少组合应力列")
            if shear is None:
                raise _ExtractionError(f"{group_name} 缺少剪应力列")
            metrics[f"{branch}.combined_stress_max_abs_mpa"] = combined
            metrics[f"{branch}.shear_stress_max_abs_mpa"] = shear

        return metrics, len(stage_names), stage_metrics

    def _post_table_after_analysis(
        self, argument: Mapping[str, Any], *, timeout_s: float,
    ) -> Any:
        """Wait for an asynchronous /doc/Anal result before reading tables."""
        deadline = time.monotonic() + min(
            float(timeout_s), ANALYSIS_RESULT_WAIT_S
        )
        while True:
            try:
                return self.gateway.post_table(
                    dict(argument), timeout=timeout_s
                )
            except MapiError as exc:
                message = str(exc).lower()
                if (
                    "no analysis result" not in message
                    and "没有分析结果" not in message
                ) or time.monotonic() >= deadline:
                    raise
                time.sleep(ANALYSIS_RESULT_RETRY_S)


def _progress_states(request: ParsedRequest) -> list[dict[str, Any]]:
    return [
        {"case_id": case.case_id, "status": "queued", "elapsed_s": 0.0}
        for case in request.cases
    ]


def _write_progress(path: Path, task_id: str,
                    states: Sequence[Mapping[str, Any]]) -> None:
    write_json(path, build_progress_payload(task_id, states))


def _cleanup_task_scratch(
    task_id: str,
    case_ids: Sequence[str],
    roots: Sequence[str | Path | None],
    *,
    log: Callable[[str], None] | None = None,
) -> tuple[int, int]:
    """终态响应落盘后删除本任务的 MIDAS 求解临时文件 ``model.CA6``。

    只清理最终响应已经写出的任务；取消、断线等待等未完成任务的缓存保留，
    供同一 task_id 断点续算。``model.mcb``、``analysis.json`` 和其他文件
    一律保留。清理失败只记日志，不影响最终响应。
    """

    def announce(message: str) -> None:
        if log is None:
            return
        try:
            log(message)
        except Exception:  # noqa: BLE001 - 清理日志不能影响任务结果
            pass

    resolved_roots: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        if root is None:
            continue
        try:
            resolved = Path(root).expanduser().resolve()
        except (OSError, RuntimeError) as exc:
            announce(f"跳过无效的 MIDAS 临时目录：{root}：{exc}")
            continue
        key = str(resolved).casefold()
        if key in seen:
            continue
        seen.add(key)
        resolved_roots.append(resolved)

    removed = 0
    freed_bytes = 0
    for root in resolved_roots:
        task_root = root / safe_component(task_id)
        for case_id in case_ids:
            scratch = (
                task_root / safe_component(case_id) / "model.CA6"
            )
            try:
                size = scratch.stat().st_size
                scratch.unlink()
            except FileNotFoundError:
                continue
            except OSError as exc:
                announce(
                    "清理 MIDAS 临时求解文件失败（不影响任务结果）："
                    f"{scratch}：{type(exc).__name__}: {exc}"
                )
                continue
            removed += 1
            freed_bytes += int(size)

    if removed:
        if freed_bytes >= 1024 ** 3:
            size_text = f"{freed_bytes / (1024 ** 3):.2f} GB"
        else:
            size_text = f"{freed_bytes / (1024 ** 2):.1f} MB"
        announce(
            f"已清理任务 {task_id} 的 MIDAS 临时求解文件 {removed} 个，"
            f"释放 {size_text}"
        )
    return removed, freed_bytes


def run_analysis_request(
    request: ParsedRequest | Mapping[str, Any] | str | Path,
    evaluator: LaunchEvaluator,
    *,
    exchange_dir: str | Path = "runs/exchange",
    on_progress: Callable[[int, int, EvalResult], None] | None = None,
) -> RequestRunResult:
    """执行完整请求并写出进度边车与最终 AnalysisResponse。

    请求可解析时，任务级失败也会写最终响应（顶层 error，所有未完成 case
    标记失败）；请求本身无法解析、或最终响应已经存在时直接抛错。
    """

    parsed = (
        request if isinstance(request, ParsedRequest)
        else parse_analysis_request(request)
    )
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
        log_event(f"初始化 MetricTrace 文件失败：{type(exc).__name__}: {exc}")

    states = _progress_states(parsed)
    _write_progress(progress_path, parsed.task_id, states)
    state_by_id = {str(item["case_id"]): item for item in states}
    results: dict[str, EvalResult] = {}

    def mark(case_id: str, status: str, elapsed_s: float = 0.0) -> None:
        state = state_by_id[case_id]
        state["status"] = status
        state["elapsed_s"] = round(float(elapsed_s), 3)

    def fill_failures(error_code: str, message: str, *,
                      recoverable: bool = True) -> None:
        for case in parsed.cases:
            if case.case_id in results:
                continue
            mark(case.case_id, "failed", 0.0)
            results[case.case_id] = _failed_result(
                parsed.layout_of(case).layout_id(),
                _status_for_code(error_code),
                error_code,
                message,
                recoverable=recoverable,
            )

    task_error: dict[str, Any] | None = None
    try:
        evaluator.preflight()
    except Exception as exc:
        task_error = _task_error_for(exc)
        fill_failures(
            task_error["code"], task_error["message"],
            recoverable=bool(task_error["recoverable"]),
        )

    if task_error is None:
        total = len(parsed.cases)
        for index, case in enumerate(parsed.cases, start=1):
            mark(case.case_id, "running", 0.0)
            _write_progress(progress_path, parsed.task_id, states)
            try:
                result = evaluator.evaluate_case(parsed, case)
                results[case.case_id] = result
                if result.ok and result.metric_trace is not None and trace_path is not None:
                    try:
                        append_trace_line(trace_path, result.metric_trace)
                    except Exception as exc:  # noqa: BLE001 - 轨迹失败不能阻断主响应
                        log_event(
                            f"追加 MetricTrace 失败（{case.case_id}）："
                            f"{type(exc).__name__}: {exc}"
                        )
                mark(
                    case.case_id,
                    "success" if result.ok else "failed",
                    result.elapsed_s,
                )
            except (ClientAbsent, MapiProgressTimeout) as exc:
                task_error = _task_error_for(exc)
                mark(case.case_id, "failed", 0.0)
                results[case.case_id] = _failed_result(
                    parsed.layout_of(case).layout_id(),
                    _status_for_code(task_error["code"]),
                    task_error["code"], task_error["message"],
                    recoverable=bool(task_error["recoverable"]),
                )
                fill_failures(
                    task_error["code"], task_error["message"],
                    recoverable=bool(task_error["recoverable"]),
                )
            except Exception as exc:
                result = _failed_result(
                    parsed.layout_of(case).layout_id(),
                    Status.FEA_FAILED, "UNKNOWN_ERROR",
                    f"{type(exc).__name__}: {exc}",
                    recoverable=True, solver=SOLVER_NAME,
                )
                results[case.case_id] = result
                mark(case.case_id, "failed", result.elapsed_s)
            _write_progress(progress_path, parsed.task_id, states)
            if on_progress is not None:
                on_progress(index, total, results[case.case_id])
            if task_error is not None:
                break

    if task_error is not None:
        fill_failures(
            task_error["code"], task_error["message"],
            recoverable=bool(task_error["recoverable"]),
        )

    _write_progress(progress_path, parsed.task_id, states)
    response = build_analysis_response(parsed, results, error=task_error)
    parse_analysis_response(response)
    if response_path.exists():
        raise LaunchEvalError(
            f"最终响应在运行期间被其他进程写出，拒绝覆盖：{response_path}",
            code="FINAL_RESPONSE_EXISTS", recoverable=True,
        )
    write_json(response_path, response)
    scratch_root = getattr(evaluator, "case_root", None)
    if scratch_root is None:
        scratch_root = getattr(evaluator, "run_dir", None)
    _cleanup_task_scratch(
        parsed.task_id,
        [case.case_id for case in parsed.cases],
        (scratch_root,),
        log=log_event,
    )
    return RequestRunResult(
        request=parsed,
        results=results,
        response=response,
        response_path=response_path,
        progress_path=progress_path,
    )


__all__ = [
    "BRANCHES",
    "DEFAULT_ANALYSIS_STALL_TIMEOUT_S",
    "DEFAULT_ANALYSIS_TIMEOUT_S",
    "LaunchEvalError",
    "LaunchEvaluator",
    "MapiEvaluationGateway",
    "RequestRunResult",
    "run_analysis_request",
]
