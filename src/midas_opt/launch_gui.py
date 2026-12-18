# -*- coding: utf-8 -*-
"""A/B 联调界面使用的模型校验和后台 M4 执行器。"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PyQt5.QtCore import QObject, QThread, pyqtSignal

from .exchange import (
    parse_analysis_request,
    request_filename,
    response_filename,
)
from .launch_eval import (
    LaunchEvalError,
    LaunchEvaluator,
    RequestRunResult,
    run_analysis_request,
)
from .launch_geometry import ModelLaunchProfile
from .mapi_client import MapiClient
from .mapi_model import HttpMapiGateway
from .midas_session import get_midas_session, log_event

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EXCHANGE_DIR = PROJECT_ROOT / "runs" / "exchange"
DEFAULT_RUN_DIR = PROJECT_ROOT / "runs" / "launch_eval"


def _absolute_path(value: str | Path, base: Path = PROJECT_ROOT) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = base / path
    return path.resolve()


def resolve_model_path(text: str | Path | None) -> Path:
    """校验用户输入/选择的 .mcb 基础模型，返回绝对路径。"""
    raw = str(text or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()
    if not raw:
        raise ValueError("请先选择或输入基础 .mcb 模型文件")
    path = _absolute_path(raw)
    if not path.is_file():
        raise ValueError(f"基础模型文件不存在：{path}")
    if path.suffix.lower() != ".mcb":
        raise ValueError(f"M4 只接受 .mcb 基础模型，当前为：{path.name}")
    return path


def execute_m4_task(
    task_id: str,
    model_path: str | Path,
    exchange_dir: str | Path | None = None,
    *,
    mapi_session=None,
    run_dir: str | Path | None = None,
    save_models: bool = True,
    analysis_timeout_s: float = 3600.0,
    table_timeout_s: float = 600.0,
    progress: Callable[[str], None] | None = None,
) -> RequestRunResult:
    """对一个交换目录中的任务执行 M4。

    先校验请求/模型和基础模型可读，再调用评估器预检；预检失败不会写出
    最终失败响应，方便用户修正连接后重试同一任务。预检通过后执行标准
    ``run_analysis_request``，进度边车和最终响应格式保持不变。
    """
    task_id = str(task_id or "").strip()
    if not task_id:
        raise ValueError("未选择监视任务")
    exchange = _absolute_path(exchange_dir) if exchange_dir else DEFAULT_EXCHANGE_DIR
    request_path = exchange / request_filename(task_id)
    if not request_path.is_file():
        raise ValueError(f"请求文件不存在：{request_path}")

    request = parse_analysis_request(request_path)
    if request.task_id != task_id:
        raise ValueError(
            f"请求文件与监视任务号不一致：{request_path.name} 中 task_id={request.task_id}"
        )
    final_path = exchange / response_filename(request.task_id)
    if final_path.exists():
        raise LaunchEvalError(
            f"最终响应已存在，拒绝覆盖：{final_path}；重算请使用新的 task_id",
            code="FINAL_RESPONSE_EXISTS",
            recoverable=True,
        )

    base_model = resolve_model_path(model_path)
    profile = ModelLaunchProfile.load(base_model)
    session = mapi_session or get_midas_session()
    try:
        config = session.ensure_connected()
    except Exception as exc:
        log_event(f"M4 启动前准备 MIDAS 失败：{exc}")
        raise
    client = MapiClient(config)
    evaluator = LaunchEvaluator(
        HttpMapiGateway(client),
        base_model,
        profile=profile,
        run_dir=_absolute_path(run_dir) if run_dir else DEFAULT_RUN_DIR,
        save_models=save_models,
        analysis_timeout_s=analysis_timeout_s,
        table_timeout_s=table_timeout_s,
    )
    evaluator.preflight()

    def on_progress(index: int, total: int, result) -> None:
        if progress is None:
            return
        case = request.cases[index - 1]
        state = "ok" if result.ok else (result.error_code or result.status.value)
        progress(f"[{index}/{total}] {case.case_id}: {state} ({result.elapsed_s:.1f}s)")

    return run_analysis_request(
        request,
        evaluator,
        exchange_dir=exchange,
        on_progress=on_progress,
    )


class M4RunWorker(QThread):
    """在界面线程外执行 M4，避免长时间求解阻塞 Qt 事件循环。"""

    log = pyqtSignal(str)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        task_id: str,
        model_path: str | Path,
        exchange_dir: str | Path,
        *,
        run_dir: str | Path | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.task_id = str(task_id)
        self.model_path = str(model_path)
        self.exchange_dir = str(exchange_dir)
        self.run_dir = str(run_dir) if run_dir is not None else None

    def run(self) -> None:  # noqa: D401 - QThread API
        self.log.emit(
            f"开始 M4 计算：任务 {self.task_id}，模型 {Path(self.model_path).name}"
        )
        try:
            outcome = execute_m4_task(
                self.task_id,
                self.model_path,
                self.exchange_dir,
                run_dir=self.run_dir,
                progress=self.log.emit,
            )
        except Exception as exc:  # noqa: BLE001 - 任务级错误统一转给界面
            message = str(exc) or type(exc).__name__
            self.log.emit(f"M4 计算失败：{message}")
            self.failed.emit(message)
            return

        status = outcome.response.get("status", "")
        self.log.emit(
            f"M4 计算结束：status={status}，响应={outcome.response_path.name}，"
            f"进度={outcome.progress_path.name}"
        )
        self.completed.emit(outcome)


class MidasPrepareWorker(QThread):
    """模型上传后后台启动/连接 MIDAS 并打开模型，供后续计算复用。"""

    log = pyqtSignal(str)
    completed = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, model_path: str | Path, *, parent=None) -> None:
        super().__init__(parent)
        self.model_path = str(model_path)

    def run(self) -> None:  # noqa: D401 - QThread API
        self.log.emit("正在准备 MIDAS 并打开模型...")
        try:
            get_midas_session().prepare_model(self.model_path)
        except Exception as exc:  # noqa: BLE001 - 按钮状态/错误提示统一交给界面
            message = str(exc) or type(exc).__name__
            log_event(f"上传模型后准备 MIDAS 失败：{message}")
            self.log.emit(message)
            self.failed.emit(message)
        else:
            self.log.emit("MIDAS 已就绪，模型已打开")
            self.completed.emit(self.model_path)


class M4AutoRunner(QObject):
    """串行管理后台 M4 任务；界面只用模型选择来准备，不暴露运行按钮。"""

    started = pyqtSignal(str)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)
    busy_changed = pyqtSignal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._worker: M4RunWorker | None = None

    @property
    def busy(self) -> bool:
        return self._worker is not None

    def start(
        self,
        task_id: str,
        exchange_dir: str | Path,
        model_path: str | Path,
    ) -> bool:
        if self.busy:
            self.failed.emit("上一批 M4 计算尚未结束，请等待完成后再生成。")
            return False
        try:
            model = resolve_model_path(model_path)
        except Exception as exc:  # noqa: BLE001 - 文件/后缀错误
            self.failed.emit(str(exc))
            return False

        worker = M4RunWorker(
            task_id, model, exchange_dir, run_dir=DEFAULT_RUN_DIR, parent=self,
        )
        self._worker = worker
        worker.completed.connect(self.completed.emit)
        worker.failed.connect(self.failed.emit)
        worker.finished.connect(self._on_finished)
        worker.finished.connect(worker.deleteLater)
        self.busy_changed.emit(True)
        try:
            worker.start()
        except Exception as exc:  # noqa: BLE001 - 启动线程失败
            self._worker = None
            worker.deleteLater()
            self.busy_changed.emit(False)
            self.failed.emit(str(exc) or type(exc).__name__)
            return False
        self.started.emit(str(task_id))
        return True

    def _on_finished(self) -> None:
        self._worker = None
        self.busy_changed.emit(False)

    def wait(self) -> None:
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.wait()


__all__ = [
    "DEFAULT_EXCHANGE_DIR",
    "DEFAULT_RUN_DIR",
    "PROJECT_ROOT",
    "MidasPrepareWorker",
    "M4AutoRunner",
    "M4RunWorker",
    "execute_m4_task",
    "resolve_model_path",
]
