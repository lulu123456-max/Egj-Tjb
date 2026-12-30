# -*- coding: utf-8 -*-
"""「查看方案细节」对话框：按用户所选方案与下拉框指标展示单张逐事件曲线。

数据来源：MetricTrace v1.0 旁路轨迹（``monitoring/metric_trace.py``）。
与现有「六项力学指标比选」不冲突：那里的六值是全过程最大绝对值，本弹窗
展示的是关键事件 after 工况的指标变化（契约 §7.2）。
"""
from __future__ import annotations

import html
import math
from datetime import datetime
from pathlib import Path

from src import runtime_paths

from PyQt5.QtCore import QPoint, QRect, QSize, Qt, pyqtSignal
from PyQt5.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QPainter, QPen, QPolygon,
)
from PyQt5.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from . import metric_trace as mt
from .progress_model import default_exchange_dir

# 方案固定配色与线型（与勾选顺序无关，且不靠颜色单独区分）
SCHEME_STYLES = (
    (QColor("#1E4E79"), Qt.SolidLine),
    (QColor("#F5A623"), Qt.DashLine),
    (QColor("#2E9E6B"), Qt.DotLine),
)

PLOT_BG = QColor("#FFFFFF")
PLOT_GRID = QColor("#EDF1F5")
PLOT_AXIS = QColor("#C8D2DC")
PLOT_TEXT = QColor("#52606D")
PLOT_MUTED = QColor("#8A97A6")
PLOT_LIMIT = QColor("#C62828")
PLOT_MARK_ON = QColor("#2F6FB5")
PLOT_MARK_OFF = QColor("#C08A3E")
PLOT_OVER_BG = QColor(198, 40, 40, 13)
CARD_LINE = QColor("#E2E8EE")

MONO_FONT = QFont("Consolas")
MONO_FONT.setPointSize(9)


def _nice_step(raw: float) -> float:
    """把任意刻度间隔收敛到 1/1.5/2/2.5/3/4/5/6/8/10 × 10^n。

    与常见图表库的 nice ticks 一致，避免出现 179/134 这类非整值刻度。
    """
    if not math.isfinite(raw) or raw <= 0:
        return 1.0
    exponent = math.floor(math.log10(raw))
    base = 10.0 ** exponent
    fraction = raw / base
    for multiple in (1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0):
        if fraction <= multiple + 1e-9:
            return multiple * base
    return 10.0 * base


def _separator(parent=None) -> QFrame:
    line = QFrame(parent)
    line.setObjectName("detail_hline")
    line.setFrameShape(QFrame.HLine)
    line.setFixedHeight(1)
    return line


class MetricPlotWidget(QWidget):
    """单指标逐事件折线图：nice 刻度、超限区、轴标题、事件轴标记、面积填充。"""

    focus_requested = pyqtSignal(object)  # metric_key

    def __init__(self, metric_key: str, name: str, limit: float | None,
                 parent=None):
        super().__init__(parent)
        self.metric_key = metric_key
        self.name = name
        self.limit = limit
        self._series: list[tuple[str, QColor, Qt.PenStyle, mt.MetricTrace]] = []
        self._launch_end = 1.0
        self._focused = False
        self._hover_point: tuple[float, float] | None = None
        self.setMinimumHeight(132)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)

    def set_series(self, series, launch_end: float):
        self._series = list(series)
        self._launch_end = float(launch_end) if launch_end and launch_end > 0 else 1.0
        self.update()

    def set_focused(self, focused: bool):
        self._focused = bool(focused)
        self.update()

    def _plot_rect(self):
        return QRect(56, 22, max(self.width() - 76, 10),
                     max(self.height() - 76, 10))

    def _y_scale(self) -> tuple[float, float, int]:
        """返回 (y_max, step, 网格数)：只按当前指标数据与限值定标。"""
        values: list[float] = []
        for _label, _color, _style, trace in self._series:
            values.extend(v for _d, v in trace.curve_points(self.metric_key))
        peak = max(values, default=0.0)
        limit = (float(self.limit)
                 if self.limit is not None and math.isfinite(self.limit) else 0.0)
        target = max(peak * 1.08, limit * 1.02, 1.0)
        step = _nice_step(target / 5)
        count = max(4, int(math.ceil(target / step - 1e-9)))
        return step * count, step, count

    def _y_max(self) -> float:
        return self._y_scale()[0]

    def _x_max(self) -> float:
        """横轴上限自适应到事件覆盖范围，避免全长铺开导致右侧大片空白。"""
        distances = [d for _label, _color, _style, trace in self._series
                     for d, _value in trace.curve_points(self.metric_key)]
        peak = max(distances, default=0.0)
        return min(self._launch_end, max(peak * 1.06, 1.0))

    def _x(self, distance: float, rect: QRect) -> float:
        x_max = self._x_max()
        return rect.left() + rect.width() * (
            max(0.0, min(distance, x_max)) / x_max)

    def _y(self, value: float, rect: QRect, y_max: float) -> float:
        return rect.bottom() - rect.height() * (value / y_max)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), PLOT_BG)
        painter.setPen(QPen(QColor("#D8DEE6") if self._focused else CARD_LINE, 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        rect = self._plot_rect()
        y_max, step, count = self._y_scale()
        x_max = self._x_max()
        limit = (float(self.limit)
                 if self.limit is not None and math.isfinite(self.limit) else None)

        # 轴标题（画布顶部与底部，不再把单位塞进图表标题）
        axis_font = QFont()
        axis_font.setPointSize(8)
        painter.setFont(axis_font)
        painter.setPen(QPen(PLOT_MUTED))
        painter.drawText(8, 15, "MPa")
        axis_text = "顶推距离 (m)"
        if x_max < self._launch_end - 1e-6:
            axis_text += " · 顶推全长 {:g} m".format(self._launch_end)
        painter.drawText(rect.left(), self.height() - 19, rect.width(), 14,
                         Qt.AlignHCenter | Qt.AlignVCenter, axis_text)

        # 限值以上的超限区：让上半部空白具有语义
        if limit is not None and limit < y_max:
            y_limit = int(self._y(limit, rect, y_max))
            painter.fillRect(QRect(rect.left(), rect.top(), rect.width(),
                                   max(y_limit - rect.top(), 0)), PLOT_OVER_BG)
            painter.setPen(QPen(QColor(198, 40, 40, 170)))
            painter.drawText(rect.left() + 6, rect.top() + 14, "超限区")

        # 水平网格与 Y 轴 nice 刻度
        small = QFont()
        small.setPointSize(8)
        painter.setFont(small)
        for index in range(count + 1):
            y = rect.bottom() - rect.height() * index / count
            painter.setPen(QPen(PLOT_GRID))
            painter.drawLine(rect.left(), int(y), rect.right(), int(y))
            painter.setPen(QPen(PLOT_TEXT))
            painter.drawText(4, int(y) + 3, "{:g}".format(step * index))

        # 坐标轴与 X 刻度
        painter.setPen(QPen(PLOT_AXIS))
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())
        painter.drawLine(rect.left(), rect.top(), rect.left(), rect.bottom())
        for index in range(5):
            x = rect.left() + rect.width() * index / 4
            painter.drawLine(int(x), rect.bottom(), int(x), rect.bottom() + 3)
            painter.setPen(QPen(PLOT_TEXT))
            painter.drawText(int(x) - 18, rect.bottom() + 4, 36, 14,
                             Qt.AlignHCenter | Qt.AlignVCenter,
                             "{:g}".format(x_max * index / 4))
            painter.setPen(QPen(PLOT_AXIS))

        # 限值线（带白底标签，避免压在网格线上）
        if limit is not None and limit <= y_max:
            y = int(self._y(limit, rect, y_max))
            painter.setPen(QPen(PLOT_LIMIT, 1.2, Qt.DashLine))
            painter.drawLine(rect.left(), y, rect.right(), y)
            text = "限值 {:g} MPa".format(limit)
            painter.fillRect(QRect(rect.right() - 96, y - 16, 94, 14), PLOT_BG)
            painter.setPen(QPen(PLOT_LIMIT))
            painter.drawText(rect.right() - 96, y - 16, 94, 14,
                             Qt.AlignRight | Qt.AlignVCenter, text)

        # 曲线：聚焦方案淡色面积填充 + 折线 + 数据点
        for pos, (_label, color, style, trace) in enumerate(self._series):
            points = trace.curve_points(self.metric_key)
            if not points:
                continue
            coords = [(self._x(d, rect), self._y(v, rect, y_max))
                      for d, v in points]
            if pos == 0:
                fill = QColor(color.red(), color.green(), color.blue(), 20)
                polygon = QPolygon(
                    [QPoint(int(x), int(y)) for x, y in coords]
                    + [QPoint(int(coords[-1][0]), rect.bottom()),
                       QPoint(int(coords[0][0]), rect.bottom())])
                painter.setPen(Qt.NoPen)
                painter.setBrush(QBrush(fill))
                painter.drawPolygon(polygon)
            painter.setPen(QPen(color, 2.2 if self._focused else 1.6, style))
            for (x1, y1), (x2, y2) in zip(coords, coords[1:]):
                painter.drawLine(int(x1), int(y1), int(x2), int(y2))
            painter.setBrush(QBrush(color))
            painter.setPen(Qt.NoPen)
            for x, y in coords:
                painter.drawEllipse(QPoint(int(x), int(y)), 3, 3)
            # 末端当前值标签
            end_x, end_y = coords[-1]
            end_text = "{:.2f}".format(points[-1][1])
            box_w, box_h = 56, 18
            box_x = int(end_x) + 8
            if box_x + box_w > rect.right():
                box_x = int(end_x) - box_w - 8
            box_y = max(int(end_y) - box_h - 8, rect.top() + 2)
            painter.setBrush(QBrush(color))
            painter.drawRoundedRect(box_x, box_y, box_w, box_h, 4, 4)
            painter.setPen(QPen(QColor("#FFFFFF")))
            painter.drawText(box_x, box_y, box_w, box_h,
                             Qt.AlignCenter, end_text)

        # 事件轴标记：贴在 X 轴下方，按距离去重，与曲线不再脱节
        if self._series:
            trace = self._series[0][3]
            seen: set[int] = set()
            for event in trace.events:
                x = int(self._x(event.distance, rect))
                if x in seen:
                    continue
                seen.add(x)
                on = event.event == "on"
                color = PLOT_MARK_ON if on else PLOT_MARK_OFF
                painter.setPen(QPen(color))
                painter.setBrush(QBrush(color))
                top = rect.bottom() + 22
                if on:
                    painter.drawPolygon(QPolygon([
                        QPoint(x, top), QPoint(x - 3, top + 6),
                        QPoint(x + 3, top + 6)]))
                else:
                    painter.drawPolygon(QPolygon([
                        QPoint(x, top + 6), QPoint(x - 3, top),
                        QPoint(x + 3, top)]))

        if self._hover_point is not None:
            x, y = self._hover_point
            painter.setPen(QPen(PLOT_AXIS, 1, Qt.DashLine))
            painter.drawLine(int(x), rect.top(), int(x), rect.bottom())
            painter.setPen(QPen(PLOT_TEXT))
            painter.drawText(int(x) + 4, int(y) - 4,
                             "{:.1f}".format(self._value_at_x(x, rect, y_max)))

    def _value_at_x(self, x: float, rect: QRect, y_max: float) -> float:
        x_max = self._x_max()
        distance = max(0.0, min((x - rect.left()) / rect.width(), 1.0)) * x_max
        for _label, _color, _style, trace in self._series:
            for event_dist, value in trace.curve_points(self.metric_key):
                if abs(event_dist - distance) < x_max * 0.02:
                    return value
        return 0.0

    def mouseMoveEvent(self, event):
        rect = self._plot_rect()
        x = event.pos().x()
        if rect.left() <= x <= rect.right():
            y_max = self._y_max()
            self._hover_point = (x, self._y(self._value_at_x(x, rect, y_max), rect, y_max))
            d = max(0.0, min((x - rect.left()) / rect.width(), 1.0)) * self._x_max()
            lines = ["顶推距离：{:.3f} m".format(d)]
            if self._series:
                label, _color, _style, trace = self._series[0]
                nearest = min(trace.events, key=lambda e: abs(e.distance - d), default=None)
                if nearest is not None:
                    lines.insert(0, "{} · {}".format(label, nearest.stage_name))
                    lines.append("{} / {} · {} · {:.3f} m".format(
                        nearest.pier_id, nearest.pier_no,
                        "上墩" if nearest.event == "on" else "脱离",
                        nearest.distance))
                    for key in mt.METRIC_KEYS:
                        value = nearest.metrics.get(key)
                        lines.append("{}：{}".format(
                            mt.METRIC_NAMES.get(key, key),
                            "—" if value is None else "{:.3f} MPa".format(value)))
            self.setToolTip("\n".join(lines))
        else:
            self._hover_point = None
            self.setToolTip("")
        self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hover_point = None
        self.setToolTip("")
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        self.focus_requested.emit(self.metric_key)
        super().mousePressEvent(event)


class SchemeLegendWidget(QWidget):
    """紧凑图形化图例：实际颜色与线型的线段样例，嵌入图表卡片标题栏。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items: list[tuple[str, QColor, Qt.PenStyle, int]] = []
        self.setFixedHeight(24)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)

    def sizeHint(self):
        font = QFont()
        font.setPointSize(8)
        metrics = QFontMetrics(font)
        width = 8
        for label, _color, _style, count in self._items:
            width += 27 + metrics.width(
                "{}（{} 事件）".format(label, count)) + 14
        return QSize(max(width, 40), 24)

    def minimumSizeHint(self):
        return self.sizeHint()

    def set_items(self, items):
        self._items = list(items)
        self.updateGeometry()
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        font = QFont()
        font.setPointSize(8)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        y = self.height() // 2
        x = 4
        for label, color, style, count in self._items:
            painter.setPen(QPen(color, 2, style))
            painter.drawLine(x, y, x + 22, y)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawEllipse(x + 9, y - 2, 4, 4)
            x += 27
            text = "{}（{} 事件）".format(label, count)
            painter.setPen(QPen(PLOT_TEXT))
            painter.drawText(x, y + 4, text)
            x += metrics.width(text) + 14


class SchemeDetailDialog(QDialog):
    """查看方案细节：勾选方案（可多选），下拉框选择单个指标，绘图区只显示一张图。"""

    def __init__(self, payload: dict, exchange_dir=None, output_dir=None,
                 selection: dict | None = None, parent=None):
        super().__init__(parent)
        self.setObjectName("scheme_detail_dialog")
        self.setWindowTitle("查看方案细节")
        self.setModal(True)
        self._payload = payload or {}
        self._exchange_dir = exchange_dir or default_exchange_dir()
        self._output_dir = Path(output_dir) if output_dir else runtime_paths.exports_dir()
        self._schemes = list(self._payload.get("schemes") or [])
        self._previous_selection = dict(selection or {})
        cfg = self._payload.get("fitness_config") or {}
        self._metric_cfg = {
            item["key"]: item for item in (cfg.get("metrics") or [])
            if isinstance(item, dict) and "key" in item
        }
        self._limits: dict[str, float | None] = {}
        for key in mt.METRIC_KEYS:
            item = self._metric_cfg.get(key)
            limit = (item or {}).get("limit_mpa")
            try:
                self._limits[key] = float(limit) if limit is not None else None
            except (TypeError, ValueError):
                self._limits[key] = None

        # 定点加载三方案轨迹
        batch = str(self._payload.get("batch_id") or "")
        self._traces: list[mt.MetricTrace | None] = []
        self._warnings: list[str] = []
        for scheme in self._schemes:
            case_id = str(scheme.get("case_id") or "")
            trace, warnings = mt.load_trace_for_scheme(
                self._exchange_dir, batch, case_id)
            self._traces.append(trace)
            self._warnings.extend(warnings)
            if trace is not None:
                self._warnings.extend(
                    mt.trace_exceeds_main(trace, scheme.get("indicators")))

        initial_keys = (self._previous_selection or {}).get("metric_keys")
        self._focus_metric = (
            initial_keys[0]
            if isinstance(initial_keys, list) and initial_keys
            and initial_keys[0] in mt.METRIC_KEYS
            else mt.METRIC_KEYS[0])
        self._plots: dict[str, MetricPlotWidget] = {}
        self._focus_scheme = 0
        self._setup_ui()
        self._apply_selection(self._previous_selection)
        self.setMinimumSize(1000, 660)
        self.resize(1120, 760)

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(10)

        body = QHBoxLayout()
        body.setSpacing(12)
        body.addWidget(self._build_select_panel(), 0)
        body.addWidget(self._build_view_panel(), 1)
        layout.addLayout(body, 1)

        layout.addWidget(_separator(self))
        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.lbl_detail_note = QLabel("")
        self.lbl_detail_note.setWordWrap(True)
        self.lbl_detail_note.setObjectName("lbl_step_hint")
        footer.addWidget(self.lbl_detail_note, 1)
        self.b_export = QPushButton("导出轨迹 CSV")
        self.b_export.setObjectName("detail_minor_btn")
        self.b_export.clicked.connect(self.export_csv)
        self.b_close = QPushButton("关闭")
        self.b_close.setObjectName("detail_primary")
        self.b_close.clicked.connect(self.accept)
        footer.addWidget(self.b_export)
        footer.addWidget(self.b_close)
        layout.addLayout(footer)

    def _show_help(self):
        QMessageBox.information(
            self, "关于方案细节",
            "曲线取自 MetricTrace v1.0 旁路轨迹，仅统计关键事件"
            "（上墩 / 脱离）after 工况的六项指标；\n"
            "「六项力学指标比选」中的数值为全过程最大绝对值，两者不是同一口径。\n\n"
            "当前批次：{}\n限值取自适应度配置，红色虚线以上为超限区。".format(
                self._payload.get("batch_id") or "—"))

    def _section(self, vbox, text: str):
        label = QLabel(text)
        label.setObjectName("detail_section")
        vbox.addWidget(label)

    def _build_select_panel(self) -> QWidget:
        panel = QWidget(self)
        panel.setFixedWidth(212)
        panel.setObjectName("detail_select_panel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(12, 12, 12, 12)
        vbox.setSpacing(8)

        self._section(vbox, "对比方案")
        self._scheme_checks: list[QCheckBox] = []
        for index, scheme in enumerate(self._schemes):
            label = scheme.get("label", "方案 {}".format(index + 1))
            trace = self._traces[index] if index < len(self._traces) else None
            text = label if trace is not None else "{}（无轨迹）".format(label)
            check = QCheckBox(text)
            check.setEnabled(trace is not None)
            check.setProperty("scheme_index", index)
            check.stateChanged.connect(self._refresh_graph)
            vbox.addWidget(check)
            self._scheme_checks.append(check)
        scheme_btns = QHBoxLayout()
        scheme_btns.setSpacing(8)
        b_all = QPushButton("全选")
        b_all.setObjectName("detail_minor_btn")
        b_all.clicked.connect(lambda: self._set_schemes(range(len(self._scheme_checks))))
        b_only = QPushButton("仅推荐")
        b_only.setObjectName("detail_minor_btn")
        b_only.clicked.connect(lambda: self._set_schemes([0]))
        scheme_btns.addWidget(b_all)
        scheme_btns.addWidget(b_only)
        vbox.addLayout(scheme_btns)

        vbox.addWidget(_separator(panel))
        self._section(vbox, "查看指标")
        self._metric_combo = QComboBox(self)
        for key in mt.METRIC_KEYS:
            self._metric_combo.addItem(mt.METRIC_NAMES.get(key, key), key)
        self._metric_combo.setToolTip("选择要在折线图中显示的单项指标")
        self._metric_combo.currentIndexChanged.connect(self._refresh_graph)
        vbox.addWidget(self._metric_combo)

        vbox.addWidget(_separator(panel))
        self._section(vbox, "指标概览")
        self.lbl_metric_info = QLabel("")
        self.lbl_metric_info.setWordWrap(True)
        self.lbl_metric_info.setObjectName("detail_info_card")
        self.lbl_metric_info.setAlignment(Qt.AlignTop)
        vbox.addWidget(self.lbl_metric_info)

        vbox.addWidget(_separator(panel))
        self._section(vbox, "方案概览")
        self.lbl_scheme_info = QLabel("")
        self.lbl_scheme_info.setWordWrap(True)
        self.lbl_scheme_info.setObjectName("detail_scheme_card")
        self.lbl_scheme_info.setAlignment(Qt.AlignTop)
        self.lbl_scheme_info.setMinimumHeight(130)
        vbox.addWidget(self.lbl_scheme_info, 1)
        return panel

    def _build_view_panel(self) -> QWidget:
        panel = QWidget(self)
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(10)

        plot_card = QFrame(panel)
        plot_card.setObjectName("detail_plot_card")
        pv = QVBoxLayout(plot_card)
        pv.setContentsMargins(12, 10, 12, 8)
        pv.setSpacing(6)
        ph = QHBoxLayout()
        ph.setSpacing(8)
        self.lbl_plot_title = QLabel("")
        self.lbl_plot_title.setObjectName("detail_plot_title")
        ph.addWidget(self.lbl_plot_title)
        b_help = QPushButton("?")
        b_help.setObjectName("detail_help")
        b_help.setFixedSize(22, 22)
        b_help.setToolTip("查看口径说明与批次信息")
        b_help.clicked.connect(self._show_help)
        ph.addWidget(b_help)
        ph.addStretch(1)
        event_hint = QLabel("▲ 上墩　▼ 脱离")
        event_hint.setObjectName("detail_event_hint")
        ph.addWidget(event_hint)
        self.legend = SchemeLegendWidget(plot_card)
        ph.addWidget(self.legend)
        pv.addLayout(ph)
        self.scroll = QScrollArea(plot_card)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self._plot_host = QWidget(self.scroll)
        self._plot_grid = QGridLayout(self._plot_host)
        self._plot_grid.setContentsMargins(0, 0, 0, 0)
        self._plot_grid.setSpacing(6)
        self.scroll.setWidget(self._plot_host)
        pv.addWidget(self.scroll, 1)
        vbox.addWidget(plot_card, 3)

        table_card = QFrame(panel)
        table_card.setObjectName("detail_table_card")
        tv = QVBoxLayout(table_card)
        tv.setContentsMargins(12, 10, 12, 12)
        tv.setSpacing(8)
        th = QHBoxLayout()
        th.setSpacing(8)
        table_title = QLabel("事件明细")
        table_title.setObjectName("detail_table_title")
        table_hint = QLabel("按方案分页 · 每行对应一次上墩 / 脱离")
        table_hint.setObjectName("lbl_step_hint")
        th.addWidget(table_title)
        th.addWidget(table_hint)
        th.addStretch(1)
        tv.addLayout(th)
        self.table_tabs = QTabWidget(table_card)
        self.table_tabs.setObjectName("detail_table_tabs")
        self.table_tabs.setMinimumHeight(240)
        self.table_tabs.currentChanged.connect(self._on_table_tab_changed)
        tv.addWidget(self.table_tabs, 1)
        vbox.addWidget(table_card, 2)
        return panel

    @property
    def table(self):
        """兼容旧访问：返回当前方案页签的明细表。"""
        return self.table_tabs.currentWidget()

    def _apply_selection(self, selection: dict):
        scheme_idx = selection.get("scheme_indices")
        if not isinstance(scheme_idx, list):
            scheme_idx = [0]
        self._set_schemes(
            [i for i in scheme_idx if 0 <= i < len(self._scheme_checks)
             and self._scheme_checks[i].isEnabled()])
        metric_keys = selection.get("metric_keys")
        if isinstance(metric_keys, list) and metric_keys:
            self._set_metrics(metric_keys)

    def selection(self) -> dict:
        return {
            "scheme_indices": self.selected_schemes(),
            "metric_keys": self.selected_metrics(),
        }

    def _set_schemes(self, indices):
        allowed = set(indices)
        for index, check in enumerate(self._scheme_checks):
            check.setChecked(index in allowed and check.isEnabled())
        self._refresh_graph()

    def _set_metrics(self, keys):
        """兼容旧调用：取列表中第一个合法指标设为下拉框当前项。"""
        for key in keys or []:
            index = self._metric_combo.findData(key)
            if index >= 0:
                if index == self._metric_combo.currentIndex():
                    self._refresh_graph()
                else:
                    self._metric_combo.setCurrentIndex(index)
                return
        self._refresh_graph()

    def selected_schemes(self) -> list[int]:
        return [i for i, check in enumerate(self._scheme_checks)
                if check.isChecked() and check.isEnabled()]

    def selected_metrics(self) -> list[str]:
        key = self._metric_combo.currentData()
        return [key] if key in mt.METRIC_KEYS else [mt.METRIC_KEYS[0]]

    def _refresh_graph(self, *_args):
        indices = self.selected_schemes()
        keys = self.selected_metrics()
        if indices and self._focus_scheme not in indices:
            self._focus_scheme = indices[0]
        self._focus_metric = keys[0] if keys else mt.METRIC_KEYS[0]
        self.b_export.setEnabled(bool(indices))

        while self._plot_grid.count():
            item = self._plot_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._plots.clear()

        active_traces = [self._traces[i] for i in indices]
        launch_end = max((t.launch_end for t in active_traces if t), default=1.0)
        series = [
            (self._schemes[i].get("label", "方案 {}".format(i + 1)),
             SCHEME_STYLES[pos % len(SCHEME_STYLES)][0],
             SCHEME_STYLES[pos % len(SCHEME_STYLES)][1],
             self._traces[i])
            for pos, i in enumerate(indices)
        ]
        self.legend.set_items([
            (label, color, style, len(trace.events))
            for label, color, style, trace in series
        ])
        key = self._focus_metric
        name = mt.METRIC_NAMES.get(key, key)
        limit = self._limits.get(key)
        self.lbl_plot_title.setText("{} (MPa)".format(name))
        limit_text = "—" if limit is None else "{:g} MPa".format(limit)
        self.lbl_metric_info.setText(
            "{}<br/>限值 <b>{}</b><br/>已选 {} 个方案".format(
                html.escape(name), limit_text, len(indices)))
        self._update_scheme_overview(indices, key)

        if not indices:
            self._plot_grid.addWidget(QLabel(
                "请在左侧勾选至少一个方案"), 0, 0, 1, 2)
            self.table_tabs.clear()
            self.lbl_detail_note.setText("")
            return

        plot = MetricPlotWidget(key, name, limit, self)
        plot.set_series(series, launch_end)
        plot.set_focused(True)
        plot.focus_requested.connect(self._on_plot_focused)
        self._plots[key] = plot
        plot.setMinimumHeight(220)
        self._plot_grid.addWidget(plot, 0, 0, 1, 2)

        notes = []
        if not any(self._traces):
            notes.append("该批次未记录逐事件数据（需 A 侧启用 MetricTrace 后以新任务号重跑）")
        else:
            if self._warnings:
                notes.append("校验提示：{} 条".format(len(self._warnings)))
            if any(self._traces[i] is None for i in indices):
                notes.append("部分方案无逐事件轨迹，已跳过")
        self.lbl_detail_note.setText("；".join(notes))
        self._fill_table()

    def _update_scheme_overview(self, indices, key):
        """把左栏下半空白变成有用的方案概览信息。"""
        if not indices:
            self.lbl_scheme_info.setText("未选择方案")
            return
        blocks = []
        for i in indices:
            trace = self._traces[i]
            scheme = self._schemes[i]
            label = html.escape(str(scheme.get("label", "方案 {}".format(i + 1))))
            piers = len(scheme.get("piers") or [])
            indicators = scheme.get("indicators") or {}
            main_value = indicators.get(key)
            try:
                main_text = ("—" if main_value is None
                             else "{:.2f} MPa".format(float(main_value)))
            except (TypeError, ValueError):
                main_text = "—"
            env = trace.envelope.get(key) if trace is not None else None
            blocks.append(
                "<p style='margin:0 0 7px 0'><b>{}</b> · {} 墩 · {} 事件<br/>"
                "峰值 {} · 全过程 {}</p>".format(
                    label, piers,
                    len(trace.events) if trace is not None else 0,
                    "—" if env is None else "{:.2f}".format(env),
                    main_text.replace(" MPa", "")))
        self.lbl_scheme_info.setText("".join(blocks))

    def _on_plot_focused(self, metric_key):
        if metric_key in mt.METRIC_KEYS:
            self._set_metrics([metric_key])

    def _on_table_selected(self):
        table = self.sender()
        if isinstance(table, QTableWidget):
            index = table.property("scheme_index")
            if isinstance(index, int):
                self._focus_scheme = index

    def _on_table_tab_changed(self, tab_index):
        table = self.table_tabs.widget(tab_index)
        if isinstance(table, QTableWidget):
            index = table.property("scheme_index")
            if isinstance(index, int):
                self._focus_scheme = index

    def _fill_table(self):
        """按方案分页展示事件明细，避免多方案混排。"""
        indices = self.selected_schemes()
        key = self._focus_metric
        self.table_tabs.blockSignals(True)
        self.table_tabs.clear()
        active = -1
        for i in indices:
            trace = self._traces[i]
            if trace is None:
                continue
            label = self._schemes[i].get("label", "方案 {}".format(i + 1))
            table = QTableWidget(len(trace.events), 7)
            table.setHorizontalHeaderLabels([
                "序号", "距离(m)", "墩号", "墩序", "事件", "工况名",
                "当前指标(MPa)",
            ])
            table.setEditTriggers(QAbstractItemView.NoEditTriggers)
            table.setSelectionBehavior(QAbstractItemView.SelectRows)
            table.setAlternatingRowColors(True)
            table.verticalHeader().setVisible(False)
            table.verticalHeader().setDefaultSectionSize(26)
            header = table.horizontalHeader()
            header.setSectionResizeMode(5, QHeaderView.Stretch)
            for column, width in ((0, 52), (1, 84), (2, 64), (3, 52),
                                  (4, 64), (6, 116)):
                table.setColumnWidth(column, width)
            table.setProperty("scheme_index", i)
            for row_no, event in enumerate(trace.events):
                value = event.metrics.get(key)
                values = [
                    str(event.seq), "{:.3f}".format(event.distance),
                    event.pier_id, str(event.pier_no),
                    "上墩" if event.event == "on" else "脱离",
                    event.stage_name,
                    "—" if value is None else "{:.3f}".format(value),
                ]
                for column, text in enumerate(values):
                    cell = QTableWidgetItem(text)
                    if column in (1, 3, 6):
                        cell.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                        cell.setFont(MONO_FONT)
                    elif column == 0:
                        cell.setTextAlignment(Qt.AlignCenter)
                    table.setItem(row_no, column, cell)
            table.itemSelectionChanged.connect(self._on_table_selected)
            self.table_tabs.addTab(
                table, "{}（{} 事件）".format(label, len(trace.events)))
            if i == self._focus_scheme and active < 0:
                active = self.table_tabs.count() - 1
        self.table_tabs.blockSignals(False)
        if active >= 0:
            self.table_tabs.setCurrentIndex(active)
            current = self.table_tabs.currentWidget()
            if current is not None and current.rowCount():
                current.selectRow(0)

    def export_csv(self):
        indices = self.selected_schemes()
        keys = self.selected_metrics()
        if not indices or not keys:
            return
        items = [
            (self._schemes[i].get("label", "方案 {}".format(i + 1)), self._traces[i])
            for i in indices if self._traces[i] is not None
        ]
        if not items:
            QMessageBox.information(self, "提示", "所选方案均没有逐事件轨迹数据")
            return
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        default_path = str(
            self._output_dir / "方案指标轨迹_{}_{}.csv".format(
                self._payload.get("batch_id") or "unknown", stamp))
        path, _selected = QFileDialog.getSaveFileName(
            self, "导出方案指标轨迹", default_path, "CSV 文件 (*.csv)")
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path += ".csv"
        try:
            rows = mt.export_trace_csv(path, items, keys)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QMessageBox.information(
            self, "导出完成",
            "已导出 {} 行逐事件指标。\n{}".format(rows, path))
