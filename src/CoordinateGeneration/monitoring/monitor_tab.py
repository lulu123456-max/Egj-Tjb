# -*- coding: utf-8 -*-
"""数据交换与 MIDAS 计算进度监控界面（只读展示）。"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from src import runtime_paths

from PyQt5.QtCore import Qt, QRect, pyqtSignal
from PyQt5.QtGui import QBrush, QColor, QPainter, QPen
from PyQt5.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QProgressBar,
    QPushButton, QSizePolicy, QTableWidget, QTableWidgetItem, QScrollArea,
    QVBoxLayout, QWidget,
)

from ..optimization.config import default_fitness_config
from . import coordinate_export
from .metric_trace import METRIC_NAMES as METRIC_LABELS
from .poller import ProgressPoller
from .scheme_detail_dialog import SchemeDetailDialog
from .progress_model import (
    FAILED, QUEUED, RUNNING, SUCCESS, CaseSnapshot, TaskSnapshot,
    build_snapshot, default_exchange_dir, export_report, group_task_batches,
    list_batch_tasks, list_tasks, task_batch_id, task_generation,
)

C_OK = QColor(30, 142, 90)
C_WARN = QColor(200, 120, 20)
C_OVER = QColor(198, 40, 40)
C_GRAY = QColor(120, 132, 145)

# 布置简图配色（沿用工程蓝主题）
S_BG = QColor("#F8FAFC")
S_BORDER = QColor("#D8DEE6")
S_DECK = QColor("#BFD4E8")
S_CENTER = QColor("#E2E8EE")
S_TEMP = QColor("#1E4E79")
S_PERM = QColor("#52606D")
S_MUTED = QColor("#7B8794")


class FillHeaderView(QHeaderView):
    """按表头/内容宽度等比伸展各列，使表格横向填满可用区域。"""

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.setSectionResizeMode(QHeaderView.Interactive)
        self.setStretchLastSection(False)
        self.setMinimumSectionSize(28)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fill_width()

    def _fill_width(self):
        count = self.count()
        available = self.width()
        if not count or available <= 0:
            return
        # hints 是表头文字本身需要的宽度（如「导梁组合应力」），列宽不得小于它，
        # 否则指标正式名称会被裁掉；空间不足时交给横向滚动条处理。
        hints = [max(self.sectionSizeHint(i), self.minimumSectionSize())
                 for i in range(count)]
        total = sum(hints)
        if available < total:
            widths = list(hints)
        else:
            ratio = available / total
            widths = [max(int(hint * ratio), hint) for hint in hints]
            diff = available - sum(widths)
            for index in range(min(max(diff, 0), count)):
                widths[index] += 1
            # 取整余量导致超出时，从富余最多的列回收
            diff = available - sum(widths)
            if diff < 0:
                for index in range(count - 1, -1, -1):
                    shrink = min(-diff, widths[index] - hints[index])
                    widths[index] -= shrink
                    diff += shrink
                    if diff >= 0:
                        break
        for index, width in enumerate(widths):
            if self.sectionSize(index) != width:
                self.resizeSection(index, width)


class SchemeSketchWidget(QWidget):
    """单个推荐方案的临时墩布置简图（俯视，按统一坐标域绘制便于对比）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._scheme: dict | None = None
        self._domain: tuple[float, float, float] | None = None
        self._placeholder = "等待计算后显示布置简图"
        self.setMinimumHeight(72)
        self.setMaximumHeight(104)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_placeholder(self, message: str = "等待计算后显示布置简图"):
        self._scheme = None
        self._domain = None
        self._placeholder = message
        self.update()

    def set_scheme(self, scheme: dict, domain=None):
        self._scheme = scheme or None
        self._domain = domain
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        width, height = self.width(), self.height()
        painter.fillRect(0, 0, width, height, S_BG)
        painter.setPen(QPen(S_BORDER, 1))
        painter.drawLine(0, 0, width, 0)

        if not self._scheme:
            painter.setPen(QPen(S_BORDER, 1, Qt.DashLine))
            painter.drawRect(4, 4, width - 9, height - 9)
            painter.setPen(QPen(S_MUTED, 1))
            painter.drawText(
                QRect(8, 8, width - 16, height - 16), Qt.AlignCenter,
                self._placeholder,
            )
            return

        scheme = self._scheme
        piers = [
            p for p in (scheme.get("piers") or [])
            if self._to_num(p.get("x")) is not None
            and self._to_num(p.get("y")) is not None
        ]
        if not piers:
            painter.setPen(QPen(S_MUTED, 1))
            painter.drawText(
                QRect(8, 8, width - 16, height - 16), Qt.AlignCenter,
                "暂无布置点位数据",
            )
            return

        left = 16
        right = max(width - 10, left + 1)
        top = 10
        bottom = max(height - 26, top + 20)
        plot_w = right - left
        y_top = top + 6
        y_bot = bottom - 6
        y_center = (y_top + y_bot) // 2

        # 桥轴线与两排支墩基线
        painter.setPen(QPen(S_CENTER, 1, Qt.DashLine))
        painter.drawLine(left, y_center, right, y_center)
        painter.setPen(QPen(S_DECK, 2))
        painter.drawLine(left, y_top, right, y_top)
        painter.drawLine(left, y_bot, right, y_bot)

        # 统一 X 坐标域，三张简图可直接比较墩位疏密
        xs = [float(p["x"]) for p in piers]
        if self._domain:
            x_lo, x_hi = self._domain[0], self._domain[1]
        else:
            x_lo, x_hi = min(xs), max(xs)
        pad = max((x_hi - x_lo) * 0.04, 1.0)
        span = max(x_hi - x_lo + 2 * pad, 1.0)
        amp = max(abs(float(p["y"])) for p in piers) or 15.8
        half_h = max((y_bot - y_top) // 2 - 4, 4)

        for pier in piers:
            px = int(round(left + (float(pier["x"]) - x_lo + pad) / span * plot_w))
            py = int(round(y_center - float(pier["y"]) / amp * half_h))
            is_perm = pier.get("pier_type") == "permanent"
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(S_PERM if is_perm else S_TEMP))
            if is_perm:
                painter.drawRect(px - 4, py - 4, 8, 8)
            else:
                painter.drawEllipse(px - 3, py - 3, 6, 6)

        # 底部说明：X 列数、X 范围与全线相邻支承间距极差
        spread = self._to_num(scheme.get("spacing_spread"))
        spread_text = "—" if spread is None else "{:.2f}m".format(spread)
        temp_xs = {
            round(float(p["x"]), 3) for p in piers
            if p.get("pier_type") != "permanent"
        }
        painter.setPen(QPen(S_MUTED, 1))
        painter.drawText(
            10, height - 24, width - 20, 18, Qt.AlignLeft | Qt.AlignVCenter,
            "{}列 · X {:.0f}~{:.0f}m · 极差 {}".format(
                len(temp_xs), min(xs), max(xs), spread_text),
        )

    @staticmethod
    def _to_num(value):
        if value is None:
            return None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None


class ExportCoordinatesDialog(QDialog):
    """导出方案坐标选项：勾选方案（至少一项）、是否含永久墩、文件格式。"""

    def __init__(self, payload: dict, parent=None):
        super().__init__(parent)
        self.setObjectName("export_dialog")
        self.setWindowTitle("导出方案坐标")
        self.setModal(True)
        self._schemes = list((payload or {}).get("schemes") or [])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        scheme_group = QGroupBox("选择方案（可多选）")
        scheme_layout = QVBoxLayout(scheme_group)
        scheme_layout.setSpacing(4)
        self._checks: list[QCheckBox] = []
        permanent_count = 0
        for index, scheme in enumerate(self._schemes):
            summary = coordinate_export.scheme_summary(scheme, payload)
            if index == 0:
                permanent_count = summary["permanent_count"]
            text = "{}（{} 列 · {} 个临时墩）".format(
                summary["label"], summary["column_count"],
                summary["temporary_count"])
            if summary["duplicate_of"]:
                text += "　与「{}」布局相同".format(summary["duplicate_of"])
            check = QCheckBox(text)
            check.setChecked(index == 0)
            check.stateChanged.connect(self._refresh_ok)
            scheme_layout.addWidget(check)
            self._checks.append(check)
        layout.addWidget(scheme_group)

        option_group = QGroupBox("导出选项")
        option_layout = QVBoxLayout(option_group)
        option_layout.setSpacing(6)
        if permanent_count:
            self.cb_permanent = QCheckBox(
                "包含永久墩（{} 个）".format(permanent_count))
            self.cb_permanent.setChecked(True)
        else:
            self.cb_permanent = QCheckBox("包含永久墩（无）")
            self.cb_permanent.setChecked(False)
            self.cb_permanent.setEnabled(False)
        option_layout.addWidget(self.cb_permanent)
        fmt_row = QHBoxLayout()
        fmt_row.addWidget(QLabel("文件格式"))
        self.cb_format = QComboBox()
        self.cb_format.addItem("CSV（Excel 可直接打开）", "csv")
        self.cb_format.addItem("JSON（程序 / 脚本读取）", "json")
        fmt_row.addWidget(self.cb_format, 1)
        option_layout.addLayout(fmt_row)
        layout.addWidget(option_group)

        hint = QLabel(
            "坐标单位 m，坐标系与图纸一致；临时墩按列编号 T01…，永久墩沿用 F01… 编号。")
        hint.setWordWrap(True)
        hint.setObjectName("lbl_step_hint")
        layout.addWidget(hint)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        self.b_ok = QPushButton("导出…")
        self.b_ok.setDefault(True)
        self.b_ok.clicked.connect(self.accept)
        self.b_cancel = QPushButton("取消")
        self.b_cancel.clicked.connect(self.reject)
        button_row.addWidget(self.b_ok)
        button_row.addWidget(self.b_cancel)
        layout.addLayout(button_row)
        self.setMinimumWidth(380)
        self._refresh_ok()

    def _refresh_ok(self, *_args):
        self.b_ok.setEnabled(any(check.isChecked() for check in self._checks))

    def selected_indices(self) -> list[int]:
        return [index for index, check in enumerate(self._checks)
                if check.isChecked()]

    def include_permanent(self) -> bool:
        return self.cb_permanent.isEnabled() and self.cb_permanent.isChecked()

    def fmt(self) -> str:
        return self.cb_format.currentData() or "csv"


class MonitorTab(QWidget):
    """监控页：显示一个任务的数据交换链路与 MIDAS 计算进度。"""

    snapshot_ready = pyqtSignal(object)  # TaskSnapshot，供自动优化编排器接管
    enter_midas_requested = pyqtSignal()

    def __init__(self, parent=None, output_dir=None):
        super().__init__(parent)
        self._snapshot: TaskSnapshot | None = None
        self._cases: list[CaseSnapshot] = []
        self._batch_tasks: dict[str, str] = {}
        self._exchange_dir: Path | None = None
        self._output_dir = Path(output_dir) if output_dir else runtime_paths.exports_dir()
        # 当前展示的推荐方案 payload 与所属批次（用于导出方案坐标及批次切换）
        self._reco_payload: dict | None = None
        self._reco_batch: str | None = None
        # 「查看代」下拉：显示文本 → 真实任务号；历史代快照读一次缓存
        self._generation_tasks: dict[str, str] = {}
        self._watched_task_id: str | None = None
        self._viewing_task_id: str | None = None
        self._viewing_history = False
        self._gen_cache: dict[str, TaskSnapshot] = {}
        self._fitness_config: dict | None = None
        self._detail_selection: dict = {}
        self._poller = ProgressPoller(interval_ms=2000)
        self._poller.snapshot_ready.connect(self.on_snapshot)
        self._setup_ui()
        self._refresh_task_combo()

    def closeEvent(self, event):
        self._poller.shutdown()
        super().closeEvent(event)

    # ---------------- 界面 ----------------
    def _setup_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 4)
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._content = QWidget(self._scroll)
        self._scroll.setWidget(self._content)
        outer.addWidget(self._scroll)
        root = QVBoxLayout(self._content)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        header = QHBoxLayout()
        header.addWidget(QLabel("监视任务"))
        self.cb_task = QComboBox()
        self.cb_task.activated.connect(self._on_task_activated)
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
        self.b_export = QPushButton("导出进度报告")
        self.b_export.clicked.connect(self.export_report)
        header.addWidget(self.b_export)
        self.b_export_coords = QPushButton("导出方案坐标")
        self.b_export_coords.setToolTip(
            "选择推荐方案 / 力学最优 / 支墩最少，导出临时墩与永久墩坐标（CSV / JSON）")
        self.b_export_coords.setEnabled(False)
        self.b_export_coords.clicked.connect(self.export_coordinates)
        header.addWidget(self.b_export_coords)
        root.addLayout(header)

        status_row = QHBoxLayout()
        self.lbl_status = QLabel("未选择任务")
        self.lbl_status.setObjectName("lbl_status")
        status_row.addWidget(self.lbl_status)
        status_row.addStretch(1)
        self.lbl_counts = QLabel("")
        status_row.addWidget(self.lbl_counts)
        root.addLayout(status_row)

        self.lbl_warn = QLabel("")
        self.lbl_warn.setWordWrap(True)
        self.lbl_warn.setObjectName("lbl_error")
        self.lbl_warn.setVisible(False)
        root.addWidget(self.lbl_warn)

        # ---- 交换链路 ----
        link_group = QGroupBox("数据交换链路")
        link_group.setObjectName("link_group")
        link_layout = QHBoxLayout(link_group)
        self.lbl_request = QLabel("请求：—")
        self.lbl_response = QLabel("响应：—")
        self.lbl_update = QLabel("更新：—")
        for label in (self.lbl_request, self.lbl_response, self.lbl_update):
            label.setWordWrap(True)
            link_layout.addWidget(label, 1)
        root.addWidget(link_group)

        # ---- 推荐方案（常驻主视觉：计算中占位卡片 + 进度 → 完成后三方案与比选）----
        self.reco_group = QGroupBox("推荐方案")
        self.reco_group.setObjectName("reco_group")
        reco_layout = QVBoxLayout(self.reco_group)
        reco_layout.setSpacing(5)

        self.reco_status_widget = QWidget(self.reco_group)
        reco_status_row = QHBoxLayout(self.reco_status_widget)
        reco_status_row.setContentsMargins(0, 0, 0, 0)
        self.lbl_reco_state = QLabel("尚未开始自动优化")
        self.lbl_reco_state.setObjectName("lbl_reco_state")
        reco_status_row.addWidget(self.lbl_reco_state)
        reco_status_row.addStretch(1)
        self.reco_progress = QProgressBar()
        self.reco_progress.setObjectName("reco_progress")
        self.reco_progress.setRange(0, 100)
        self.reco_progress.setValue(0)
        self.reco_progress.setFixedWidth(140)
        self.reco_progress.setFixedHeight(10)
        self.reco_progress.setTextVisible(False)
        reco_status_row.addWidget(self.reco_progress)
        reco_layout.addWidget(self.reco_status_widget)

        self.lbl_reco_reason = QLabel("")
        self.lbl_reco_reason.setWordWrap(True)
        self.lbl_reco_reason.setObjectName("lbl_reco_reason")
        reco_layout.addWidget(self.lbl_reco_reason)

        self.lbl_reco_warning = QLabel("")
        self.lbl_reco_warning.setWordWrap(True)
        self.lbl_reco_warning.setObjectName("lbl_reco_warning")
        self.lbl_reco_warning.setVisible(False)
        reco_layout.addWidget(self.lbl_reco_warning)

        # ---- 三张卡片：方案指标 + 理由 + 对应布置简图合为一张卡 ----
        cards_row = QHBoxLayout()
        cards_row.setSpacing(8)
        self.reco_cards = []
        self.scheme_sketches = []
        for title_text in ("推荐方案", "力学最优", "支墩最少"):
            card = QFrame(self.reco_group)
            card.setObjectName("reco_card_placeholder")
            card.setMinimumHeight(140)
            card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(8, 4, 8, 4)
            card_layout.setSpacing(2)
            title = QLabel(title_text)
            title.setObjectName("reco_card_title")
            kpi = QLabel("等待计算")
            kpi.setObjectName("reco_card_kpi")
            kpi.setWordWrap(True)
            reason = QLabel("")
            reason.setObjectName("reco_card_reason")
            reason.setWordWrap(True)
            reason.setVisible(False)
            sketch = SchemeSketchWidget(card)
            card_layout.addWidget(title)
            card_layout.addWidget(kpi)
            card_layout.addWidget(reason)
            card_layout.addWidget(sketch, 1)
            cards_row.addWidget(card, 1)
            self.reco_cards.append({
                "frame": card, "title": title, "kpi": kpi, "reason": reason,
                "sketch": sketch,
            })
            self.scheme_sketches.append(sketch)
        reco_layout.addLayout(cards_row)
        self.lbl_reco_legend = QLabel(
            "布置简图（俯视）：○ 临时墩　■ 永久墩；三图共用同一 X 坐标域，便于对比墩位疏密")
        self.lbl_reco_legend.setObjectName("lbl_step_hint")
        reco_layout.addWidget(self.lbl_reco_legend)
        root.addWidget(self.reco_group)

        # ---- 两张表水平并排：左为六项指标比选，右为方案明细（增加纵向可见行数）----
        self.tables_row = QHBoxLayout()
        self.tables_row.setSpacing(8)

        compare_group = QGroupBox("六项力学指标比选（MPa）")
        compare_group.setObjectName("compare_group")
        compare_layout = QVBoxLayout(compare_group)
        self.lbl_reco_placeholder = QLabel(
            "计算完成后自动显示三方案比选及六项力学指标余量")
        self.lbl_reco_placeholder.setWordWrap(True)
        self.lbl_reco_placeholder.setObjectName("lbl_reco_placeholder")
        self.lbl_reco_placeholder.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        compare_layout.addWidget(self.lbl_reco_placeholder)

        self.reco_compare = QTableWidget(0, 5)
        self.reco_compare.setMinimumHeight(80)
        self.reco_compare.setHorizontalHeaderLabels([
            "力学指标 (MPa)", "限值", "推荐方案", "力学最优", "支墩最少",
        ])
        self.reco_compare.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.reco_compare.verticalHeader().setVisible(False)
        self.reco_compare.verticalHeader().setSectionResizeMode(QHeaderView.Stretch)
        for column in (0, 1):
            self.reco_compare.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeToContents)
        for column in (2, 3, 4):
            self.reco_compare.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.Stretch)
        self.lbl_reco_limit_note = QLabel("")
        self.lbl_reco_limit_note.setObjectName("lbl_step_hint")
        compare_layout.addWidget(self.reco_compare)
        compare_layout.addWidget(self.lbl_reco_limit_note)
        self.detail_btn_row = QWidget(compare_group)
        detail_btn_layout = QHBoxLayout(self.detail_btn_row)
        detail_btn_layout.setContentsMargins(0, 0, 0, 0)
        detail_btn_layout.addStretch(1)
        self.b_view_detail = QPushButton("查看方案细节")
        self.b_view_detail.setToolTip(
            "按所选方案与指标查看随顶推进程变化的逐事件六项指标")
        self.b_view_detail.clicked.connect(self.open_scheme_detail)
        detail_btn_layout.addWidget(self.b_view_detail)
        compare_layout.addWidget(self.detail_btn_row)
        self.detail_btn_row.setVisible(False)
        compare_layout.addStretch(1)
        self.tables_row.addWidget(compare_group, 1)

        # ---- 方案明细：六项力学指标 (MPa) + 可行性 + 单 case 耗时 ----
        detail_group = QGroupBox("方案明细")
        detail_group.setObjectName("detail_group")
        detail_layout = QVBoxLayout(detail_group)
        detail_layout.setSpacing(2)  # 新增「查看代」行后收紧间距，保持单屏无滚动
        # 查看某一代（批次内多代时才显示；只影响下方明细表，不影响推荐方案区）
        self.gen_row = QWidget(detail_group)
        gen_row_layout = QHBoxLayout(self.gen_row)
        gen_row_layout.setContentsMargins(0, 0, 0, 0)
        gen_row_layout.setSpacing(6)
        gen_row_layout.addWidget(QLabel("查看代"))
        self.cb_generation = QComboBox(self.gen_row)
        self.cb_generation.setFixedHeight(22)
        self.cb_generation.setFixedWidth(150)
        self.cb_generation.setToolTip(
            "选择本批次中的某一代，方案明细表仅显示该代的 case；"
            "选回最新一代后恢复实时刷新")
        self.cb_generation.activated.connect(self._on_generation_activated)
        gen_row_layout.addWidget(self.cb_generation)
        self.lbl_gen_view = QLabel("")
        self.lbl_gen_view.setObjectName("lbl_step_hint")
        gen_row_layout.addWidget(self.lbl_gen_view)
        gen_row_layout.addStretch(1)
        detail_layout.addWidget(self.gen_row)
        self.gen_row.setVisible(False)
        self.table = QTableWidget(0, 14)
        self.table.setHorizontalHeaderLabels([
            "case_id", "状态", "代", "个体", "墩数",
            "导梁组合应力", "导梁剪应力", "主拱组合应力", "主拱剪应力",
            "系梁组合应力", "系梁剪应力", "可行", "耗时(s)", "适应度",
        ])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        self.table.setHorizontalHeader(FillHeaderView(self.table))
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setMinimumHeight(80)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        detail_layout.addWidget(self.table)
        self.lbl_error = QLabel("失败原因：无")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setObjectName("lbl_error")
        detail_layout.addWidget(self.lbl_error)
        self.tables_row.addWidget(detail_group, 1)
        root.addLayout(self.tables_row, 1)
        self._has_recommendation = False
        self._show_reco_placeholder("尚未开始自动优化", 0)

    def _on_task_activated(self, _index=0):
        """用户从下拉框手动选择任务时才开始监视，避免启动时加载旧任务数据。"""
        batch = self.cb_task.currentText()
        if batch:
            self.watch(self._batch_tasks.get(batch, batch))

    def _refresh_task_combo(self):
        """下拉框按批次显示（同一次优化的各代任务合并为一条）。"""
        current = self.cb_task.currentText()
        batches = group_task_batches(list_tasks())
        self._batch_tasks = {batch: task for batch, task in batches}
        self.cb_task.clear()
        self.cb_task.addItems([batch for batch, _ in batches])
        if current in self._batch_tasks:
            self.cb_task.setCurrentText(current)

    def _selected_task_id(self) -> str:
        """当前下拉项对应的真实任务号（批次项取该批次最新一代）。"""
        batch = self.cb_task.currentText()
        return self._batch_tasks.get(batch, batch)

    # ---------------- 查看某一代 ----------------
    @staticmethod
    def _generation_text(gen: int) -> str:
        return "初始代" if gen < 0 else "第 {} 代".format(gen)

    def _refresh_generation_combo(self, task_id: str):
        """按当前批次的逐代任务重建「查看代」下拉；单任务批次隐藏整行。"""
        self._generation_tasks = {}
        self.lbl_gen_view.setText("")
        batch = task_batch_id(task_id)
        directory = self._exchange_dir or default_exchange_dir()
        tasks = list_batch_tasks(batch, directory)
        if len(tasks) <= 1:
            self.cb_generation.clear()
            self.gen_row.setVisible(False)
            return
        latest = tasks[-1]  # list_batch_tasks 按代号升序，末项为最新一代
        self.cb_generation.clear()
        for candidate in reversed(tasks):
            text = self._generation_text(task_generation(candidate))
            if candidate == latest:
                text += "（最新）"
            self._generation_tasks[text] = candidate
            self.cb_generation.addItem(text)
        self.gen_row.setVisible(True)

    def _select_generation_combo(self, task_id: str) -> None:
        for index in range(self.cb_generation.count()):
            if self._generation_tasks.get(self.cb_generation.itemText(index)) == task_id:
                if self.cb_generation.currentIndex() != index:
                    self.cb_generation.setCurrentIndex(index)
                return

    def _on_generation_activated(self, _index=0):
        task_id = self._generation_tasks.get(self.cb_generation.currentText())
        if task_id:
            self.show_generation(task_id)

    def show_generation(self, task_id: str):
        """方案明细切换到指定代：最新代随轮询实时刷新，历史代读缓存/文件。"""
        self._viewing_task_id = task_id
        self._select_generation_combo(task_id)
        if task_id == self._watched_task_id:
            self._viewing_history = False
            self._fill_table(
                self._snapshot.cases if self._snapshot is not None else [])
            self._update_gen_view_label(task_id, self._snapshot)
            return
        self._viewing_history = True
        snapshot = self._gen_cache.get(task_id)
        if snapshot is None:
            directory = self._exchange_dir or default_exchange_dir()
            try:
                snapshot = build_snapshot(
                    task_id, directory, self._fitness_config)
            except Exception as exc:  # 界面线程不抛：降级为空快照
                snapshot = TaskSnapshot(task_id=task_id)
                snapshot.warnings.append("读取该代数据失败：{}".format(exc))
            self._gen_cache[task_id] = snapshot
        self._fill_table(snapshot.cases)
        self._update_gen_view_label(task_id, snapshot)

    def _update_gen_view_label(self, task_id: str, snapshot: TaskSnapshot | None = None):
        if not self._generation_tasks:
            return
        total = len(self._generation_tasks)
        if task_id == self._watched_task_id:
            self.lbl_gen_view.setText("共 {} 代 · 实时刷新中".format(total))
        elif snapshot is not None and not snapshot.found_request:
            self.lbl_gen_view.setText("历史视图 · 请求文件已缺失")
        elif snapshot is not None and not snapshot.found_response:
            self.lbl_gen_view.setText("历史视图 · 响应文件缺失，仅显示排队状态")
        else:
            self.lbl_gen_view.setText("历史视图 · 共 {} 代".format(total))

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
        self._exchange_dir = (
            Path(exchange_dir) if exchange_dir else default_exchange_dir())
        self._snapshot = None
        self._refresh_task_combo()
        batch = task_batch_id(task_id)
        self._batch_tasks[batch] = task_id
        index = self.cb_task.findText(batch)
        if index < 0:
            self.cb_task.addItem(batch)
            index = self.cb_task.findText(batch)
        self.cb_task.setCurrentIndex(index)
        self._watched_task_id = task_id
        self._viewing_task_id = task_id
        self._viewing_history = False
        self._refresh_generation_combo(task_id)
        self._select_generation_combo(task_id)
        self._sync_recommendation_with_batch(batch)
        self._poller.watch(
            task_id, exchange_dir or default_exchange_dir(), self._fitness_config
        )

    def refresh_now(self):
        task_id = self._selected_task_id()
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

    def freeze_polling(self):
        """暂停后台轮询（任务已完成或优化终止），保留当前任务与刷新能力。"""
        self._poller.freeze()

    def resume_polling(self):
        """恢复被暂停的后台轮询（如自动优化从暂停中继续）。"""
        self._poller.resume()

    @staticmethod
    def _snapshot_terminal(snapshot: TaskSnapshot) -> bool:
        """响应已到且全部 case 进入终态（成功/失败）→ 无需继续轮询。"""
        return bool(
            snapshot.found_response
            and snapshot.total > 0
            and snapshot.progress >= 1.0)

    def on_snapshot(self, snapshot: TaskSnapshot):
        self._snapshot = snapshot
        self.snapshot_ready.emit(snapshot)
        self.lbl_status.setText("{} · {}".format(snapshot.task_id, snapshot.overall_status))
        self.lbl_counts.setText(
            "总计 {} · 完成 {} · 失败 {} · 计算中 {} · 排队 {}".format(
                snapshot.total, snapshot.succeeded, snapshot.failed,
                snapshot.running, snapshot.queued)
        )
        self.lbl_request.setText(
            "请求：{}".format(snapshot.request_path.name if snapshot.request_path else "未找到"))
        self.lbl_response.setText(
            "响应：{}".format(snapshot.response_path.name if snapshot.response_path else "等待回包"))
        self.lbl_update.setText("更新：{}".format(snapshot.scanned_at))

        # 正在查看历史代时冻结明细表（轮询照常进行，选回最新一代恢复实时刷新）
        if not self._viewing_history:
            self._fill_table(snapshot.cases)
            self._viewing_task_id = snapshot.task_id
            self._update_gen_view_label(snapshot.task_id, snapshot)
        if not self._has_recommendation:
            self._update_reco_placeholder(snapshot)
        self.lbl_warn.setText("；".join(snapshot.warnings[:3]))
        self.lbl_warn.setVisible(bool(snapshot.warnings))
        # 当前代全部 case 已出终态：停止定时扫描，更新时间停在最后一次扫描时刻。
        # 需确认轮询器仍指向本快照任务：回调中编排器可能已 watch 下一代，避免误停。
        if self._snapshot_terminal(snapshot):
            self._poller.freeze(snapshot.task_id)

    def _show_reco_placeholder(self, message: str, percent: int = 0):
        """未产出正式推荐时，在推荐区显示三张占位卡片与当前进度。"""
        self._has_recommendation = False
        self._reco_payload = None
        self._reco_batch = None
        self.b_export_coords.setEnabled(False)
        self.detail_btn_row.setVisible(False)
        self.lbl_reco_state.setText(message)
        self.reco_progress.setValue(max(0, min(100, int(percent))))
        self.reco_status_widget.setVisible(True)
        self.lbl_reco_reason.setVisible(False)
        self.lbl_reco_warning.setVisible(False)
        self.lbl_reco_placeholder.setVisible(True)
        self.reco_compare.setVisible(False)
        self.lbl_reco_limit_note.setVisible(False)
        kpi_text = "等待计算" if message.startswith("尚未") else "计算中…"
        for card in self.reco_cards:
            card["frame"].setObjectName("reco_card_placeholder")
            card["frame"].style().unpolish(card["frame"])
            card["frame"].style().polish(card["frame"])
            card["kpi"].setText(kpi_text)
            card["reason"].setText("")
            card["reason"].setVisible(False)
        for sketch in self.scheme_sketches:
            sketch.set_placeholder("等待计算后显示布置简图")

    def _update_reco_placeholder(self, snapshot: TaskSnapshot):
        """按当前代快照刷新推荐区占位状态与进度。"""
        done = snapshot.succeeded + snapshot.failed
        percent = int(round(snapshot.progress * 100))
        if snapshot.total == 0:
            message = "尚未开始计算"
        elif snapshot.progress < 1.0:
            message = "当前代计算中 · 已完成 {} / {}（失败 {}）".format(
                done, snapshot.total, snapshot.failed)
        else:
            message = "当前代计算完成 · 等待自动优化汇总推荐"
        self._show_reco_placeholder(message, percent)

    def _fill_table(self, cases: list[CaseSnapshot]):
        self._cases = list(cases)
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
                self._fmt_metric(case, "tie_combined"),
                self._fmt_metric(case, "tie_shear"),
                "是" if case.feasible else "否",
                "—" if case.elapsed_s is None else "{:.1f}".format(case.elapsed_s),
                case.display_score,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 1:
                    color = {
                        SUCCESS: C_OK,
                        FAILED: C_OVER,
                        RUNNING: C_WARN,
                        QUEUED: C_GRAY,
                    }.get(case.status)
                    if color:
                        item.setForeground(QBrush(color))
                elif column == 11 and case.status == SUCCESS:
                    item.setForeground(QBrush(C_OK if case.feasible else C_OVER))
                elif column == 13 and not math.isfinite(case.score):
                    item.setForeground(QBrush(C_OVER))
                self.table.setItem(row, column, item)
        self._refresh_error_label()

    def _on_table_selection_changed(self):
        """选中某行时优先显示该 case 的失败原因，否则显示全部失败汇总。"""
        self._refresh_error_label()

    def _refresh_error_label(self):
        cases = getattr(self, "_cases", [])
        selected = self.table.selectionModel().selectedRows()
        if selected and selected[0].row() < len(cases):
            case = cases[selected[0].row()]
            if case.error_message:
                self.lbl_error.setText("失败原因（{}）：{} — {}".format(
                    case.case_id, case.error_code or "", case.error_message))
                return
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

    def set_recommendation(self, payload: dict, note: str = ""):
        """展示自动优化结束后的三方案卡片与六项指标比选（面向工程人员）。

        ``note`` 用于载入历史保存结果时的来源说明（普通完成回调不传）。
        """
        schemes = (payload or {}).get("schemes", [])
        if not schemes:
            self._show_reco_placeholder("尚未开始自动优化", 0)
            return
        self._has_recommendation = True
        self._reco_payload = payload
        self._reco_batch = str(payload.get("batch_id") or "") or None
        self.b_export_coords.setEnabled(True)
        self.detail_btn_row.setVisible(True)
        self.reco_status_widget.setVisible(False)
        self.lbl_reco_placeholder.setVisible(False)
        self.lbl_reco_reason.setVisible(True)
        self.reco_compare.setVisible(True)
        self.lbl_reco_limit_note.setVisible(True)
        reason_text = "共迭代 {} 代，终止原因：{}。{}".format(
            payload.get("generations", 0),
            payload.get("stop_reason", "—"),
            schemes[0].get("reason", "") if schemes else "",
        )
        if note:
            reason_text = "{} {}".format(note, reason_text)
        self.lbl_reco_reason.setText(reason_text)
        warnings = [w for w in (payload.get("pool_warnings") or []) if w]
        if warnings:
            self.lbl_reco_warning.setText(
                "⚠ 本次结果在约束自动放宽下生成：" + "；".join(warnings))
            self.lbl_reco_warning.setVisible(True)
        else:
            self.lbl_reco_warning.setText("")
            self.lbl_reco_warning.setVisible(False)
        for index, card in enumerate(self.reco_cards):
            if index >= len(schemes):
                card["frame"].setVisible(False)
                continue
            scheme = schemes[index]
            card["frame"].setVisible(True)
            card["frame"].setObjectName(
                "reco_card_primary" if index == 0 else "reco_card")
            card["frame"].style().unpolish(card["frame"])
            card["frame"].style().polish(card["frame"])
            card["title"].setText(scheme.get("label", ""))
            fitness = scheme.get("fitness", float("inf"))
            fit_text = "—" if not math.isfinite(fitness) else "{:.4f}".format(fitness)
            card["kpi"].setText(
                "临时墩：{} 个　适应度：{}　间距极差：{:.2f} m".format(
                    scheme.get("pier_count", "—"), fit_text,
                    float(scheme.get("spacing_spread") or 0.0)))
            reason_text = scheme.get("reason", "")
            card["reason"].setText(reason_text)
            card["reason"].setVisible(bool(reason_text))

        # 三张简图共用同一 X 坐标域，直观对比不同方案的墩位疏密
        all_xs = [
            float(p["x"]) for s in schemes for p in (s.get("piers") or [])
            if SchemeSketchWidget._to_num(p.get("x")) is not None
            and SchemeSketchWidget._to_num(p.get("y")) is not None
        ]
        domain = (min(all_xs), max(all_xs)) if all_xs else None
        for index, sketch in enumerate(self.scheme_sketches):
            if index >= len(schemes):
                sketch.set_placeholder("暂无该方案布置数据")
                continue
            sketch.set_scheme(schemes[index], domain)

        cfg = payload.get("fitness_config") or default_fitness_config()
        metrics = cfg.get("metrics") or default_fitness_config()["metrics"]
        self.reco_compare.setRowCount(len(metrics))
        for row, metric in enumerate(metrics):
            key = metric["key"]
            name = metric.get("name", METRIC_LABELS.get(key, key))
            limit = float(metric.get("limit_mpa", 0.0))
            placeholder = metric.get("limit_source") == "placeholder"
            self.reco_compare.setItem(
                row, 0, QTableWidgetItem("{} (MPa)".format(name)))
            self.reco_compare.setItem(
                row, 1, QTableWidgetItem(
                    "{:.1f}{}".format(limit, "（占位）" if placeholder else "")))
            for column, scheme in enumerate(schemes, start=2):
                value = self._to_float(
                    (scheme.get("indicators") or {}).get(key))
                if value is None:
                    text, color = "—", C_GRAY
                else:
                    margin = limit - value
                    text = "{:.1f}（余量 {:+.1f}）".format(value, margin)
                    color = (C_OVER if margin < 0
                             else C_WARN if value > 0.85 * limit else C_OK)
                item = QTableWidgetItem(text)
                item.setForeground(QBrush(color))
                self.reco_compare.setItem(row, column, item)

        if any(m.get("limit_source") == "placeholder" for m in metrics):
            self.lbl_reco_limit_note.setText(
                "注：标「占位」的限值为默认参考值，正式比选前请在「高级参数设置」中按设计条件确认。")
        else:
            self.lbl_reco_limit_note.setText("注：限值来自「高级参数设置」中的用户输入。")
        self.reco_group.setVisible(True)

    @staticmethod
    def _to_float(value):
        if value is None:
            return None
        if isinstance(value, dict):
            value = value.get("value")
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    def export_report(self):
        if self._snapshot is None:
            QMessageBox.warning(self, "提示", "暂无快照可导出")
            return
        path, selected = QFileDialog.getSaveFileName(
            self, "导出进度报告",
            str(runtime_paths.exports_dir() /
                "progress_report_{}.json".format(self._snapshot.task_id)),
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

    # ---------------- 导出方案坐标 ----------------
    def export_coordinates(self):
        """弹出选项对话框，把所选方案的临时墩 / 永久墩坐标导出为 CSV / JSON。"""
        payload = self._reco_payload
        if not payload or not payload.get("schemes"):
            QMessageBox.information(
                self, "提示", "尚无推荐方案，自动优化完成后才能导出坐标")
            return
        dialog = ExportCoordinatesDialog(payload, self)
        if dialog.exec_() != QDialog.Accepted:
            return
        indices = dialog.selected_indices()
        if not indices:
            QMessageBox.information(self, "提示", "请至少选择一个方案")
            return
        fmt = dialog.fmt()
        include_permanent = dialog.include_permanent()
        default_path = str(
            self._output_dir / coordinate_export.default_filename(payload, fmt))
        if fmt == "json":
            file_filter = "JSON 文件 (*.json)"
        else:
            file_filter = "CSV 文件 (*.csv)"
        path, _selected = QFileDialog.getSaveFileName(
            self, "导出方案坐标", default_path, file_filter)
        if not path:
            return
        suffix = "." + fmt
        if not path.lower().endswith(suffix):
            path += suffix
        try:
            schemes = coordinate_export.build_coordinates(
                payload, indices, include_permanent)
            written = coordinate_export.write_coordinates(
                payload, schemes, path, fmt)
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        row_count = len(coordinate_export.coordinate_rows(schemes))
        QMessageBox.information(
            self, "导出完成",
            "已导出 {} 行坐标（{}）。\n{}".format(
                row_count,
                "、".join(scheme["label"] for scheme in schemes),
                written))

    def open_scheme_detail(self):
        """打开「查看方案细节」：按用户所选方案与指标展示逐事件指标曲线。"""
        payload = self._reco_payload
        if not payload or not payload.get("schemes"):
            QMessageBox.information(
                self, "提示", "尚无推荐方案，自动优化完成后才能查看方案细节")
            return
        dialog = SchemeDetailDialog(
            payload, self._exchange_dir, self._output_dir,
            selection=self._detail_selection, parent=self)
        dialog.exec_()
        self._detail_selection = dialog.selection()

    # ---------------- 推荐结果载入（最近一次） ----------------
    def _recommendation_file(self, batch_id: str) -> Path:
        return self._output_dir / "Recommended_{}.json".format(batch_id)

    @staticmethod
    def _read_recommendation(path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict) or not data.get("schemes"):
            return None
        return data

    def _apply_loaded_recommendation(self, payload: dict, path: Path) -> None:
        batch = str(payload.get("batch_id") or "")
        if not batch:
            prefix = "Recommended_"
            stem = path.stem
            batch = stem[len(prefix):] if stem.startswith(prefix) else stem
            payload["batch_id"] = batch
        self.set_recommendation(
            payload, note="（已载入历史推荐结果：{}）".format(path.name))

    def load_latest_recommendation(self) -> bool:
        """启动时载入最近一次保存的推荐结果，便于直接查看与导出坐标。"""
        candidates = []
        for path in self._output_dir.glob("Recommended_*.json"):
            try:
                candidates.append((path.stat().st_mtime, path.name, path))
            except OSError:
                continue
        for _, _, path in sorted(candidates, reverse=True):
            payload = self._read_recommendation(path)
            if payload is None:
                continue
            self._apply_loaded_recommendation(payload, path)
            return True
        return False

    def load_recommendation_for_batch(self, batch_id: str) -> bool:
        """按批次载入其已保存的推荐结果；文件不存在或损坏返回 False。"""
        if not batch_id:
            return False
        path = self._recommendation_file(batch_id)
        if not path.is_file():
            return False
        payload = self._read_recommendation(path)
        if payload is None:
            return False
        payload["batch_id"] = payload.get("batch_id") or batch_id
        self._apply_loaded_recommendation(payload, path)
        return True

    def _sync_recommendation_with_batch(self, batch: str) -> None:
        """监视批次变化时切换推荐区：优先载入该批次结果，没有则回到占位。"""
        if not batch or self._reco_batch == batch:
            return
        if self.load_recommendation_for_batch(batch):
            return
        if self._has_recommendation:
            self._show_reco_placeholder("尚未开始自动优化", 0)
