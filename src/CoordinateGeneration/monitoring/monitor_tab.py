# -*- coding: utf-8 -*-
"""数据交换与 MIDAS 计算进度监控界面（只读展示）。"""
from __future__ import annotations

import math
import os
from pathlib import Path

from PyQt5.QtCore import Qt, QRectF, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import (
    QAbstractItemView, QComboBox, QFileDialog, QGroupBox, QHBoxLayout,
    QHeaderView, QLabel, QMessageBox, QProgressBar, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .poller import ProgressPoller
from .progress_model import (
    FAILED, QUEUED, RUNNING, SUCCESS, CaseSnapshot, TaskSnapshot,
    default_exchange_dir, export_report, list_tasks,
)

METRIC_LABELS = {
    "guide_combined": "导梁组合应力",
    "guide_shear": "导梁剪应力",
    "arch_combined": "主拱组合应力",
    "arch_shear": "主拱剪应力",
    "tie_combined": "系梁组合应力",
    "tie_shear": "系梁剪应力",
}


class FitnessBarWidget(QWidget):
    """当前批次适应度分布柱状图（B 方案：不做跨代收敛曲线）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scores: list[float] = []
        self.setMinimumHeight(150)
        self.setAutoFillBackground(True)

    def set_scores(self, scores: list[float]):
        self._scores = [s for s in scores if not math.isinf(s)]
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().window())
        if not self._scores:
            painter.setPen(QPen(self.palette().mid(), 1))
            painter.drawText(self.rect(), Qt.AlignCenter, "暂无可用适应度数据")
            return

        width = self.width()
        height = self.height()
        left, right, top, bottom = 40, 10, 18, 30
        plot_w = max(width - left - right, 1)
        plot_h = max(height - top - bottom, 1)
        maximum = max(self._scores) or 1.0
        n = len(self._scores)
        slot = plot_w / n
        bar_w = max(slot * 0.7, 1.0)

        pen = QPen(self.palette().mid(), 1)
        painter.setPen(pen)
        painter.drawLine(left, height - bottom, width - right, height - bottom)
        painter.drawLine(left, top, left, height - bottom)
        painter.drawText(2, top - 4, "{:.2f}".format(maximum))
        painter.drawText(2, height - bottom + 12, "0.00")

        brush = QBrush(QColor(40, 130, 200, 200))
        painter.setBrush(brush)
        painter.setPen(Qt.NoPen)
        for index, score in enumerate(self._scores):
            bar_h = (score / maximum) * plot_h if maximum else 0
            x = left + index * slot + (slot - bar_w) / 2
            y = height - bottom - bar_h
            painter.drawRect(QRectF(x, y, bar_w, bar_h))


class MonitorTab(QWidget):
    """监控页：显示一个任务的数据交换链路与 MIDAS 计算进度。"""

    snapshot_ready = pyqtSignal(object)  # TaskSnapshot，供自动优化编排器接管
    enter_midas_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._snapshot: TaskSnapshot | None = None
        self._fitness_config: dict | None = None
        self._poller = ProgressPoller(interval_ms=2000)
        self._poller.snapshot_ready.connect(self.on_snapshot)
        self._setup_ui()
        self._refresh_task_combo()

    def closeEvent(self, event):
        self._poller.shutdown()
        super().closeEvent(event)

    # ---------------- 界面 ----------------
    def _setup_ui(self):
        root = QVBoxLayout(self)

        header = QHBoxLayout()
        header.addWidget(QLabel("监视任务"))
        self.cb_task = QComboBox()
        header.addWidget(self.cb_task, 1)
        self.b_refresh = QPushButton("立即刷新")
        self.b_refresh.clicked.connect(self.refresh_now)
        header.addWidget(self.b_refresh)
        self.b_open_dir = QPushButton("打开交换目录")
        self.b_open_dir.clicked.connect(self.open_exchange_dir)
        header.addWidget(self.b_open_dir)
        self.b_enter_midas = QPushButton("进入Midas")
        self.b_enter_midas.setToolTip(
            "打开 MIDAS；已打开时切换到前台。随后请在 MIDAS 中打开模型。"
        )
        self.b_enter_midas.clicked.connect(
            lambda: self.enter_midas_requested.emit())
        header.addWidget(self.b_enter_midas)
        root.addLayout(header)

        status_row = QHBoxLayout()
        self.lbl_status = QLabel("未选择任务")
        self.lbl_status.setStyleSheet("font-weight: bold;")
        status_row.addWidget(self.lbl_status)
        status_row.addStretch(1)
        self.lbl_counts = QLabel("")
        status_row.addWidget(self.lbl_counts)
        root.addLayout(status_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)

        # ---- 交换链路 ----
        link_group = QGroupBox("数据交换链路")
        link_layout = QHBoxLayout(link_group)
        self.lbl_request = QLabel("请求：—")
        self.lbl_response = QLabel("响应：—")
        self.lbl_update = QLabel("更新：—")
        for label in (self.lbl_request, self.lbl_response, self.lbl_update):
            label.setWordWrap(True)
            link_layout.addWidget(label, 1)
        root.addWidget(link_group)

        # ---- 方案明细 ----
        detail_group = QGroupBox("方案明细（六项力学指标 / 适应度 / 失败原因）")
        detail_layout = QVBoxLayout(detail_group)
        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels([
            "case_id", "状态", "代", "个体", "墩数",
            "导梁组合", "导梁剪切", "主拱组合", "主拱剪切", "适应度",
        ])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        detail_layout.addWidget(self.table)
        self.lbl_error = QLabel("失败原因：—")
        self.lbl_error.setWordWrap(True)
        detail_layout.addWidget(self.lbl_error)
        root.addWidget(detail_group, 1)

        # ---- 适应度分布 ----
        chart_group = QGroupBox("当前批次适应度分布")
        chart_layout = QVBoxLayout(chart_group)
        self.chart = FitnessBarWidget()
        chart_layout.addWidget(self.chart)
        root.addWidget(chart_group)

        # ---- 自动优化推荐方案（三方案） ----
        self.reco_group = QGroupBox("推荐方案（力学好且墩最少 / 力学最优 / 支墩最少）")
        reco_layout = QVBoxLayout(self.reco_group)
        self.lbl_reco_reason = QLabel("")
        self.lbl_reco_reason.setWordWrap(True)
        reco_layout.addWidget(self.lbl_reco_reason)
        self.reco_table = QTableWidget(0, 6)
        self.reco_table.setHorizontalHeaderLabels([
            "类型", "临时墩数", "适应度", "导梁组合", "主拱组合", "间距极差(m)",
        ])
        self.reco_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.reco_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.reco_table.verticalHeader().setVisible(False)
        self.reco_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        reco_layout.addWidget(self.reco_table)
        self.reco_group.setVisible(False)
        root.addWidget(self.reco_group)

        footer = QHBoxLayout()
        self.lbl_warn = QLabel("")
        self.lbl_warn.setWordWrap(True)
        footer.addWidget(self.lbl_warn, 1)
        self.b_export = QPushButton("导出进度报告")
        self.b_export.clicked.connect(self.export_report)
        footer.addWidget(self.b_export)
        root.addLayout(footer)

    def _refresh_task_combo(self):
        current = self.cb_task.currentText()
        tasks = list_tasks()
        self.cb_task.clear()
        self.cb_task.addItems(tasks)
        if current in tasks:
            self.cb_task.setCurrentText(current)
        elif tasks:
            self.watch(tasks[0])

    # ---------------- 控制 ----------------
    def watch(self, task_id: str, exchange_dir=None, fitness_config=None):
        """开始监视某任务（由主程序在导出后调用）。

        fitness_config 为用户界面输入的适应度配置，与求解器共用一份；
        记住它，使"立即刷新"等后续扫描仍用同一份配置。
        """
        if not task_id:
            return
        if fitness_config is not None:
            self._fitness_config = fitness_config
        self._refresh_task_combo()
        index = self.cb_task.findText(task_id)
        if index < 0:
            self.cb_task.addItem(task_id)
            index = self.cb_task.findText(task_id)
        self.cb_task.setCurrentIndex(index)
        self._poller.watch(
            task_id, exchange_dir or default_exchange_dir(), self._fitness_config
        )

    def refresh_now(self):
        task_id = self.cb_task.currentText()
        if task_id:
            self._poller.watch(
                task_id, default_exchange_dir(), self._fitness_config
            )

    def open_exchange_dir(self):
        directory = str(default_exchange_dir())
        os.makedirs(directory, exist_ok=True)
        try:
            os.startfile(directory)
        except Exception:
            QMessageBox.information(self, "交换目录", directory)

    def on_snapshot(self, snapshot: TaskSnapshot):
        self._snapshot = snapshot
        self.snapshot_ready.emit(snapshot)
        self.lbl_status.setText("{} · {}".format(snapshot.task_id, snapshot.overall_status))
        self.lbl_counts.setText(
            "总计 {} · 完成 {} · 失败 {} · 计算中 {} · 排队 {}".format(
                snapshot.total, snapshot.succeeded, snapshot.failed,
                snapshot.running, snapshot.queued)
        )
        self.progress.setValue(int(round(snapshot.progress * 100)))
        self.lbl_request.setText(
            "请求：{}".format(snapshot.request_path.name if snapshot.request_path else "未找到"))
        self.lbl_response.setText(
            "响应：{}".format(snapshot.response_path.name if snapshot.response_path else "等待回包"))
        self.lbl_update.setText("更新：{}".format(snapshot.scanned_at))

        self._fill_table(snapshot.cases)
        scores = [case.score for case in snapshot.cases if case.status == SUCCESS]
        self.chart.set_scores(scores)
        self.lbl_warn.setText("；".join(snapshot.warnings[:3]))

    def _fill_table(self, cases: list[CaseSnapshot]):
        self.table.setRowCount(len(cases))
        for row, case in enumerate(cases):
            values = [
                case.case_id, case.status_label,
                "-" if case.generation is None else str(case.generation),
                "-" if case.individual_id is None else str(case.individual_id),
                "-" if case.pier_count is None else str(case.pier_count),
                self._fmt_metric(case, "guide_combined"),
                self._fmt_metric(case, "guide_shear"),
                self._fmt_metric(case, "arch_combined"),
                self._fmt_metric(case, "arch_shear"),
                case.display_score,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 1:
                    color = {
                        SUCCESS: QColor(30, 130, 70),
                        FAILED: QColor(190, 50, 50),
                        RUNNING: QColor(200, 130, 20),
                        QUEUED: QColor(120, 120, 120),
                    }.get(case.status)
                    if color:
                        item.setForeground(QBrush(color))
                self.table.setItem(row, column, item)

        failures = [c for c in cases if c.status == FAILED and c.error_message]
        if failures:
            first = failures[0]
            self.lbl_error.setText("失败原因（{} 个）：{} {} — {}".format(
                len(failures), first.case_id, first.error_code or "", first.error_message))
        else:
            self.lbl_error.setText("失败原因：无")

    @staticmethod
    def _fmt_metric(case: CaseSnapshot, key: str) -> str:
        value = case.metrics.get(key)
        if value is None:
            return "—"
        if isinstance(value, dict):
            value = value.get("value")
        try:
            return "{:.1f}".format(float(value))
        except (TypeError, ValueError):
            return str(value)

    def set_recommendation(self, payload: dict):
        """展示自动优化结束后的三方案推荐结果。"""
        if not payload:
            self.reco_group.setVisible(False)
            return
        schemes = payload.get("schemes", [])
        main_reason = (schemes[0].get("reason") if schemes else "")
        self.lbl_reco_reason.setText(
            "共迭代 {} 代，终止原因：{}；{}；推荐方案已写入 {}".format(
                payload.get("generations", 0),
                payload.get("stop_reason", "—"),
                main_reason,
                payload.get("recommendation_path", "推荐方案 JSON"),
            )
        )
        self.reco_table.setRowCount(len(schemes))
        for row, scheme in enumerate(schemes):
            indicators = scheme.get("indicators", {})
            values = [
                scheme.get("label", ""),
                str(scheme.get("pier_count", "—")),
                "{:.4f}".format(scheme.get("fitness", float("inf"))),
                self._fmt_value(indicators.get("guide_combined")),
                self._fmt_value(indicators.get("arch_combined")),
                "{:.2f}".format(scheme.get("spacing_spread", 0.0)),
            ]
            for column, value in enumerate(values):
                self.reco_table.setItem(row, column, QTableWidgetItem(value))
        self.reco_group.setVisible(True)

    @staticmethod
    def _fmt_value(value):
        if value is None:
            return "—"
        if isinstance(value, dict):
            value = value.get("value")
        try:
            return "{:.1f}".format(float(value))
        except (TypeError, ValueError):
            return str(value)

    def export_report(self):
        if self._snapshot is None:
            QMessageBox.warning(self, "提示", "暂无快照可导出")
            return
        path, selected = QFileDialog.getSaveFileName(
            self, "导出进度报告",
            "exports/progress_report_{}.json".format(self._snapshot.task_id),
            "JSON 文件 (*.json);;CSV 文件 (*.csv)",
        )
        if not path:
            return
        fmt = "csv" if path.lower().endswith(".csv") or "CSV" in selected else "json"
        try:
            written = export_report(self._snapshot, path, fmt)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "导出完成", str(written))
