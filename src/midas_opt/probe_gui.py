# -*- coding: utf-8 -*-
"""A 侧独立窗口：探测本机可并行运行的 MIDAS 实例数。"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ._runtime import runtime_paths
from .performance_probe import (
    DEFAULT_LAUNCH_TIMEOUT_S,
    DEFAULT_MAX_WORKERS,
    DEFAULT_MODEL_PATH,
    DEFAULT_PROBE_DIR,
    DEFAULT_ROUNDS,
    DEFAULT_SOLVE_TIMEOUT_S,
    MAX_ROUNDS,
    MAX_WORKERS_LIMIT,
    detect_midas_processes,
    load_latest_probe_result,
    run_performance_probe,
    run_quick_probe,
)

PROJECT_ROOT = runtime_paths.data_dir()


class PerformanceProbeWorker(QThread):
    """在界面线程外运行探测，避免启动/求解阻塞 Qt 事件循环。"""

    progress = pyqtSignal(str)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        model_path: str | Path,
        *,
        mode: str = "quick",
        max_workers: int = DEFAULT_MAX_WORKERS,
        rounds: int = DEFAULT_ROUNDS,
        launch_timeout_s: float = DEFAULT_LAUNCH_TIMEOUT_S,
        solve_timeout_s: float = DEFAULT_SOLVE_TIMEOUT_S,
        output_dir: str | Path = DEFAULT_PROBE_DIR,
        run_dir: str | Path | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.model_path = str(model_path)
        self.mode = str(mode)
        self.max_workers = int(max_workers)
        self.rounds = int(rounds)
        self.launch_timeout_s = float(launch_timeout_s)
        self.solve_timeout_s = float(solve_timeout_s)
        self.output_dir = str(output_dir)
        self.run_dir = str(run_dir) if run_dir is not None else None
        self._cancel_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:  # noqa: D401 - QThread API
        try:
            if self.mode == "deep":
                result = run_performance_probe(
                    self.model_path,
                    max_workers=self.max_workers,
                    rounds=self.rounds,
                    launch_timeout_s=self.launch_timeout_s,
                    solve_timeout_s=self.solve_timeout_s,
                    output_dir=self.output_dir,
                    run_dir=self.run_dir,
                    cancel_event=self._cancel_event,
                    progress=self.progress.emit,
                )
            else:
                result = run_quick_probe(
                    self.model_path,
                    max_workers=self.max_workers,
                    output_dir=self.output_dir,
                    progress=self.progress.emit,
                )
        except Exception as exc:  # noqa: BLE001 - 统一转给界面
            self.failed.emit(str(exc) or type(exc).__name__)
            return
        self.completed.emit(result)


def _display(value: Any, suffix: str = "") -> str:
    if isinstance(value, (int, float)):
        return f"{float(value):.1f}{suffix}"
    return "-"


def _error_summary(errors: Any) -> str:
    if not isinstance(errors, list) or not errors:
        return ""
    item = errors[0]
    if not isinstance(item, dict):
        return str(item)[:220]
    kind = item.get("kind") or item.get("phase") or "error"
    message = str(item.get("message") or "")
    return f"{kind}: {message}"[:240]


class PerformanceProbeWindow(QWidget):
    """界面入口：输入模型和最大并发，开始/取消探测，手动刷新最新结果。"""

    def __init__(
        self,
        *,
        model_path: str | Path | None = None,
        max_workers: int = DEFAULT_MAX_WORKERS,
        output_dir: str | Path = DEFAULT_PROBE_DIR,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._output_dir = Path(output_dir).expanduser().resolve()
        self._worker: PerformanceProbeWorker | None = None
        self.setWindowTitle("MIDAS 并行能力探测")
        self.resize(1080, 760)
        self._build_ui(
            model_path if model_path is not None else DEFAULT_MODEL_PATH,
            max_workers,
        )
        self._refresh()

    def _build_ui(self, model_path: str | Path, max_workers: int) -> None:
        root = QVBoxLayout(self)

        form = QFormLayout()
        model_row = QHBoxLayout()
        self.ed_model = QLineEdit(str(model_path))
        self.b_browse = QPushButton("选择 .mcb")
        self.b_browse.clicked.connect(self._browse_model)
        model_row.addWidget(self.ed_model, 1)
        model_row.addWidget(self.b_browse)
        form.addRow("探测模型", model_row)

        self.cb_mode = QComboBox()
        self.cb_mode.addItem("快速估算（约1秒）", "quick")
        self.cb_mode.addItem("深度实测（数分钟）", "deep")
        self.cb_mode.currentIndexChanged.connect(self._on_mode_changed)
        form.addRow("探测方式", self.cb_mode)

        self.sp_max_workers = QSpinBox()
        self.sp_max_workers.setRange(1, MAX_WORKERS_LIMIT)
        self.sp_max_workers.setValue(max(1, min(MAX_WORKERS_LIMIT, int(max_workers))))
        self.sp_max_workers.setToolTip("最多测试到多少个并发专用 MIDAS 实例")
        form.addRow("最大测试并发", self.sp_max_workers)

        self.sp_rounds = QSpinBox()
        self.sp_rounds.setRange(1, MAX_ROUNDS)
        self.sp_rounds.setValue(DEFAULT_ROUNDS)
        self.sp_rounds.setToolTip("每个并发层级重复求解几次；全部成功才算稳定")
        form.addRow("每层求解轮数", self.sp_rounds)

        self.sp_launch_timeout = QSpinBox()
        self.sp_launch_timeout.setRange(5, 600)
        self.sp_launch_timeout.setValue(int(DEFAULT_LAUNCH_TIMEOUT_S))
        self.sp_launch_timeout.setSuffix(" 秒")
        form.addRow("单实例启动超时", self.sp_launch_timeout)

        self.sp_solve_timeout = QSpinBox()
        self.sp_solve_timeout.setRange(30, 7200)
        self.sp_solve_timeout.setValue(int(DEFAULT_SOLVE_TIMEOUT_S))
        self.sp_solve_timeout.setSuffix(" 秒")
        form.addRow("单实例求解超时", self.sp_solve_timeout)
        root.addLayout(form)

        self.lbl_existing = QLabel()
        self.lbl_existing.setWordWrap(True)
        root.addWidget(self.lbl_existing)

        hint = QLabel(
            "探测只使用自己启动的专用 MIDAS 实例，不会关闭或复用已有窗口；"
            "每个实例只打开探测模型副本并做一次 /doc/Anal，不跑 50 案。"
            "默认快速估算只读取 CPU/内存；程序进程首次 M4 会自动估算，"
            "后续复用推荐值。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        buttons = QHBoxLayout()
        self.b_start = QPushButton("开始探测")
        self.b_start.clicked.connect(self._start)
        self.b_cancel = QPushButton("取消")
        self.b_cancel.clicked.connect(self._cancel)
        self.b_cancel.setEnabled(False)
        self.b_refresh = QPushButton("刷新最新结果")
        self.b_refresh.clicked.connect(self._refresh)
        buttons.addWidget(self.b_start)
        buttons.addWidget(self.b_cancel)
        buttons.addStretch(1)
        buttons.addWidget(self.b_refresh)
        root.addLayout(buttons)

        self.lbl_summary = QLabel("尚无探测结果")
        self.lbl_summary.setWordWrap(True)
        root.addWidget(self.lbl_summary)

        self.lbl_metrics = QLabel()
        self.lbl_metrics.setWordWrap(True)
        root.addWidget(self.lbl_metrics)

        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "并发数", "状态", "成功/尝试", "轮次", "启动(s)",
            "求解(s)", "CPU峰值", "内存峰值", "错误",
        ])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        root.addWidget(self.table, 1)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText("探测进度会显示在这里")
        root.addWidget(self.log, 1)
        self._on_mode_changed()

    def _browse_model(self) -> None:
        start = self.ed_model.text().strip() or str(PROJECT_ROOT)
        path, _ = QFileDialog.getOpenFileName(
            self, "选择探测用 MIDAS 模型", start, "MIDAS 模型 (*.mcb)"
        )
        if path:
            self.ed_model.setText(path)

    def _resolve_model(self) -> Path:
        raw = self.ed_model.text().strip().strip("\"'")
        if not raw:
            raise ValueError("请先选择探测 .mcb 模型")
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path = path.resolve()
        if not path.is_file() and not Path(raw).expanduser().is_absolute():
            alt = (runtime_paths.resource_dir() / Path(raw).expanduser()).resolve()
            if alt.is_file():
                path = alt
        if not path.is_file():
            raise ValueError(f"探测模型不存在：{path}")
        if path.suffix.lower() != ".mcb":
            raise ValueError("探测模型必须是 .mcb 文件")
        return path

    def _set_busy(self, busy: bool) -> None:
        self.b_start.setEnabled(not busy)
        self.b_cancel.setEnabled(busy)
        self.b_browse.setEnabled(not busy)
        self.ed_model.setEnabled(not busy)
        self.cb_mode.setEnabled(not busy)
        self.sp_max_workers.setEnabled(not busy)
        deep = self.cb_mode.currentData() == "deep"
        self.sp_rounds.setEnabled(not busy and deep)
        self.sp_launch_timeout.setEnabled(not busy and deep)
        self.sp_solve_timeout.setEnabled(not busy and deep)

    def _on_mode_changed(self) -> None:
        if hasattr(self, "_worker"):
            self._set_busy(self._worker is not None)

    def _append_log(self, message: str) -> None:
        self.log.appendPlainText(message)

    def _start(self) -> None:
        if self._worker is not None:
            return
        try:
            model = self._resolve_model()
        except ValueError as exc:
            QMessageBox.warning(self, "探测参数无效", str(exc))
            return
        self.table.setRowCount(0)
        self.lbl_summary.setText("探测中...")
        self.lbl_existing.setText("正在检查已有 MIDAS 进程...")
        worker = PerformanceProbeWorker(
            model,
            mode=str(self.cb_mode.currentData()),
            max_workers=self.sp_max_workers.value(),
            rounds=self.sp_rounds.value(),
            launch_timeout_s=self.sp_launch_timeout.value(),
            solve_timeout_s=self.sp_solve_timeout.value(),
            output_dir=self._output_dir,
            parent=self,
        )
        self._worker = worker
        worker.progress.connect(self._append_log)
        worker.completed.connect(self._on_completed)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_finished)
        worker.finished.connect(worker.deleteLater)
        self._set_busy(True)
        worker.start()

    def _cancel(self) -> None:
        if self._worker is None:
            return
        self._worker.cancel()
        self.b_cancel.setEnabled(False)
        self._append_log("已请求取消，等待当前实例操作结束并清理...")

    def _on_completed(self, result: object) -> None:
        if isinstance(result, dict):
            self._show_result(result)
            self._append_log("探测完成")

    def _on_failed(self, message: str) -> None:
        self.lbl_summary.setText(f"探测失败：{message}")
        self._append_log(f"探测失败：{message}")
        QMessageBox.warning(self, "性能探测失败", message)

    def _on_finished(self) -> None:
        self._worker = None
        self._set_busy(False)

    def _refresh_existing(self) -> None:
        try:
            processes = detect_midas_processes()
        except Exception as exc:  # noqa: BLE001
            self.lbl_existing.setText(f"已有 MIDAS 检测失败：{exc}")
            return
        if not processes:
            self.lbl_existing.setText("当前没有检测到已有 MIDAS 窗口。")
            return
        detail = "、".join(
            f"{item.get('name', 'MIDAS')}(PID {item.get('pid', '?')})"
            for item in processes
        )
        self.lbl_existing.setText(
            f"检测到已有 MIDAS：{detail}（探测不会关闭这些窗口）"
        )

    def _refresh(self) -> None:
        self._refresh_existing()
        result = load_latest_probe_result(self._output_dir)
        if result is None:
            self.lbl_summary.setText("尚无探测结果；点击“开始探测”生成")
            self.lbl_metrics.setText("")
            self.table.setRowCount(0)
            return
        self._show_result(result)

    def _show_result(self, result: dict[str, Any]) -> None:
        status = str(result.get("status") or "")
        mode = str(result.get("mode") or "deep")
        status_text = {
            "completed": "完成",
            "failed": "失败",
            "cancelled": "已取消",
        }.get(status, status or "-")
        if mode == "quick":
            self.lbl_summary.setText(
                f"{status_text} · 快速估算 · "
                f"推荐 worker {result.get('recommended_workers', 0)} · "
                f"结果时间 {result.get('created_at') or '-'}"
            )
            metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
            self.lbl_metrics.setText(
                "CPU：物理 {cpu_phys} 核 / 逻辑 {cpu_log} 核 / 当前 {cpu_pct}；"
                "内存：可用 {mem_avail}GB / 总 {mem_total}GB（已用 {mem_pct}%）；"
                "已有 MIDAS：{existing} 个".format(
                    cpu_phys=metrics.get("cpu_physical_cores", "-"),
                    cpu_log=metrics.get("cpu_logical_cores", "-"),
                    cpu_pct=(
                        _display(metrics.get("cpu_percent"), "%")
                        if metrics.get("cpu_percent") is not None else "-"
                    ),
                    mem_avail=metrics.get("memory_available_gb", "-"),
                    mem_total=metrics.get("memory_total_gb", "-"),
                    mem_pct=(
                        _display(metrics.get("memory_percent"))
                        if metrics.get("memory_percent") is not None else "-"
                    ),
                    existing=metrics.get("existing_midas_count", "-"),
                )
            )
        else:
            self.lbl_summary.setText(
                f"{status_text} · 最大稳定并发 {result.get('max_stable_n', 0)} · "
                f"推荐 worker {result.get('recommended_workers', 0)} · "
                f"结果时间 {result.get('created_at') or '-'}"
            )
            self.lbl_metrics.setText("")
        before = result.get("existing_midas_before")
        if isinstance(before, list):
            if before:
                detail = "、".join(
                    f"{item.get('name', 'MIDAS')}(PID {item.get('pid', '?')})"
                    for item in before if isinstance(item, dict)
                )
                self.lbl_existing.setText(
                    f"探测开始时已有 MIDAS：{detail}（不会关闭这些窗口）"
                )
            else:
                self.lbl_existing.setText("探测开始时未检测到已有 MIDAS 窗口。")

        levels = result.get("levels") if isinstance(result.get("levels"), list) else []
        self.table.setRowCount(len(levels))
        for row, level in enumerate(levels):
            if not isinstance(level, dict):
                continue
            resources = level.get("resources") if isinstance(level.get("resources"), dict) else {}
            success = int(level.get("success_count") or 0)
            attempts = success + int(level.get("failure_count") or 0)
            rounds = (
                f"{level.get('rounds_completed', 0)}/"
                f"{level.get('rounds_requested', result.get('rounds_requested', 1))}"
            )
            values = [
                str(level.get("instances", "")),
                {
                    "passed": "通过",
                    "failed": "失败",
                    "cancelled": "已取消",
                }.get(str(level.get("status")), str(level.get("status"))),
                f"{success}/{attempts}",
                rounds,
                _display(level.get("launch_s")),
                _display(level.get("solve_wall_s")),
                _display(resources.get("cpu_percent_peak"), "%"),
                _display(resources.get("memory_percent_peak"), "%"),
                _error_summary(level.get("errors")),
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 8 and value:
                    item.setToolTip(value)
                self.table.setItem(row, column, item)

    def closeEvent(self, event) -> None:
        if self._worker is not None:
            QMessageBox.warning(
                self,
                "探测进行中",
                "请先点击“取消”，等待探测实例清理完成后再关闭窗口。",
            )
            event.ignore()
            return
        event.accept()
