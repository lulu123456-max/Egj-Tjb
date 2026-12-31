# -*- coding: utf-8 -*-
"""PyQt5 栅格建模交互组件。

包含：
1. 施工图纸导入；
2. 区域框选；
3. 两控制点仿射标定；
4. 禁布 / 可行栅格标记；
5. 栅格约束 JSON 导出；
6. B -> A AnalysisRequest 坐标 JSON 导出。
"""

import math
import os
from datetime import datetime

from src import runtime_paths

from ..qt_runtime import configure_qt_environment

configure_qt_environment()

from PyQt5.QtCore import QEvent, Qt, QRectF, QPointF, pyqtSignal  # noqa: E402
from PyQt5.QtGui import (
    QBrush, QColor, QFont, QPainter, QPainterPath, QPen, QPixmap,
)
from PyQt5.QtWidgets import (
    QAbstractSpinBox, QButtonGroup, QCheckBox, QComboBox, QDialog,
    QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QGroupBox, QGraphicsDropShadowEffect,
    QGridLayout, QHBoxLayout, QInputDialog, QLabel, QMessageBox, QPushButton,
    QSlider, QVBoxLayout, QWidget,
    QGraphicsScene, QGraphicsView, QGraphicsRectItem, QGraphicsPathItem,
    QGraphicsPixmapItem, QGraphicsEllipseItem, QSpinBox, QStackedWidget,
)

from ..optimization.exchange_bridge import (
    export_analysis_request,
    request_filename,
)
from ..monitoring.progress_model import default_exchange_dir
from ..optimization.config import default_fitness_config
from ..optimization.ga import GeneticSolver, permanent_pier_violations
from .affine import AffineTransformer
from .grid_model import GridModel, gap_stats

MODE_NONE, MODE_SELECT, MODE_CALIB, MODE_MARK, MODE_ERASE, MODE_PERMANENT = range(6)

# 等间距可行方案数低于该值时，才提示用户是否改用非等间距布置
VARIABLE_LAYOUT_THRESHOLD = 20

# 永久墩（蓝紫菱形）与临时候选点（红圆）差异化配色，供图例与绘制共用
PERMANENT_COLOR = QColor(138, 43, 226)
PERMANENT_FILL = QColor(138, 43, 226, 170)
CANDIDATE_COLOR = QColor(200, 0, 0)
CANDIDATE_FILL = QColor(200, 0, 0, 150)
# 右键删除永久墩时的命中半径（图像像素），避免要求毫米级精确点击
PERMANENT_PICK_PX = 12.0

# 非等间距参数推荐组合：由代理试算（100m 名义桥 / 200m 大跨径桥，多种子
# 10 代）比较收敛速度与布局覆盖后给出，数值顺序与界面参数顺序一致。
VARIABLE_PRESET_KEYS = (
    "gap_ratio_max", "max_gap", "dirichlet_alpha", "skew_sigma",
    "similarity_gap",
)
VARIABLE_LAYOUT_PRESETS = (
    {
        "name": "自定义",
        "values": None,
        "hint": "手动拖动下方拉条或输入数值。",
    },
    {
        "name": "均衡推荐（默认）",
        "values": {
            "gap_ratio_max": 3.0, "max_gap": 60.0,
            "dirichlet_alpha": 8.0, "skew_sigma": 0.15,
            "similarity_gap": 0.2,
        },
        "hint": "比值 3.0 / 跨 60 m / α 8 / σ 0.15 / 阈值 0.2："
                "兼顾前期收敛速度与方案多样性，适合大多数情况。",
    },
    {
        "name": "效率优先",
        "values": {
            "gap_ratio_max": 2.0, "max_gap": 50.0,
            "dirichlet_alpha": 16.0, "skew_sigma": 0.05,
            "similarity_gap": 0.2,
        },
        "hint": "比值 2.0 / 跨 50 m / α 16 / σ 0.05 / 阈值 0.2："
                "收紧可行域并聚焦等分附近，前期收敛更快，适合快速得到可用方案。",
    },
    {
        "name": "方案多样性优先",
        "values": {
            "gap_ratio_max": 4.0, "max_gap": 80.0,
            "dirichlet_alpha": 2.0, "skew_sigma": 0.35,
            "similarity_gap": 1.2,
        },
        "hint": "比值 4.0 / 跨 80 m / α 2 / σ 0.35 / 阈值 1.2："
                "扩大间距探索范围并加强近似方案抑制，覆盖更广但收敛更慢。",
    },
    {
        "name": "稳健保守",
        "values": {
            "gap_ratio_max": 2.0, "max_gap": 45.0,
            "dirichlet_alpha": 16.0, "skew_sigma": 0.08,
            "similarity_gap": 0.4,
        },
        "hint": "比值 2.0 / 跨 45 m / α 16 / σ 0.08 / 阈值 0.4："
                "更严格控制最大跨度与均匀性、采用小步扰动，适合对悬臂跨敏感的场景。",
    },
)


def _make_slider_param_row(value, lo, hi, decimals, suffix="", tooltip=""):
    """创建“拉条 + 数值框”组合控件，返回 (行容器, 滑条, 数值框)。

    数值框保留原有 ``value()`` / ``setValue()`` 接口，供参数读取与测试复用；
    拉条与数值框双向同步，滑条步距为 ``10^-decimals``。
    """
    decimals = int(decimals)
    scale = 10 ** decimals
    box = QDoubleSpinBox()
    box.setDecimals(decimals)
    box.setRange(float(lo), float(hi))
    box.setSingleStep(1.0 / scale)
    box.setValue(float(value))
    if suffix:
        box.setSuffix(suffix)
    box.setButtonSymbols(QAbstractSpinBox.NoButtons)
    box.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    box.setFixedWidth(74)
    box.setToolTip(tooltip)

    slider = QSlider(Qt.Horizontal)
    slider.setRange(int(round(lo * scale)), int(round(hi * scale)))
    slider.setSingleStep(1)
    slider.setPageStep(max(1, int(round((hi - lo) * scale / 10.0))))
    slider.setValue(int(round(float(value) * scale)))
    slider.setMinimumWidth(90)
    slider.setToolTip(tooltip)

    slider.valueChanged.connect(lambda v: box.setValue(v / float(scale)))
    box.valueChanged.connect(lambda v: slider.setValue(int(round(v * scale))))

    row = QWidget()
    row.setObjectName("variable_slider_row")
    row_layout = QHBoxLayout(row)
    row_layout.setContentsMargins(0, 0, 0, 0)
    row_layout.setSpacing(8)
    row_layout.addWidget(slider, 1)
    row_layout.addWidget(box, 0)
    return row, slider, box


class GridGraphicsView(QGraphicsView):
    """支持框选、控制点拾取、禁区标记、滚轮缩放和中键平移的视图。"""

    ZOOM_FACTOR = 1.15

    def __init__(self, tab):
        super().__init__()
        self.tab = tab
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.NoDrag)
        self.setMouseTracking(True)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.AnchorViewCenter)
        self._pan_start = None

    def wheelEvent(self, event):
        if not self.tab.pixmap_item:
            event.ignore()
            return
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        factor = self.ZOOM_FACTOR if delta > 0 else 1.0 / self.ZOOM_FACTOR
        self.scale(factor, factor)
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MiddleButton:
            self._pan_start = event.pos()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        if event.button() in (Qt.LeftButton, Qt.RightButton):
            self.tab.on_view_press(event)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._pan_start is not None and event.buttons() & Qt.MiddleButton:
            delta = event.pos() - self._pan_start
            self._pan_start = event.pos()
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - delta.y())
            event.accept()
            return
        self.tab.on_view_move(event)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MiddleButton:
            self._pan_start = None
            self.setCursor(Qt.ArrowCursor)
            event.accept()
            return
        self.tab.on_view_release(event)
        super().mouseReleaseEvent(event)

    def fit_image(self):
        scene_rect = self.scene().sceneRect() if self.scene() else QRectF()
        if scene_rect.width() > 0:
            self.resetTransform()
            self.fitInView(scene_rect, Qt.KeepAspectRatio)


class GridTab(QWidget):
    """栅格建模主控件。"""

    # 初始种群导出成功后发出：{task_id, exchange_dir}，主窗口据此切到监控页并自动启动 M4
    population_exported = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode = MODE_NONE
        self.image_path = None
        self.pixmap_item = None
        self.img_pts = []
        self.world_pts = []
        self.affine = None
        self.region_img = None       # 已提交的框选区域（图像坐标）
        self.region_item = None      # 已提交区域的常驻显示图元
        self._rubber_origin = None   # 正在拖拽的临时原点
        self.grid = None
        self.press_cell = None
        self.candidate_points = []
        self.candidate_items = []
        self.permanent_items = []    # 永久墩图元（差异化显示）
        self._candidate_variant_index = 0  # 重复点击生成候选点位时的方案轮换游标
        self._candidate_config_key_cache = None  # 上一次生成点位的配置指纹
        self._validation_population = []   # 「初始种群校验」缓存的种群个体
        self._validation_solver = None
        self._validation_index = 0
        self._validation_config_key = None
        # 默认自动判断：每次按当前配置默认等间距评估，仅在可行方案少于
        # 阈值并经用户确认后采用非等间距；用户也可在非运行状态下手动切换。
        self._layout_mode = "uniform"
        self._layout_override = None
        self._optimization_locked = False
        self._layout_decision_key = None
        self._layout_decision_mode = None

        self._setup_ui()

    # ---------------- UI ----------------
    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        content = QHBoxLayout()
        content.setSpacing(10)
        root.addLayout(content, 1)

        # ---- 左栏：操作流程步骤按钮 + 图例 + 优化约束 ----
        nav = QFrame(self)
        nav.setObjectName("nav_panel")
        nav.setFixedWidth(184)
        nav_layout = QVBoxLayout(nav)
        nav_layout.setContentsMargins(10, 12, 10, 12)
        nav_layout.setSpacing(4)
        nav_title = QLabel("操作流程")
        nav_title.setObjectName("lbl_section_title")
        nav_layout.addWidget(nav_title)
        self.step_labels = []
        self.step_group = QButtonGroup(self)
        self.step_group.setExclusive(True)
        for index, text in enumerate((
                "① 加载施工图纸", "② 框选研究区域", "③ 控制点标定",
                "④ 生成栅格", "⑤ 禁布 / 永久墩标记",
                "⑥ 初始种群校验", "⑦ 开始自动优化")):
            button = QPushButton(text)
            button.setObjectName("btn_step")
            button.setCheckable(True)
            button.setMinimumHeight(32)
            self.step_group.addButton(button, index)
            button.clicked.connect(
                lambda _checked=False, idx=index: self._on_step_clicked(idx)
            )
            nav_layout.addWidget(button)
            self.step_labels.append(button)
        legend_title = QLabel("图例")
        legend_title.setObjectName("lbl_section_title")
        nav_layout.addSpacing(12)
        nav_layout.addWidget(legend_title)
        legend = QLabel(
            "● 红圆=临时候选点　■ 紫方块=永久墩（双排 ±Y 成对）")
        legend.setObjectName("lbl_step_hint")
        legend.setWordWrap(True)
        nav_layout.addWidget(legend)

        # 常驻优化约束：紧跟图例下方，与流程导航、图例合成完整左栏
        constraint_title = QLabel("优化约束")
        constraint_title.setObjectName("lbl_section_title")
        nav_layout.addSpacing(12)
        nav_layout.addWidget(constraint_title)
        constraint_box = QWidget(nav)
        constraint_layout = QVBoxLayout(constraint_box)
        constraint_layout.setContentsMargins(0, 0, 0, 0)
        constraint_layout.setSpacing(3)

        def add_constraint(label_text, widget):
            caption = QLabel(label_text)
            caption.setObjectName("lbl_constraint")
            constraint_layout.addWidget(caption)
            constraint_layout.addWidget(widget)

        self.lbl_layout_mode = QLabel("自动判断（默认等间距）")
        self.lbl_layout_mode.setWordWrap(True)
        self.lbl_layout_mode.setToolTip(
            "默认按等间距评估；当等间距可行方案少于 {} 种时，"
            "会提示是否改用非等间距布置并确认非等间距参数".format(
                VARIABLE_LAYOUT_THRESHOLD))
        layout_mode_checks = QWidget()
        layout_mode_checks_layout = QHBoxLayout(layout_mode_checks)
        layout_mode_checks_layout.setContentsMargins(0, 0, 0, 0)
        layout_mode_checks_layout.setSpacing(8)
        self.chk_layout_uniform = QCheckBox("等间距")
        self.chk_layout_uniform.setChecked(True)
        self.chk_layout_variable = QCheckBox("非等间距")
        self.chk_layout_uniform.setToolTip(
            "勾选表示当前采用等间距布置；点击另一项切换，取消勾选恢复自动判断"
            "（默认等间距）。自动优化运行中或暂停时锁定，停止后可切换")
        self.chk_layout_variable.setToolTip(
            "勾选表示当前采用非等间距布置；点击另一项切换，取消勾选恢复自动判断"
            "（默认等间距）。自动优化运行中或暂停时锁定，停止后可切换")
        layout_mode_checks_layout.addWidget(self.chk_layout_uniform)
        layout_mode_checks_layout.addWidget(self.chk_layout_variable)
        layout_mode_checks_layout.addStretch(1)
        self.chk_layout_uniform.toggled.connect(
            lambda checked: self._on_layout_mode_toggled("uniform", checked))
        self.chk_layout_variable.toggled.connect(
            lambda checked: self._on_layout_mode_toggled("variable", checked))
        layout_mode_box = QWidget()
        layout_mode_layout = QVBoxLayout(layout_mode_box)
        layout_mode_layout.setContentsMargins(0, 0, 0, 0)
        layout_mode_layout.setSpacing(2)
        layout_mode_layout.addWidget(self.lbl_layout_mode)
        layout_mode_layout.addWidget(layout_mode_checks)
        add_constraint("临时墩布置方式", layout_mode_box)

        self.sp_nmin = QSpinBox()
        self.sp_nmin.setRange(1, 50)
        self.sp_nmin.setValue(3)
        add_constraint("最少临时墩列数", self.sp_nmin)

        self.sp_nmax = QSpinBox()
        self.sp_nmax.setRange(1, 50)
        self.sp_nmax.setValue(8)
        add_constraint("最多临时墩列数", self.sp_nmax)

        self.sp_spacing_tol = QDoubleSpinBox()
        self.sp_spacing_tol.setRange(0.0, 50.0)
        self.sp_spacing_tol.setSingleStep(0.5)
        self.sp_spacing_tol.setDecimals(2)
        self.sp_spacing_tol.setValue(2.0)
        self.sp_spacing_tol.setSuffix(" m")
        self.sp_spacing_tol.setToolTip(
            "临时墩间距差容许值：有永久墩时，全线相邻支承间距（临时墩与"
            "永久墩锚点）的极差上限，默认 2.0 m；「生成候选点位」、初始种群"
            "与自动优化共用此值筛选间距均匀的方案，无可行方案时自动放宽并提示")
        add_constraint("临时墩间距差容许值", self.sp_spacing_tol)

        self.sp_fitness_tol = QDoubleSpinBox()
        self.sp_fitness_tol.setRange(0.0, 50.0)
        self.sp_fitness_tol.setSingleStep(0.5)
        self.sp_fitness_tol.setDecimals(2)
        self.sp_fitness_tol.setValue(1.0)
        self.sp_fitness_tol.setSuffix(" %")
        self.sp_fitness_tol.setToolTip(
            "主推荐方案的力学容许偏差：六项指标均不超限且适应度与全局最优"
            "相对差不超过该百分比时，取其中临时墩数最少的方案；0% 表示"
            "只在力学得分完全相同的情况下比较墩数")
        add_constraint("力学最优容许偏差", self.sp_fitness_tol)
        nav_layout.addWidget(constraint_box)

        # 高级参数收进独立窗口，左栏只留一个入口按钮，避免主界面折叠跳动
        self.b_advanced = QPushButton("高级参数设置…")
        self.b_advanced.setObjectName("btn_advanced")
        self.b_advanced.setToolTip(
            "打开独立窗口设置遗传算法参数与六项力学限值 / 权重")
        self.b_advanced.clicked.connect(self.open_advanced_params)
        nav_layout.addSpacing(8)
        nav_layout.addWidget(self.b_advanced)
        nav_layout.addStretch(1)
        content.addWidget(nav)

        # ---- 中栏：图纸画布 + 悬浮缩放工具 + 非模态提示条 ----
        center = QVBoxLayout()
        center.setSpacing(8)
        canvas = QFrame(self)
        canvas.setObjectName("canvas_frame")
        self._canvas = canvas
        canvas_grid = QGridLayout(canvas)
        canvas_grid.setContentsMargins(0, 0, 0, 0)
        self.scene = QGraphicsScene(self)
        self.view = GridGraphicsView(self)
        self.view.setScene(self.scene)
        canvas_grid.addWidget(self.view, 0, 0)

        zoom_bar = QFrame(canvas)
        zoom_bar.setObjectName("zoom_bar")
        zoom_layout = QHBoxLayout(zoom_bar)
        zoom_layout.setContentsMargins(6, 6, 6, 6)
        zoom_layout.setSpacing(4)
        b_fit = QPushButton("适应窗口")
        b_fit.setToolTip("恢复整图显示；滚轮缩放，中键拖动平移")
        b_fit.clicked.connect(lambda: self.view.fit_image())
        b_in = QPushButton("＋")
        b_in.setFixedWidth(30)
        b_in.clicked.connect(lambda: self.view.scale(1.2, 1.2))
        b_out = QPushButton("－")
        b_out.setFixedWidth(30)
        b_out.clicked.connect(lambda: self.view.scale(1 / 1.2, 1 / 1.2))
        zoom_layout.addWidget(b_fit)
        zoom_layout.addWidget(b_in)
        zoom_layout.addWidget(b_out)
        canvas_grid.addWidget(zoom_bar, 0, 0, Qt.AlignTop | Qt.AlignRight)
        center.addWidget(canvas, 1)

        # ---- 功能卡：贴着左栏、浮在画布左缘弹出 ----
        self._step_titles = (
            "① 加载施工图纸", "② 框选研究区域", "③ 控制点标定",
            "④ 生成栅格", "⑤ 禁布 / 永久墩标记",
            "⑥ 初始种群校验", "⑦ 开始自动优化")
        self._active_step = 0
        self._step_card = QFrame(canvas)
        self._step_card.setObjectName("step_card")
        self._step_card.setFixedWidth(252)
        shadow = QGraphicsDropShadowEffect(self._step_card)
        shadow.setBlurRadius(18)
        shadow.setOffset(2, 4)
        shadow.setColor(QColor(15, 35, 55, 70))
        self._step_card.setGraphicsEffect(shadow)
        card_layout = QVBoxLayout(self._step_card)
        card_layout.setContentsMargins(10, 8, 10, 10)
        card_layout.setSpacing(6)
        card_header = QHBoxLayout()
        card_header.setSpacing(4)
        self._step_card_title = QLabel(self._step_titles[0])
        self._step_card_title.setObjectName("step_card_title")
        card_header.addWidget(self._step_card_title, 1)
        self._step_card_close = QPushButton("×")
        self._step_card_close.setObjectName("step_card_close")
        self._step_card_close.setFixedSize(22, 22)
        self._step_card_close.setToolTip("收起功能卡（点击左栏步骤可再次弹出）")
        self._step_card_close.clicked.connect(self._hide_step_card)
        card_header.addWidget(self._step_card_close)
        card_layout.addLayout(card_header)
        card_divider = QFrame(self._step_card)
        card_divider.setObjectName("step_card_divider")
        card_divider.setFixedHeight(1)
        card_layout.addWidget(card_divider)
        self._step_stack = QStackedWidget(self._step_card)
        self._step_stack.setObjectName("step_card_stack")
        card_layout.addWidget(self._step_stack)
        canvas.installEventFilter(self)

        page_layouts = []
        for _ in range(7):
            page = QWidget(self._step_stack)
            page.setObjectName("step_card_page")
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(0, 2, 0, 0)
            page_layout.setSpacing(6)
            self._step_stack.addWidget(page)
            page_layouts.append(page_layout)

        def add_button(layout, text, slot, checkable=False):
            button = QPushButton(text)
            button.setCheckable(checkable)
            button.clicked.connect(slot)
            layout.addWidget(button)
            return button

        def add_hint(layout, text):
            hint = QLabel(text)
            hint.setObjectName("lbl_step_hint")
            hint.setWordWrap(True)
            layout.addWidget(hint)
            return hint

        # ①②③ 的动作入口放在卡片内：点击卡片主按钮执行，左栏步骤只负责切换卡片
        load_page = page_layouts[0]
        self.b_load = add_button(load_page, "加载施工图纸", self.load_image)
        self.b_load.setObjectName("btn_card_action")
        add_hint(load_page,
                 "选择工程图纸文件（PNG / JPG 等）；"
                 "加载成功后自动进入 ② 框选研究区域。")

        self.b_region = add_button(
            page_layouts[1], "框选研究区域",
            lambda: self.set_mode(MODE_SELECT), True)
        self.b_region.setObjectName("btn_card_action")
        add_hint(page_layouts[1],
                 "点击后在画布上按住左键拖拽矩形区域；"
                 "松开完成后自动进入 ③ 控制点标定。")

        self.b_calib = add_button(
            page_layouts[2], "控制点标定（2 点）",
            lambda: self.set_mode(MODE_CALIB), True)
        self.b_calib.setObjectName("btn_card_action")
        add_hint(page_layouts[2],
                 "点击后依次在图上点选 2 个已知控制点并输入工程坐标；"
                 "标定完成后自动进入 ④ 生成栅格。")

        grid_page = page_layouts[3]
        self.b_grid = add_button(grid_page, "生成栅格", self.build_grid)
        self.b_grid.setObjectName("btn_card_action")

        form = QFormLayout()
        self.sp_grid = QDoubleSpinBox()
        self.sp_grid.setRange(0.1, 5.0)
        self.sp_grid.setSingleStep(0.1)
        self.sp_grid.setValue(0.5)
        self.sp_grid.setSuffix(" m")
        form.addRow("栅格尺寸", self.sp_grid)

        self.sp_min_spacing = QDoubleSpinBox()
        self.sp_min_spacing.setRange(0.5, 50.0)
        self.sp_min_spacing.setSingleStep(0.5)
        self.sp_min_spacing.setValue(10.0)
        self.sp_min_spacing.setSuffix(" m")
        self.sp_min_spacing.setToolTip("任意两个临时墩之间的最小距离")
        self.sp_min_spacing.valueChanged.connect(self._on_min_spacing_changed)
        form.addRow("最小墩间距", self.sp_min_spacing)

        self.sp_y_amp = QDoubleSpinBox()
        self.sp_y_amp.setRange(0.5, 100.0)
        self.sp_y_amp.setSingleStep(0.1)
        self.sp_y_amp.setDecimals(2)
        self.sp_y_amp.setValue(15.8)
        self.sp_y_amp.setSuffix(" m")
        self.sp_y_amp.setToolTip(
            "两排临时墩的 y 坐标为 ±该值，关于 y=0 对称；默认 15.8 m")
        form.addRow("支墩 Y 幅值 (±)", self.sp_y_amp)

        self.sp_dir = QDoubleSpinBox()
        self.sp_dir.setRange(-360, 360)
        self.sp_dir.setValue(0.0)
        self.sp_dir.setSuffix(" °")
        form.addRow("顶推方向方位角", self.sp_dir)
        grid_page.addLayout(form)

        # ⑤ 禁布 / 永久墩标记：两列紧凑排布，卡片内一屏显示
        mark_page = page_layouts[4]
        mark_grid = QGridLayout()
        mark_grid.setSpacing(5)
        self.grp_mode = QButtonGroup(self)
        self.b_mark = QPushButton("标记禁布")
        self.b_erase = QPushButton("恢复可行")
        for index, button in enumerate((self.b_mark, self.b_erase)):
            button.setCheckable(True)
            self.grp_mode.addButton(button, index)
        self.b_mark.setChecked(True)
        self.grp_mode.buttonClicked.connect(
            lambda: self.set_mode(
                MODE_MARK if self.b_mark.isChecked() else MODE_ERASE
            )
        )
        mark_grid.addWidget(self.b_mark, 0, 0)
        mark_grid.addWidget(self.b_erase, 0, 1)

        self.b_mark_permanent = QPushButton("永久墩标记模式")
        self.b_mark_permanent.setCheckable(True)
        self.b_mark_permanent.setToolTip(
            "在图上点选永久墩的 X 位置，自动成对生成 ±Y 双排永久墩（自由坐标，不吸附格栅）")
        self.b_mark_permanent.clicked.connect(
            lambda: self.set_mode(
                MODE_PERMANENT if self.b_mark_permanent.isChecked() else MODE_NONE)
        )
        self.b_finish_permanent = QPushButton("完成点选")
        self.b_finish_permanent.setToolTip("结束永久墩点选并确认已录入的永久墩")
        self.b_finish_permanent.clicked.connect(self.finish_permanent_picking)
        self.b_finish_permanent.setEnabled(False)
        self.b_input_permanent = QPushButton("按 X 录入…")
        self.b_input_permanent.setToolTip(
            "手动输入工程坐标 X，自动成对生成 ±Y 双排永久墩")
        self.b_input_permanent.clicked.connect(self.input_permanent_pier)
        self.b_clear_permanent = QPushButton("清除全部永久墩")
        self.b_clear_permanent.clicked.connect(self.clear_permanent_piers)
        mark_grid.addWidget(self.b_mark_permanent, 1, 0)
        mark_grid.addWidget(self.b_finish_permanent, 1, 1)
        mark_grid.addWidget(self.b_input_permanent, 2, 0)
        mark_grid.addWidget(self.b_clear_permanent, 2, 1)
        self.b_clear = QPushButton("清空禁布标记")
        self.b_clear.clicked.connect(self.clear_marks)
        mark_grid.addWidget(self.b_clear, 3, 0, 1, 2)
        mark_page.addLayout(mark_grid)

        candidate_page = page_layouts[5]
        self.b_random = QPushButton("初始种群校验")
        self.b_random.setObjectName("btn_card_action")
        self.b_random.setToolTip(
            "默认按等间距生成初始种群并在图纸上校验；当等间距可行方案"
            "少于 {} 种时会提示是否采用非等间距并确认参数；"
            "重复点击可轮换查看种群中的不同方案".format(
                VARIABLE_LAYOUT_THRESHOLD))
        self.b_random.clicked.connect(self.validate_initial_population)
        self.b_load_grid = QPushButton("载入栅格约束 JSON")
        self.b_load_grid.clicked.connect(self.import_grid)
        for button in (self.b_random, self.b_load_grid):
            candidate_page.addWidget(button)
        add_hint(candidate_page,
                 "默认按等间距生成初始种群并画在图纸上；若等间距可行方案"
                 "少于 {} 种，会提示是否改用非等间距布置并确认参数。"
                 "重复点击可轮换查看不同个体。".format(
                     VARIABLE_LAYOUT_THRESHOLD))

        optimize_page = page_layouts[6]
        add_hint(optimize_page,
                 "在左栏常驻的「优化约束」中设置列数与间距差容许值，"
                 "点击右下角「⑦ 开始自动优化」启动；优化进度与三方案推荐"
                 "在「② 数据交换与计算进度」页查看。")

        for layout in page_layouts:
            layout.addStretch(1)

        # 主按钮固定在画布右下，与提示条同一行
        self.b_ga_init = QPushButton("⑦ 开始自动优化")
        self.b_ga_init.setObjectName("b_ga_init")
        self.b_ga_init.setMinimumWidth(190)
        self.b_ga_init.clicked.connect(self.generate_initial_population)
        self.auto_optimize_enabled = False
        self.solver = None

        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(8)
        self.lbl_info = QLabel("未加载图纸")
        self.lbl_info.setObjectName("lbl_hint_bar")
        self.lbl_info.setWordWrap(True)
        bottom_row.addWidget(self.lbl_info, 1)
        bottom_row.addWidget(self.b_ga_init)
        center.addLayout(bottom_row)
        content.addLayout(center, 1)

        # ---- 高级参数独立窗口（非模态，不占用主界面布局）----
        dialog = QDialog(self)
        dialog.setObjectName("advanced_dialog")
        dialog.setWindowTitle("高级参数设置")
        dialog.setModal(False)
        dialog_layout = QVBoxLayout(dialog)
        dialog_layout.setContentsMargins(14, 12, 14, 12)
        dialog_layout.setSpacing(10)

        def adv_label(text):
            label = QLabel(text)
            label.setObjectName("lbl_adv_param")
            return label

        advanced_layout = QHBoxLayout()
        advanced_layout.setSpacing(10)
        dialog_layout.addLayout(advanced_layout, 1)

        # ---- 遗传算法参数（下方内嵌非等间距参数组，不增加窗口宽度）----
        ga_group = QGroupBox("遗传算法参数")
        ga_outer = QVBoxLayout(ga_group)
        ga_cols = QHBoxLayout()
        ga_outer.addLayout(ga_cols, 1)
        ga_form = QFormLayout()
        ga_form_right = QFormLayout()
        ga_cols.addLayout(ga_form, 1)
        ga_cols.addLayout(ga_form_right, 1)

        self.sp_pop = QSpinBox()
        self.sp_pop.setRange(4, 500)
        self.sp_pop.setValue(16)
        self.sp_pop.setToolTip("每代个体（方案）数量，建议 16~20 以维持双目标前沿多样性")
        ga_form.addRow(adv_label("种群规模"), self.sp_pop)

        self.sp_maxgen = QSpinBox()
        self.sp_maxgen.setRange(1, 5000)
        self.sp_maxgen.setValue(200)
        ga_form.addRow(adv_label("最大迭代代数"), self.sp_maxgen)

        self.sp_elite = QSpinBox()
        self.sp_elite.setRange(0, 100)
        self.sp_elite.setValue(2)
        self.sp_elite.setToolTip(
            "双目标精英：力学最优与支墩最少各保留 1 个（设为 1 时仅保力学最优）")
        ga_form.addRow(adv_label("精英保留数"), self.sp_elite)

        self.sp_pc = QDoubleSpinBox()
        self.sp_pc.setRange(0.0, 1.0)
        self.sp_pc.setSingleStep(0.05)
        self.sp_pc.setValue(0.8)
        ga_form.addRow(adv_label("交叉概率"), self.sp_pc)

        self.sp_pm = QDoubleSpinBox()
        self.sp_pm.setRange(0.0, 1.0)
        self.sp_pm.setSingleStep(0.05)
        self.sp_pm.setValue(0.2)
        self.sp_pm.setToolTip("y 与 x 两类变异各自以此概率触发")
        ga_form.addRow(adv_label("变异概率"), self.sp_pm)

        self.sp_sigma_y = QDoubleSpinBox()
        self.sp_sigma_y.setRange(0.0, 100.0)
        self.sp_sigma_y.setSingleStep(0.5)
        self.sp_sigma_y.setValue(3.0)
        self.sp_sigma_y.setSuffix(" m")
        # Y 幅值已固定为上方输入框的值，y 变异不再生效
        self.sp_sigma_y.setEnabled(False)
        self.sp_sigma_y.setToolTip(
            "Y 幅值固定为上方“支墩 Y 幅值 (±)”输入值时，Y 变异不生效")
        ga_form_right.addRow(adv_label("y 变异步长（已停用）"), self.sp_sigma_y)

        self.sp_sigma_x = QDoubleSpinBox()
        self.sp_sigma_x.setRange(0.0, 100.0)
        self.sp_sigma_x.setSingleStep(0.5)
        self.sp_sigma_x.setValue(3.0)
        self.sp_sigma_x.setSuffix(" m")
        self.sp_sigma_x.setToolTip("x 变异的高斯步长（改起点/终点/间距）")
        ga_form_right.addRow(adv_label("x 变异步长"), self.sp_sigma_x)

        self.sp_seed = QSpinBox()
        self.sp_seed.setRange(-1, 2147483647)
        self.sp_seed.setValue(-1)
        self.sp_seed.setToolTip("-1 表示不固定随机种子（每次不同）")
        ga_form_right.addRow(adv_label("随机种子"), self.sp_seed)

        similarity_tip = (
            "近似结构抑制阈值：子代与已有方案的布局综合差异小于该值时重新"
            "抽样替换。等间距模式为各段等分数差之和（默认 2.0）；非等间距"
            "模式再叠加间距比例 L1 距离（默认 0.2）。切换布置方式时重置为"
            "对应默认值，仍可手动修改；越大越严格，0 表示关闭近似抑制")
        sim_row = QHBoxLayout()
        sim_row.setContentsMargins(0, 0, 0, 0)
        sim_row.addWidget(adv_label("近似结构差异阈值"))
        sim_row_widget, self.sl_similarity_gap, self.sp_similarity_gap = (
            _make_slider_param_row(
                2.0, 0.0, 10.0, 1, tooltip=similarity_tip))
        sim_row.addWidget(sim_row_widget, 1)
        ga_outer.addLayout(sim_row)

        # ---- 非等间距参数组（等间距模式下整体禁用）----
        var_group = QGroupBox("非等间距参数（方案数不足并确认采用后生效）")
        var_outer = QVBoxLayout(var_group)
        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.addWidget(adv_label("推荐参数组合"))
        self.cb_variable_preset = QComboBox()
        for preset in VARIABLE_LAYOUT_PRESETS:
            self.cb_variable_preset.addItem(preset["name"])
        self.cb_variable_preset.setToolTip(
            "选择推荐参数组合会自动同步下方 5 个参数；也可手动调整任一参数"
            "（组合将显示为“自定义”）。推荐组合来自代理收敛与覆盖试算，"
            "实际工程仍应先校核最大跨度与间距比安全限值")
        preset_row.addWidget(self.cb_variable_preset, 1)
        var_outer.addLayout(preset_row)
        self.lbl_variable_preset_hint = QLabel()
        self.lbl_variable_preset_hint.setObjectName("lbl_step_hint")
        self.lbl_variable_preset_hint.setWordWrap(True)
        var_outer.addWidget(self.lbl_variable_preset_hint)
        var_form = QFormLayout()
        var_outer.addLayout(var_form)

        ratio_row, self.sl_gap_ratio_max, self.sp_gap_ratio_max = (
            _make_slider_param_row(
                3.0, 1.5, 5.0, 1,
                tooltip="全线最大/最小相邻支承间距比上限（安全阀）；"
                        "越小越接近等分"))
        var_form.addRow(adv_label("最大/最小间距比上限"), ratio_row)

        gap_row, self.sl_max_gap, self.sp_max_gap = (
            _make_slider_param_row(
                60.0, 20.0, 120.0, 1, suffix=" m",
                tooltip="绝对最大悬臂跨硬上限，超过即判不可行"))
        var_form.addRow(adv_label("最大悬臂跨上限"), gap_row)

        alpha_row, self.sl_dirichlet_alpha, self.sp_dirichlet_alpha = (
            _make_slider_param_row(
                8.0, 1.0, 40.0, 1,
                tooltip="初始间距比例的 Dirichlet 集中度；越大越接近等分"))
        var_form.addRow(adv_label("初始集中度 α"), alpha_row)

        sigma_row, self.sl_skew_sigma, self.sp_skew_sigma = (
            _make_slider_param_row(
                0.15, 0.02, 0.5, 2,
                tooltip="间距变异幅度，随代数线性退火到 35%"))
        var_form.addRow(adv_label("间距变异幅度 σ"), sigma_row)

        self._variable_param_boxes = {
            "gap_ratio_max": self.sp_gap_ratio_max,
            "max_gap": self.sp_max_gap,
            "dirichlet_alpha": self.sp_dirichlet_alpha,
            "skew_sigma": self.sp_skew_sigma,
            "similarity_gap": self.sp_similarity_gap,
        }
        self._applying_variable_preset = False
        for box in self._variable_param_boxes.values():
            box.valueChanged.connect(self._on_variable_param_edited)
        self.cb_variable_preset.currentIndexChanged.connect(
            self._on_variable_preset_changed)
        self._refresh_variable_preset_selection()

        ga_outer.addWidget(var_group)
        self._variable_param_group = var_group
        var_group.setEnabled(False)
        advanced_layout.addWidget(ga_group, 1)

        # ---- 适应度函数参数（六项力学指标限值/权重 + 超限惩罚系数）----
        fitness_group = QGroupBox("适应度函数参数")
        fitness_layout = QVBoxLayout(fitness_group)

        self.sp_penalty_big = QDoubleSpinBox()
        self.sp_penalty_big.setRange(0.0, 1000000000.0)
        self.sp_penalty_big.setDecimals(1)
        self.sp_penalty_big.setValue(10000.0)
        self.sp_penalty_big.setToolTip("任一力学指标超限时的惩罚倍率")
        penalty_row = QHBoxLayout()
        penalty_row.addWidget(adv_label("超限惩罚系数"))
        penalty_row.addWidget(self.sp_penalty_big)
        penalty_row.addStretch(1)
        fitness_layout.addLayout(penalty_row)

        metrics_grid = QGridLayout()
        metrics_grid.addWidget(adv_label("力学指标"), 0, 0)
        metrics_grid.addWidget(adv_label("限值 (MPa)"), 0, 1)
        metrics_grid.addWidget(adv_label("权重"), 0, 2)
        self._fitness_metric_keys = []
        self._fitness_limit_boxes = {}
        self._fitness_weight_boxes = {}
        for row, metric in enumerate(default_fitness_config()["metrics"], start=1):
            key = metric["key"]
            name = metric["name"]
            self._fitness_metric_keys.append(key)

            sp_limit = QDoubleSpinBox()
            sp_limit.setRange(1.0, 100000.0)
            sp_limit.setDecimals(1)
            sp_limit.setValue(float(metric["limit_mpa"]))
            sp_limit.setSuffix(" MPa")
            self._fitness_limit_boxes[key] = sp_limit

            sp_weight = QDoubleSpinBox()
            sp_weight.setRange(0.0, 1.0)
            sp_weight.setDecimals(4)
            sp_weight.setSingleStep(0.01)
            sp_weight.setValue(float(metric["weight"]))
            sp_weight.valueChanged.connect(self._on_weight_changed)

            metrics_grid.addWidget(adv_label(name), row, 0)
            metrics_grid.addWidget(sp_limit, row, 1)
            metrics_grid.addWidget(sp_weight, row, 2)
            self._fitness_weight_boxes[key] = sp_weight
        fitness_layout.addLayout(metrics_grid)

        self.lbl_weight_sum = QLabel()
        self.lbl_weight_sum.setWordWrap(True)
        fitness_layout.addWidget(self.lbl_weight_sum)
        self._update_weight_sum()
        advanced_layout.addWidget(fitness_group, 1)

        advanced_hint = QLabel("修改即时生效，关闭本窗口即可。")
        advanced_hint.setObjectName("lbl_step_hint")
        advanced_hint.setWordWrap(True)
        dialog_layout.addWidget(advanced_hint)
        advanced_footer = QHBoxLayout()
        advanced_footer.addStretch(1)
        b_close_advanced = QPushButton("关闭")
        b_close_advanced.setObjectName("btn_card_action")
        b_close_advanced.setMinimumWidth(88)
        b_close_advanced.clicked.connect(dialog.close)
        advanced_footer.addWidget(b_close_advanced)
        dialog_layout.addLayout(advanced_footer)
        dialog.setMinimumWidth(860)
        dialog.adjustSize()
        self._advanced_dialog = dialog

        for button, idx in ((self.b_load, 0), (self.b_grid, 3),
                            (self.b_random, 5), (self.b_load_grid, 5),
                            (self.b_ga_init, 6)):
            button.clicked.connect(
                lambda _checked=False, i=idx: self._update_step_highlight(i))
        self._update_step_highlight(0)

        self.hover_item = QGraphicsRectItem()
        self.hover_item.setPen(QPen(QColor(255, 140, 0), 1.5))
        self.hover_item.setBrush(QBrush(QColor(255, 140, 0, 60)))
        self.hover_item.hide()

        # 永久墩点选时的自由坐标光标：竖线 + 鼠标 X 处 ±Y 成对预瞄点
        self.permanent_cursor_item = QGraphicsPathItem()
        self.permanent_cursor_item.setPen(
            QPen(QColor(138, 43, 226), 1.5, Qt.DashLine))
        self.permanent_cursor_item.setZValue(25)
        self.permanent_cursor_item.hide()
        self.scene.addItem(self.permanent_cursor_item)

        self.rect_item = QGraphicsRectItem()
        self.rect_item.setPen(QPen(QColor(0, 120, 215), 2, Qt.DashLine))
        self.rect_item.setZValue(20)
        self.rect_item.hide()
        self.scene.addItem(self.rect_item)

        # 已提交区域用独立图元常驻显示，不再与拖拽橡皮筋共用 rect_item
        self.region_item = QGraphicsRectItem()
        self.region_item.setPen(QPen(QColor(0, 160, 90), 2, Qt.SolidLine))
        self.region_item.setBrush(QBrush(QColor(0, 160, 90, 30)))
        self.region_item.setZValue(19)
        self.region_item.hide()
        self.scene.addItem(self.region_item)

        self.grid_path_item = None
        self.forbid_path_item = None

    # ---------------- 状态 ----------------
    def eventFilter(self, obj, event):
        if (obj is getattr(self, "_canvas", None)
                and event.type() == QEvent.Resize):
            self._position_step_card()
        return super().eventFilter(obj, event)

    def _position_step_card(self):
        """把功能卡贴到画布左缘（紧邻左栏），高度随内容并在画布内收敛。"""
        card = getattr(self, "_step_card", None)
        canvas = getattr(self, "_canvas", None)
        if card is None or canvas is None:
            return
        card.setMaximumHeight(max(120, canvas.height() - 20))
        card.adjustSize()
        card.move(10, 10)
        card.raise_()

    def _show_step_card(self):
        card = getattr(self, "_step_card", None)
        if card is None:
            return
        self._position_step_card()
        card.show()
        card.raise_()

    def _hide_step_card(self):
        card = getattr(self, "_step_card", None)
        if card is not None:
            card.hide()

    def _fit_step_card_height(self):
        """让功能卡高度贴合当前步骤内容，避免短步骤底部出现大片留白。"""
        stack = getattr(self, "_step_stack", None)
        card = getattr(self, "_step_card", None)
        if stack is None or card is None:
            return
        page = stack.currentWidget()
        if page is None:
            return
        layout = page.layout()
        page_width = max(120, card.width() - 20)
        if layout is not None:
            layout.activate()
            if layout.hasHeightForWidth():
                height = layout.heightForWidth(page_width)
            else:
                height = layout.sizeHint().height()
        else:
            height = page.sizeHint().height()
        stack.setFixedHeight(max(40, int(height)))
        card.adjustSize()

    def _update_step_highlight(self, index):
        """切换左栏步骤按钮选中态，并在画布左缘弹出对应步骤的功能卡。"""
        if not (0 <= index < len(getattr(self, "step_labels", ()))):
            return
        self._active_step = index
        for i, button in enumerate(self.step_labels):
            active = (i == index)
            button.setChecked(active)
            button.setObjectName(
                "btn_step_active" if active else "btn_step")
            button.style().unpolish(button)
            button.style().polish(button)
        stack = getattr(self, "_step_stack", None)
        if stack is not None and index < stack.count():
            stack.setCurrentIndex(index)
        title = getattr(self, "_step_card_title", None)
        if title is not None:
            title.setText(self._step_titles[index])
        self._fit_step_card_height()
        self._show_step_card()

    def _on_step_clicked(self, index):
        """点击左栏步骤按钮：仅高亮该步骤并弹出对应功能卡，具体动作在卡内执行。"""
        self._update_step_highlight(index)

    def open_advanced_params(self):
        """打开高级参数独立窗口（非模态，始终复用同一实例，不挤动主界面）。"""
        dialog = getattr(self, "_advanced_dialog", None)
        if dialog is None:
            return
        if not dialog.isVisible():
            dialog.adjustSize()
            parent = self.window()
            if parent is not None and parent.isVisible():
                center = parent.frameGeometry().center()
                dialog.move(center.x() - dialog.width() // 2,
                            center.y() - dialog.height() // 2)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def set_mode(self, mode):
        self.mode = mode
        for button in (self.b_region, self.b_calib, self.b_mark, self.b_erase,
                       self.b_mark_permanent):
            button.setChecked(False)

        if mode == MODE_SELECT:
            self.b_region.setChecked(True)
            # 再次点击“框选”表示重新框选，先清掉旧的提交区域
            self.region_img = None
            self._hide_region_item()
            self.status("按住左键拖拽矩形区域，松开完成框选")
        elif mode == MODE_CALIB:
            self.img_pts, self.world_pts = [], []
            self.b_calib.setChecked(True)
            self.status("请点击第 1 个控制点")
        elif mode == MODE_MARK:
            self.b_mark.setChecked(True)
        elif mode == MODE_ERASE:
            self.b_erase.setChecked(True)
        elif mode == MODE_PERMANENT:
            self.b_mark_permanent.setChecked(True)
            self.status(
                "永久墩点选：左键按 X 成对添加 ±{:.2f} 双排永久墩（自由坐标，"
                "不吸附格栅），右键删除整列；格栅已临时隐藏，完成后点「完成点选」"
                "恢复显示".format(abs(self.sp_y_amp.value())))
        self.b_finish_permanent.setEnabled(mode == MODE_PERMANENT)
        # 永久墩点选期间冻结（隐藏）格栅线与禁布阴影，避免干扰看图；
        # 栅格数据本身不变，退出标记模式后自动恢复显示。
        self._set_grid_visible(mode != MODE_PERMANENT)
        if mode == MODE_PERMANENT:
            # 点选永久墩不吸附格栅：收起方格高亮，改用自由坐标光标
            if self.hover_item is not None:
                self.hover_item.hide()
            self.view.setCursor(Qt.CrossCursor)
        else:
            if getattr(self, "permanent_cursor_item", None) is not None:
                self.permanent_cursor_item.hide()
            self.view.setCursor(Qt.ArrowCursor)
        step_by_mode = {
            MODE_SELECT: 1, MODE_CALIB: 2, MODE_MARK: 4,
            MODE_ERASE: 4, MODE_PERMANENT: 4,
        }
        if mode in step_by_mode:
            self._update_step_highlight(step_by_mode[mode])

    def _set_grid_visible(self, visible):
        """切换格栅线与禁布阴影的可见性（仅视觉冻结，不影响栅格数据）。"""
        for item in (self.grid_path_item, self.forbid_path_item):
            if item is None:
                continue
            try:
                item.setVisible(bool(visible))
            except RuntimeError:
                pass

    def status(self, message):
        self.lbl_info.setText(message)

    # ---------------- 布置方式（等间距 / 非等间距） ----------------
    def layout_mode(self):
        """当前本次流程采用的布置方式：``uniform`` / ``variable``。"""
        return getattr(self, "_layout_mode", "uniform")

    def _set_layout_mode(self, mode, reset_defaults=False):
        """切换当前流程的布置方式并同步状态提示与参数控件。"""
        mode = "variable" if mode == "variable" else "uniform"
        changed = mode != self.layout_mode()
        self._layout_mode = mode
        variable = mode == "variable"
        self._variable_param_group.setEnabled(variable)
        self.sp_spacing_tol.setEnabled(not variable)
        self.sp_spacing_tol.setToolTip(
            "非等间距模式下该值仅作状态栏提示，不参与结构池过滤与硬校验；"
            "硬约束由「最大/最小间距比上限」与「最大悬臂跨上限」接替"
            if variable else
            "临时墩间距差容许值：有永久墩时，全线相邻支承间距（临时墩与"
            "永久墩锚点）的极差上限，默认 2.0 m；「生成候选点位」、初始种群"
            "与自动优化共用此值筛选间距均匀的方案，无可行方案时自动放宽并提示")
        if variable:
            self.sp_similarity_gap.setToolTip(
                "非等间距模式布局综合差异阈值：段等分数差之和 + 间距比例 "
                "L1 距离；默认 0.2，越大越严格，0 表示关闭近似抑制")
        else:
            self.sp_similarity_gap.setToolTip(
                "等间距模式布局差异阈值：各段等分数差之和；默认 2.0，"
                "越大越严格，0 表示关闭近似抑制")
        if reset_defaults:
            # 确认切换模式时同步该模式的默认阈值（用户仍可手动修改）
            self.sp_similarity_gap.setValue(0.2 if variable else 2.0)
            self._refresh_variable_preset_selection()
        if changed:
            self._validation_population = []
            self._validation_solver = None
            self._validation_index = 0
            self._validation_config_key = None
        self._sync_layout_checks()
        self._update_layout_mode_text()

    def _match_variable_preset(self):
        """返回当前 5 个参数完全匹配的推荐组合下标，无匹配返回 0。"""
        boxes = getattr(self, "_variable_param_boxes", None)
        if not boxes:
            return 0
        for index, preset in enumerate(VARIABLE_LAYOUT_PRESETS):
            values = preset["values"]
            if not values:
                continue
            if all(abs(boxes[key].value() - float(values[key])) < 1e-6
                   for key in VARIABLE_PRESET_KEYS):
                return index
        return 0

    def _sync_variable_preset_hint(self, index=None):
        label = getattr(self, "lbl_variable_preset_hint", None)
        if label is None:
            return
        if index is None:
            index = self.cb_variable_preset.currentIndex()
        index = max(0, min(index, len(VARIABLE_LAYOUT_PRESETS) - 1))
        label.setText(VARIABLE_LAYOUT_PRESETS[index]["hint"])

    def _refresh_variable_preset_selection(self):
        """按当前参数值重新匹配推荐组合（程序化赋值后调用）。"""
        combo = getattr(self, "cb_variable_preset", None)
        if combo is None:
            return
        self._applying_variable_preset = True
        try:
            combo.setCurrentIndex(self._match_variable_preset())
        finally:
            self._applying_variable_preset = False
        self._sync_variable_preset_hint()

    def _apply_variable_preset(self, index):
        if index <= 0 or index >= len(VARIABLE_LAYOUT_PRESETS):
            return
        values = VARIABLE_LAYOUT_PRESETS[index]["values"]
        self._applying_variable_preset = True
        try:
            for key in VARIABLE_PRESET_KEYS:
                self._variable_param_boxes[key].setValue(float(values[key]))
        finally:
            self._applying_variable_preset = False

    def _on_variable_preset_changed(self, index):
        if self._applying_variable_preset:
            return
        if 0 < index < len(VARIABLE_LAYOUT_PRESETS):
            self._apply_variable_preset(index)
            self.status(
                "已应用非等间距推荐参数组合：{}".format(
                    VARIABLE_LAYOUT_PRESETS[index]["name"]))
        self._sync_variable_preset_hint(index)

    def _on_variable_param_edited(self, *_):
        if self._applying_variable_preset:
            return
        combo = getattr(self, "cb_variable_preset", None)
        if combo is None:
            return
        if combo.currentIndex() != 0:
            self._applying_variable_preset = True
            try:
                combo.setCurrentIndex(0)
            finally:
                self._applying_variable_preset = False
        self._sync_variable_preset_hint(0)

    def _update_layout_mode_text(self):
        """刷新左栏当前布置方式状态（等间距 / 非等间距及来源）。"""
        variable = self.layout_mode() == "variable"
        mode_text = "非等间距" if variable else "等间距"
        override = getattr(self, "_layout_override", None)
        if override in ("uniform", "variable"):
            source = "手动"
        elif (getattr(self, "_layout_decision_mode", None)
              in ("uniform", "variable")
              and self._layout_decision_mode == self.layout_mode()):
            source = "自动"
        elif (self._layout_mode == "uniform"
              and getattr(self, "_layout_decision_mode", None) is None
              and getattr(self, "_layout_decision_key", None) is None):
            self.lbl_layout_mode.setText("自动判断（默认等间距）")
            return
        else:
            source = "自动"
        self.lbl_layout_mode.setText("当前：{}（{}）".format(
            mode_text, source))

    def _sync_layout_checks(self):
        """让两个勾选框与当前实际布置方式保持一致（不触发切换逻辑）。"""
        uniform = self.layout_mode() == "uniform"
        for box, want in ((self.chk_layout_uniform, uniform),
                          (self.chk_layout_variable, not uniform)):
            if box.isChecked() == want:
                continue
            blocked = box.blockSignals(True)
            try:
                box.setChecked(want)
            finally:
                box.blockSignals(blocked)

    def _on_layout_mode_toggled(self, mode, checked):
        """勾选等间距/非等间距切换；取消勾选恢复自动判断（默认等间距）。"""
        if getattr(self, "_optimization_locked", False):
            self._sync_layout_checks()
            return
        if mode not in ("uniform", "variable"):
            return
        self._layout_decision_key = None
        self._layout_decision_mode = None
        if checked:
            self._layout_override = mode
            self._set_layout_mode(mode, reset_defaults=True)
            if mode == "variable":
                self.status(
                    "已手动切换为非等间距布置，后续初始种群校验与自动优化"
                    "按非等间距执行，可调整左侧非等间距参数")
            else:
                self.status(
                    "已手动切换为等间距布置，后续初始种群校验与自动优化"
                    "按等间距执行")
        else:
            self._layout_override = None
            was_variable = self.layout_mode() == "variable"
            self._set_layout_mode("uniform", reset_defaults=was_variable)
            self.status(
                "已恢复自动判断：下次校验或自动优化时按等间距重新评估方案数")

    def _ask_variable_layout(self, scheme_count):
        """等间距可行方案不足阈值时询问是否改用非等间距。"""
        text = (
            "当前等间距可行方案数约为 {} 种（少于 {} 种）。\n\n"
            "是否改用非等间距布置以扩大搜索空间？\n"
            "选择「是」后将弹出非等间距参数确认窗口；"
            "选择「否」则按等间距执行。".format(
                scheme_count, VARIABLE_LAYOUT_THRESHOLD))
        if self.grid is not None and not self.grid.permanent_piers:
            text += (
                "\n\n注意：当前工程尚未标定永久墩，非等间距将把整段可用 x "
                "区间作为单一锚点段处理（不产生永久墩分段结构）。")
        answer = QMessageBox.question(
            self, "方案数较少，是否采用非等间距布置？", text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
        return answer == QMessageBox.Yes

    def _prompt_variable_layout_params(self, scheme_count):
        """弹窗输入并确认非等间距参数；取消返回 None。"""
        dialog = QDialog(self)
        dialog.setWindowTitle("非等间距参数设置")
        dialog.setModal(True)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        info = QLabel(
            "当前等间距可行方案数约为 {} 种（少于 {} 种），"
            "已选择采用非等间距布置。请确认以下参数后继续：".format(
                scheme_count, VARIABLE_LAYOUT_THRESHOLD))
        info.setWordWrap(True)
        layout.addWidget(info)
        if self.grid is not None and not self.grid.permanent_piers:
            note = QLabel(
                "当前未标定永久墩：非等间距将把整段可用 x 区间作为"
                "单一锚点段处理。")
            note.setWordWrap(True)
            layout.addWidget(note)
        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.addWidget(QLabel("推荐参数组合"))
        preset_combo = QComboBox()
        for preset in VARIABLE_LAYOUT_PRESETS:
            preset_combo.addItem(preset["name"])
        preset_combo.setToolTip(
            "选择推荐组合会自动同步下方 5 个参数；手动调整任一参数后"
            "组合显示为“自定义”。推荐组合来自代理收敛与覆盖试算，"
            "实际工程仍应先校核最大跨度与间距比安全限值")
        preset_row.addWidget(preset_combo, 1)
        layout.addLayout(preset_row)
        preset_hint = QLabel()
        preset_hint.setObjectName("lbl_step_hint")
        preset_hint.setWordWrap(True)
        layout.addWidget(preset_hint)
        form = QFormLayout()
        form.setSpacing(8)
        layout.addLayout(form)

        def add_slider(title, value, lo, hi, decimals,
                       suffix="", tooltip=""):
            row, _slider, box = _make_slider_param_row(
                value, lo, hi, decimals, suffix=suffix, tooltip=tooltip)
            form.addRow(title, row)
            return box

        ratio_box = add_slider(
            "最大/最小间距比上限",
            self.sp_gap_ratio_max.value(), 1.5, 5.0, 1,
            tooltip="全线最大/最小相邻支承间距比上限（安全阀）；越小越接近等分")
        gap_box = add_slider(
            "最大悬臂跨上限",
            self.sp_max_gap.value(), 20.0, 120.0, 1, " m",
            tooltip="绝对最大悬臂跨硬上限，超过即判不可行")
        alpha_box = add_slider(
            "初始集中度 α",
            self.sp_dirichlet_alpha.value(), 1.0, 40.0, 1,
            tooltip="初始间距比例的 Dirichlet 集中度；越大越接近等分")
        sigma_box = add_slider(
            "间距变异幅度 σ",
            self.sp_skew_sigma.value(), 0.02, 0.5, 2,
            tooltip="间距变异幅度，随代数线性退火到 35%")
        # 进入非等间距时相似阈值已按模式重置为 0.2 默认值
        similarity_box = add_slider(
            "近似结构差异阈值",
            self.sp_similarity_gap.value(), 0.0, 10.0, 1,
            tooltip="非等间距模式布局综合差异阈值；默认 0.2，"
                    "越大越严格，0 表示关闭近似抑制")
        boxes = {
            "gap_ratio_max": ratio_box,
            "max_gap": gap_box,
            "dirichlet_alpha": alpha_box,
            "skew_sigma": sigma_box,
            "similarity_gap": similarity_box,
        }
        applying = [False]

        def apply_preset(index):
            preset = VARIABLE_LAYOUT_PRESETS[index]
            values = preset["values"]
            applying[0] = True
            try:
                if values:
                    for key in VARIABLE_PRESET_KEYS:
                        boxes[key].setValue(float(values[key]))
            finally:
                applying[0] = False
            preset_hint.setText(preset["hint"])

        def on_preset_changed(index):
            if applying[0]:
                return
            apply_preset(index)

        def on_param_edited(*_):
            if applying[0]:
                return
            if preset_combo.currentIndex() != 0:
                applying[0] = True
                try:
                    preset_combo.setCurrentIndex(0)
                finally:
                    applying[0] = False
            preset_hint.setText(VARIABLE_LAYOUT_PRESETS[0]["hint"])

        for box in boxes.values():
            box.valueChanged.connect(on_param_edited)
        preset_combo.currentIndexChanged.connect(on_preset_changed)
        matched = 0
        for index, preset in enumerate(VARIABLE_LAYOUT_PRESETS):
            values = preset["values"]
            if values and all(
                    abs(boxes[key].value() - float(values[key])) < 1e-6
                    for key in VARIABLE_PRESET_KEYS):
                matched = index
                break
        applying[0] = True
        try:
            preset_combo.setCurrentIndex(matched)
        finally:
            applying[0] = False
        preset_hint.setText(VARIABLE_LAYOUT_PRESETS[matched]["hint"])
        buttons = QDialogButtonBox(
            QDialogButtonBox.Ok | QDialogButtonBox.Cancel, parent=dialog)
        ok_button = buttons.button(QDialogButtonBox.Ok)
        if ok_button is not None:
            ok_button.setText("确认并继续")
        cancel_button = buttons.button(QDialogButtonBox.Cancel)
        if cancel_button is not None:
            cancel_button.setText("取消")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec_() != QDialog.Accepted:
            return None
        return {
            "gap_ratio_max": ratio_box.value(),
            "max_gap": gap_box.value(),
            "dirichlet_alpha": alpha_box.value(),
            "skew_sigma": sigma_box.value(),
            "similarity_gap": similarity_box.value(),
        }

    def _resolve_layout_mode_for_action(self):
        """按当前配置默认等间距评估方案数，必要时询问并确认非等间距。

        返回本次流程采用的 ``"uniform"`` / ``"variable"``；
        若用户取消或无法评估返回 None（调用方应终止本次动作）。
        用户手动切换过布置方式时直接沿用该选择；否则按配置缓存自动决策，
        避免校验与开始优化之间重复弹窗。
        """
        override = getattr(self, "_layout_override", None)
        if override in ("uniform", "variable"):
            if self.layout_mode() != override:
                self._set_layout_mode(override, reset_defaults=False)
            return override
        config_key = self._candidate_config_key()
        cached_mode = getattr(self, "_layout_decision_mode", None)
        if (config_key is not None
                and self._layout_decision_key == config_key
                and cached_mode in ("uniform", "variable")):
            self._set_layout_mode(cached_mode, reset_defaults=False)
            return cached_mode

        self._layout_decision_key = None
        self._layout_decision_mode = None
        was_variable = self.layout_mode() == "variable"
        self._set_layout_mode("uniform", reset_defaults=was_variable)
        probe_params = self._collect_ga_params()
        probe_params["layout_mode"] = "uniform"
        try:
            probe = GeneticSolver(
                self.grid, ga=probe_params,
                fitness_config=self._collect_fitness_config())
        except ValueError as error:
            QMessageBox.warning(self, "无法评估方案数", str(error))
            return None
        if not probe.permanent_piers_valid:
            QMessageBox.warning(
                self, "永久墩位置不合法",
                "存在不合法的永久墩，整批不可行，无法评估方案数：\n"
                + "\n".join(probe.permanent_violations))
            return None
        scheme_count = int(getattr(probe, "structure_count", 0) or 0)
        if scheme_count >= VARIABLE_LAYOUT_THRESHOLD:
            self._layout_decision_key = config_key
            self._layout_decision_mode = "uniform"
            self._update_layout_mode_text()
            return "uniform"
        if not self._ask_variable_layout(scheme_count):
            self._layout_decision_key = config_key
            self._layout_decision_mode = "uniform"
            self._update_layout_mode_text()
            self.status(
                "当前等间距可行方案约 {} 种，已选择按等间距执行".format(
                    scheme_count))
            return "uniform"
        self._set_layout_mode("variable", reset_defaults=True)
        values = self._prompt_variable_layout_params(scheme_count)
        if values is None:
            self._set_layout_mode("uniform", reset_defaults=True)
            self.status("已取消非等间距参数确认，未执行本次操作")
            return None
        self.sp_gap_ratio_max.setValue(values["gap_ratio_max"])
        self.sp_max_gap.setValue(values["max_gap"])
        self.sp_dirichlet_alpha.setValue(values["dirichlet_alpha"])
        self.sp_skew_sigma.setValue(values["skew_sigma"])
        self.sp_similarity_gap.setValue(values["similarity_gap"])
        self._refresh_variable_preset_selection()
        self._layout_decision_key = config_key
        self._layout_decision_mode = "variable"
        self._update_layout_mode_text()
        return "variable"

    def set_optimization_locked(self, locked):
        """自动优化运行中/暂停时锁定布置方式与约束参数；停止后解锁可切换。"""
        self._optimization_locked = bool(locked)
        variable = self.layout_mode() == "variable"
        for widget in (self.sp_nmin, self.sp_nmax, self.sp_spacing_tol,
                       self.sp_gap_ratio_max, self.sp_max_gap,
                       self.sp_dirichlet_alpha, self.sp_skew_sigma,
                       self.sp_similarity_gap):
            widget.setEnabled(not locked)
        if not locked:
            self.sp_spacing_tol.setEnabled(not variable)
        self._variable_param_group.setEnabled(not locked and variable)
        self.chk_layout_uniform.setEnabled(not locked)
        self.chk_layout_variable.setEnabled(not locked)
        if locked:
            tip = "自动优化运行中或暂停时锁定布置方式，停止自动优化后可切换"
        else:
            tip = (
                "勾选表示当前布置方式；点击另一项切换，取消勾选恢复自动判断"
                "（默认等间距）。等间距可行方案少于 {} 种时会提示是否改用"
                "非等间距".format(VARIABLE_LAYOUT_THRESHOLD))
            self._sync_layout_checks()
        self.chk_layout_uniform.setToolTip(tip)
        self.chk_layout_variable.setToolTip(tip)

    def _confirm_relaxation(self, title, warnings):
        """可行池自动降级时显式弹窗确认，用户选「否」返回 False。

        自动优化模式下不再只写状态栏静默放宽；测试环境对 QMessageBox 的
        空返回值按「确认」处理，显式选择 No 才取消。
        """
        if not warnings:
            return True
        detail = (
            "本次可行布墩池触发了约束自动放宽：\n\n• " +
            "\n• ".join(warnings) +
            "\n\n该结果可能出现区段无临时墩或支承间距极差超限，"
            "建议先检查禁布区域、研究区域与两点标定。\n是否仍按放宽结果继续？"
        )
        reply = QMessageBox.warning(
            self, title, detail, QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No)
        return reply != QMessageBox.No

    # ---------------- 框选区域显示 ----------------
    def _show_region(self):
        """把已提交区域画成常驻绿框；已提交数据仍只保存在 region_img。"""
        if self.region_item is None:
            return
        if self.region_img is None:
            self.region_item.hide()
            return
        self.region_item.setRect(self.region_img)
        self.region_item.show()

    def _hide_region_item(self):
        if self.region_item is not None:
            self.region_item.hide()

    # ---------------- 图纸 ----------------
    def load_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择施工图纸",
            "",
            "图片 (*.png *.jpg *.jpeg *.bmp *.tif *.tiff)",
        )
        if not path:
            return

        pixmap = QPixmap(path)
        if pixmap.isNull():
            QMessageBox.warning(self, "错误", "图片加载失败")
            return

        self.image_path = path
        self.scene.clear()
        self.pixmap_item = QGraphicsPixmapItem(pixmap)
        self.scene.addItem(self.pixmap_item)
        self.scene.setSceneRect(QRectF(pixmap.rect()))

        self.rect_item = QGraphicsRectItem()
        self.rect_item.setPen(QPen(QColor(0, 120, 215), 2, Qt.DashLine))
        self.rect_item.setZValue(20)
        self.rect_item.hide()
        self.scene.addItem(self.rect_item)

        self.region_item = QGraphicsRectItem()
        self.region_item.setPen(QPen(QColor(0, 160, 90), 2, Qt.SolidLine))
        self.region_item.setBrush(QBrush(QColor(0, 160, 90, 30)))
        self.region_item.setZValue(19)
        self.region_item.hide()
        self.scene.addItem(self.region_item)

        self.hover_item = QGraphicsRectItem()
        self.hover_item.setPen(QPen(QColor(255, 140, 0), 1.5))
        self.hover_item.setBrush(QBrush(QColor(255, 140, 0, 60)))
        self.hover_item.hide()
        self.scene.addItem(self.hover_item)

        self.permanent_cursor_item = QGraphicsPathItem()
        self.permanent_cursor_item.setPen(
            QPen(QColor(138, 43, 226), 1.5, Qt.DashLine))
        self.permanent_cursor_item.setZValue(25)
        self.permanent_cursor_item.hide()
        self.scene.addItem(self.permanent_cursor_item)

        self.grid = None
        self.affine = None
        self.region_img = None
        self._rubber_origin = None
        self.candidate_points = []
        self.candidate_items = []
        self.permanent_items = []
        self.grid_path_item = None
        self.forbid_path_item = None
        self.view.fit_image()

        self.status(
            "已加载：{}（{}×{} px）。滚轮缩放、中键拖动平移，请框选研究区域".format(
                os.path.basename(path), pixmap.width(), pixmap.height()
            )
        )
        self._update_step_highlight(1)

    # ---------------- 鼠标交互 ----------------
    def _scene_pos(self, event):
        return self.view.mapToScene(event.pos())

    def on_view_press(self, event):
        if not self.pixmap_item:
            return
        pos = self._scene_pos(event)

        if self.mode == MODE_SELECT and event.button() == Qt.LeftButton:
            self._rubber_origin = pos
            self.rect_item.setRect(QRectF(pos, pos))
            self.rect_item.show()
            self.status("按住左键拖拽矩形区域，松开完成框选")
            return

        if self.mode == MODE_CALIB and event.button() == Qt.LeftButton:
            self._pick_control_point(pos)
            return

        if self.mode in (MODE_MARK, MODE_ERASE):
            forbidden = (
                (self.mode == MODE_MARK)
                if event.button() == Qt.LeftButton
                else (self.mode == MODE_ERASE)
            )
            self.press_cell = self._mark_at(pos, forbidden)
            return

        if self.mode == MODE_PERMANENT and self.affine:
            world = self.affine.to_world(pos.x(), pos.y())
            if event.button() == Qt.LeftButton:
                # 与格栅解绑：直接采用仿射变换得到的连续 X（mm 精度取整），
                # 不吸附格栅节点，避免栅格步长放大坐标偏差；Y 由系统按 ±Y 幅值成对生成。
                self._add_permanent_pair_at(world[0])
            elif event.button() == Qt.RightButton:
                self._remove_permanent_pair_near(pos)

    def on_view_move(self, event):
        if not self.pixmap_item:
            return
        pos = self._scene_pos(event)

        if (self.mode == MODE_SELECT and event.buttons() & Qt.LeftButton
                and self._rubber_origin is not None):
            self.rect_item.setRect(QRectF(self._rubber_origin, pos))
            return

        if not self.grid or not self.affine:
            return

        # 永久墩点选：直接捕捉鼠标自由坐标（不吸附格栅方格），
        # 用竖向虚线与 ±Y 预瞄圆点提示即将成对添加的位置。
        if self.mode == MODE_PERMANENT:
            if self.hover_item is not None:
                self.hover_item.hide()
            world_x, _ = self.affine.to_world(pos.x(), pos.y())
            self._update_permanent_cursor(pos.x(), world_x)
            self.status(
                "永久墩点选：鼠标 X = {:.3f} m（自由坐标，不吸附格栅；"
                "左键成对添加 ±{:.2f}）".format(
                    world_x, abs(float(self.sp_y_amp.value()))))
            return

        cell = self._cell_from_image(pos)
        if cell:
            _, _, rect = cell
            self.hover_item.setRect(rect)
            self.hover_item.show()
        else:
            self.hover_item.hide()

        if (self.mode in (MODE_MARK, MODE_ERASE)
                and event.buttons() & Qt.LeftButton
                and self.press_cell is not None):
            self._mark_at(pos, self.mode == MODE_MARK)

    def _update_permanent_cursor(self, scene_x, world_x):
        """绘制永久墩自由光标：鼠标 X 处竖线 + (X, ±Y) 两个预瞄点。"""
        item = getattr(self, "permanent_cursor_item", None)
        if item is None or not self.affine:
            return
        if self.scene.sceneRect().height() > 0:
            scene_h = self.scene.sceneRect().height()
        elif self.pixmap_item is not None:
            scene_h = self.pixmap_item.boundingRect().height()
        else:
            scene_h = 0.0
        y_amp = abs(float(self.sp_y_amp.value()))
        path = QPainterPath()
        path.moveTo(scene_x, 0.0)
        path.lineTo(scene_x, scene_h)
        for sign in (1.0, -1.0):
            img = self.affine.to_image(world_x, sign * y_amp)
            path.addEllipse(QPointF(img[0], img[1]), 6.0, 6.0)
        item.setPath(path)
        item.show()

    def on_view_release(self, event):
        # 无论是否提交成功，本次拖拽的原点都要清掉；
        # 否则后续任意一次左键按下都会重置橡皮筋，把已框选的框抹掉。
        origin = self._rubber_origin
        self._rubber_origin = None
        if (self.mode == MODE_SELECT and event.button() == Qt.LeftButton
                and origin is not None):
            rect = self.rect_item.rect().normalized()
            self.rect_item.hide()
            if rect.width() > 10 and rect.height() > 10:
                self.region_img = rect
                self._show_region()
                # 框选是一次性动作：完成后退出 SELECT，避免下一次点击重新框选
                self.set_mode(MODE_NONE)
                self.status("已框选区域（绿色边框），请进行控制点标定或直接生成栅格")
                self._update_step_highlight(2)
            elif self.region_img is not None:
                self._show_region()
                self.status("框选区域过小，已保留上一次的框选区域")
            else:
                self.status("框选区域过小，请按住左键拖拽出足够大的矩形")
        self.press_cell = None

    # ---------------- 两控制点仿射标定 ----------------
    def _pick_control_point(self, pos):
        number = len(self.img_pts) + 1
        dialog = QInputDialog(self)
        dialog.setWindowTitle("控制点大地坐标")
        dialog.setLabelText(
            "控制点 {} 图像坐标 ({:.1f}, {:.1f})，请输入工程坐标 X,Y (m)：".format(
                number, pos.x(), pos.y()
            )
        )
        if not dialog.exec_():
            return

        text = dialog.textValue().replace("，", ",")
        try:
            x, y = [float(value) for value in text.split(",")]
        except ValueError:
            QMessageBox.warning(self, "格式错误", "请输入 X,Y 两个数值，用英文逗号分隔")
            return

        self.img_pts.append((pos.x(), pos.y()))
        self.world_pts.append((x, y))

        if len(self.img_pts) < 2:
            self.status("控制点 1 已记录，请点击第 2 个控制点")
            return

        try:
            self.affine = AffineTransformer.from_control_points(
                self.img_pts, self.world_pts)
        except ValueError as error:
            QMessageBox.warning(self, "标定失败", str(error))
            self.img_pts, self.world_pts = [], []
            return

        sx, sy = self.affine.scale()
        self.set_mode(MODE_NONE)
        self.status(
            "标定完成：比例尺 X={:.2f} cm/px，Y={:.2f} cm/px，可生成栅格".format(
                sx * 100, sy * 100
            )
        )
        self._update_step_highlight(3)

    # ---------------- 栅格生成与绘制 ----------------
    def build_grid(self):
        if not self.pixmap_item:
            QMessageBox.warning(self, "提示", "请先加载施工图纸")
            return
        if not self.affine:
            QMessageBox.warning(self, "提示", "请先完成 2 个控制点的仿射标定")
            return
        if not self.affine.is_valid():
            QMessageBox.warning(
                self, "标定无效",
                "仿射参数无效（比例尺为 0），无法反算图像坐标，请重新完成 2 个控制点标定")
            return
        if self.region_img is None:
            QMessageBox.warning(self, "提示", "请先框选研究区域")
            return

        top_left = self.affine.to_world(
            self.region_img.left(), self.region_img.top())
        bottom_right = self.affine.to_world(
            self.region_img.right(), self.region_img.bottom())
        x0, x1 = sorted((top_left[0], bottom_right[0]))
        y0, y1 = sorted((top_left[1], bottom_right[1]))
        if x1 - x0 <= 1e-9 or y1 - y0 <= 1e-9:
            QMessageBox.warning(
                self, "区域无效",
                "框选区域换算后的工程尺寸为 0，请重新框选或检查标定输入")
            return

        self.grid = GridModel(x0, y0, x1 - x0, y1 - y0, self.sp_grid.value())
        self.grid.affine = self.affine
        self.grid.push_direction_deg = self.sp_dir.value()
        self.candidate_points = []
        self._clear_candidate_items()
        self._clear_permanent_items()
        self._draw_grid()
        self.set_mode(MODE_MARK)

        stats = self.grid.stats()
        self.status(
            "栅格生成完成：{} 个（{} 列 × {} 行）。左键标记禁布，右键恢复可行".format(
                stats["total"], self.grid.ncols, self.grid.nrows
            )
        )

    def _cell_from_image(self, pos):
        if not self.grid or not self.affine:
            return None
        world = self.affine.to_world(pos.x(), pos.y())
        i, j = self.grid.world_to_cell(world[0], world[1])
        if not self.grid.in_bounds(i, j):
            return None

        cell_size = self.grid.grid_size
        x0, y0 = self.grid.x0 + i * cell_size, self.grid.y0 + j * cell_size
        p1 = self.affine.to_image(x0, y0)
        p2 = self.affine.to_image(x0 + cell_size, y0 + cell_size)
        rect = QRectF(
            QPointF(min(p1[0], p2[0]), min(p1[1], p2[1])),
            QPointF(max(p1[0], p2[0]), max(p1[1], p2[1])),
        )
        return i, j, rect

    def _mark_at(self, pos, forbidden):
        cell = self._cell_from_image(pos)
        if not cell:
            return None
        i, j, _ = cell
        self.grid.set_cell(i, j, forbidden)
        # 禁区发生变化后，已生成候选点位可能失效，强制重新生成。
        if self.candidate_points:
            self.candidate_points = []
            self._clear_candidate_items()
        self._redraw_forbidden()
        return i, j

    def _draw_grid(self):
        self._remove_item(self.grid_path_item)
        self._remove_item(self.forbid_path_item)

        path = QPainterPath()
        grid = self.grid
        cell_size = grid.grid_size

        for i in range(grid.ncols + 1):
            a1 = self.affine.to_image(grid.x0 + i * cell_size, grid.y0)
            a2 = self.affine.to_image(
                grid.x0 + i * cell_size, grid.y0 + grid.nrows * cell_size)
            path.moveTo(a1[0], a1[1])
            path.lineTo(a2[0], a2[1])

        for j in range(grid.nrows + 1):
            a1 = self.affine.to_image(grid.x0, grid.y0 + j * cell_size)
            a2 = self.affine.to_image(
                grid.x0 + grid.ncols * cell_size, grid.y0 + j * cell_size)
            path.moveTo(a1[0], a1[1])
            path.lineTo(a2[0], a2[1])

        self.grid_path_item = QGraphicsPathItem(path)
        self.grid_path_item.setPen(QPen(QColor(120, 120, 120, 120), 0.5))
        self.scene.addItem(self.grid_path_item)

        self.forbid_path_item = QGraphicsPathItem()
        self.forbid_path_item.setPen(QPen(Qt.NoPen))
        self.forbid_path_item.setBrush(QBrush(QColor(0, 0, 0, 140)))
        self.scene.addItem(self.forbid_path_item)
        self._redraw_forbidden()
        # 若当前处于永久墩点选模式，重绘后的格栅仍保持隐藏
        self._set_grid_visible(self.mode != MODE_PERMANENT)

    def _redraw_forbidden(self):
        if not self.forbid_path_item or not self.grid or not self.affine:
            return

        path = QPainterPath()
        cell_size = self.grid.grid_size
        for i, j in self.grid.forbidden_cells():
            a1 = self.affine.to_image(
                self.grid.x0 + i * cell_size, self.grid.y0 + j * cell_size)
            a2 = self.affine.to_image(
                self.grid.x0 + (i + 1) * cell_size,
                self.grid.y0 + (j + 1) * cell_size,
            )
            path.addRect(QRectF(
                QPointF(min(a1[0], a2[0]), min(a1[1], a2[1])),
                QPointF(max(a1[0], a2[0]), max(a1[1], a2[1])),
            ))
        self.forbid_path_item.setPath(path)

        stats = self.grid.stats()
        self.status(
            "总栅格 {} | 禁布 {} | 占比 {:.1f}%".format(
                stats["total"], stats["forbidden"], stats["ratio"] * 100
            )
        )

    def _remove_item(self, item):
        if item is None:
            return
        try:
            self.scene.removeItem(item)
        except RuntimeError:
            pass

    def _clear_candidate_items(self):
        for item in self.candidate_items:
            self._remove_item(item)
        self.candidate_items = []

    def _on_min_spacing_changed(self, _=None):
        """最小间距改变后，旧候选点位可能不再满足约束，强制重新生成。"""
        if self.candidate_points:
            self.candidate_points = []
            self._clear_candidate_items()
            self.status("最小墩间距已修改，请重新生成候选点位")

    def clear_marks(self):
        if not self.grid:
            return
        self.grid.clear_marks()
        if self.candidate_points:
            self.candidate_points = []
            self._clear_candidate_items()
        self._redraw_forbidden()

    # ---------------- 永久墩标记 ----------------
    def _require_grid(self):
        if not self.grid:
            QMessageBox.warning(self, "提示", "请先生成栅格")
            return False
        return True

    def _add_permanent_at(self, x, y):
        """按工程坐标新增永久墩并刷新差异化显示（录入前校验越界/禁区）。"""
        if not self._require_grid():
            return
        violations = permanent_pier_violations(self.grid, [(x, y)])
        if violations:
            self.status("永久墩位置不合法：{}".format(violations[0]))
            QMessageBox.warning(
                self, "永久墩位置不合法",
                violations[0] + "\n永久墩不得越出场地或落在禁布栅格，请重新标记。")
            return
        added = self.grid.add_permanent_pier(x, y)
        if added:
            self._redraw_permanent()
            self.status("已添加永久墩：X={:.2f}, Y={:.2f}（共 {} 个）".format(
                x, y, len(self.grid.permanent_piers)))
        else:
            self.status("该位置已有永久墩（mm 精度去重），未重复添加")

    def _add_permanent_pair_at(self, x):
        """按 X 成对添加双排永久墩 (x, +Y)、(x, -Y)。

        坐标与格栅解绑：X 取仿射变换的连续坐标（mm 精度），不吸附栅格节点；
        Y 强制取界面「支墩 Y 幅值 (±)」，不受鼠标纵坐标影响。
        """
        if not self._require_grid():
            return
        x = round(float(x), 3)
        y_amp = abs(float(self.sp_y_amp.value()))
        points = [(x, y_amp), (x, -y_amp)]
        violations = permanent_pier_violations(self.grid, points)
        if violations:
            self.status("永久墩位置不合法：{}".format(violations[0]))
            QMessageBox.warning(
                self, "永久墩位置不合法",
                violations[0] + "\n永久墩按双排 ±{:.2f} 成对录入，任一点越界或落在"
                "禁布栅格即整体拒绝，请重新点选。".format(y_amp))
            return
        added = self.grid.add_permanent_pier_pair(x, y_amp)
        if added:
            self._redraw_permanent()
            columns = len({round(px, 3) for px, _ in self.grid.permanent_piers})
            self.status(
                "已添加双排永久墩：X={:.3f}（Y=±{:.2f}），共 {} 列 / {} 个"
                "（自由坐标，不吸附格栅）".format(
                    x, y_amp, columns, len(self.grid.permanent_piers)))
        else:
            self.status("该 X 列已有永久墩（mm 精度去重），未重复添加")

    def _remove_permanent_pair_near(self, scene_pos):
        """按图面像素距离命中最近永久墩，成对删除其所在 X 列。"""
        if not self._require_grid() or not self.affine:
            return
        best_x = None
        best_dist = PERMANENT_PICK_PX
        for px, py in self.grid.permanent_piers:
            img = self.affine.to_image(px, py)
            dist = math.hypot(
                float(scene_pos.x()) - img[0], float(scene_pos.y()) - img[1])
            if dist <= best_dist:
                best_dist = dist
                best_x = px
        if best_x is None:
            self.status("该位置附近没有永久墩")
            return
        removed = self.grid.remove_permanent_pier_column(best_x, tol=1e-3)
        if removed:
            self._redraw_permanent()
            self.status(
                "已删除 X={:.3f} 整列永久墩（{} 个，剩余 {} 个）".format(
                    float(best_x), removed, len(self.grid.permanent_piers)))

    def finish_permanent_picking(self):
        """「完成点选」按钮：退出永久墩标记模式并汇总已录入结果。"""
        if self.mode != MODE_PERMANENT:
            return
        pairs = (self.grid.permanent_piers if self.grid else [])
        columns = len({round(px, 3) for px, _ in pairs})
        self.set_mode(MODE_NONE)
        self.status(
            "已完成永久墩点选：{} 列 / {} 个（Y=±{:.2f}，自由坐标）".format(
                columns, len(pairs), abs(float(self.sp_y_amp.value()))))

    def _remove_permanent_at(self, x, y):
        """删除最近的永久墩（mm 精度命中）。"""
        if not self._require_grid():
            return
        if self.grid.remove_permanent_pier(x, y):
            self._redraw_permanent()
            self.status("已删除附近永久墩（剩余 {} 个）".format(
                len(self.grid.permanent_piers)))
        else:
            self.status("该位置附近没有永久墩")

    def input_permanent_pier(self):
        """手动输入工程坐标 X，成对添加 ±Y 双排永久墩。"""
        if not self._require_grid():
            return
        x, ok_x = QInputDialog.getDouble(
            self, "按 X 录入永久墩", "工程坐标 X (m)：", 0.0, -1e6, 1e6, 3)
        if not ok_x:
            return
        self._add_permanent_pair_at(x)

    def clear_permanent_piers(self):
        if not self._require_grid():
            return
        self.grid.clear_permanent_piers()
        self._redraw_permanent()
        self.status("已清除全部永久墩")

    def _clear_permanent_items(self):
        for item in self.permanent_items:
            self._remove_item(item)
        self.permanent_items = []

    def _redraw_permanent(self):
        """以紫方块绘制永久墩，与红色圆候选点差异化显示。"""
        self._clear_permanent_items()
        if not self.grid or not self.affine:
            return
        for index, (x, y) in enumerate(self.grid.permanent_piers, start=1):
            image_point = self.affine.to_image(x, y)
            # 方块 + 紫色，与红色圆候选点在颜色与形状上均可区分
            item = QGraphicsRectItem(
                image_point[0] - 7, image_point[1] - 7, 14, 14)
            item.setPen(QPen(PERMANENT_COLOR, 2))
            item.setBrush(QBrush(PERMANENT_FILL))
            item.setZValue(30)
            item.setToolTip("永久墩 P{}: X={:.3f}, Y={:.2f}".format(index, x, y))
            self.scene.addItem(item)
            self.permanent_items.append(item)

    # ---------------- 候选点位 ----------------
    def _candidate_config_key(self):
        """候选点位的配置指纹：任一影响布点的输入变化后，方案轮换应从最优解重新开始。

        禁布栅格只计入 ±y_amp 两排所在行：其他 y 位置的禁区不参与临时墩
        点位校验，也不应重置方案轮换游标。
        """
        if not self.grid:
            return None
        y_amp = abs(self.sp_y_amp.value())
        forbidden_rows = []
        for y in (-y_amp, y_amp):
            _, j = self.grid.world_to_cell(self.grid.x0, y)
            forbidden_rows.append(
                tuple(i for i in range(self.grid.ncols)
                      if self.grid.is_forbidden(i, j)))
        return (
            self.grid.x0, self.grid.y0, self.grid.width, self.grid.height,
            self.grid.grid_size,
            self.sp_y_amp.value(), self.sp_min_spacing.value(),
            self.sp_nmin.value(), self.sp_nmax.value(),
            self.sp_spacing_tol.value(),
            tuple(self.grid.permanent_piers),
            tuple(forbidden_rows),
        )

    def _generate_combination_points(self, out=None, variant_index=0):
        """按“分段等距 × Y 两排固定对称值”规则生成候选点位（避让永久墩）。"""
        points = self.grid.combination_candidate_points(
            y_amp=self.sp_y_amp.value(),
            min_spacing=self.sp_min_spacing.value(),
            min_x_count=self.sp_nmin.value(),
            max_x_count=self.sp_nmax.value(),
            spacing_tol=self.sp_spacing_tol.value(),
            permanent_piers=self.grid.permanent_piers,
            out=out,
            variant_index=variant_index,
        )
        return points or None

    @staticmethod
    def _combination_summary(points):
        """返回 (X 取值列表, Y 取值列表)。"""
        xs = sorted({round(float(x), 6) for x, _ in points})
        ys = sorted({round(float(y), 6) for _, y in points})
        return xs, ys

    def random_points(self):
        """生成候选点位：X 方向分段等距 × Y 两排，重复点击轮换其他可行方案。"""
        if not self.grid:
            QMessageBox.warning(self, "提示", "请先生成栅格")
            return

        config_key = self._candidate_config_key()
        if config_key != self._candidate_config_key_cache:
            self._candidate_variant_index = 0
            self._candidate_config_key_cache = config_key

        info = {}
        points = self._generate_combination_points(
            out=info, variant_index=self._candidate_variant_index)
        if points is None:
            QMessageBox.warning(
                self,
                "无法生成候选点位",
                "当前最小间距 {:.2f} m 与禁区、永久墩避让条件下，无法生成组合点位。\n"
                "{}请减小最小墩间距，或调整禁区 / 永久墩位置。".format(
                    self.sp_min_spacing.value(),
                    (info.get("reason", "") + "\n") if info.get("reason") else ""),
            )
            return
        warnings = list(info.get("pool_warnings") or [])
        if info.get("column_adjusted"):
            detail = (
                "因永久墩避让与最小间距限制，候选点位列数已由至少 {} 列"
                "自动降为 {} 列".format(
                    info.get("requested_min_count", self.sp_nmin.value()),
                    info.get("actual_min_count", 0)))
            if warnings and warnings[0].startswith("有效区域不足"):
                warnings[0] = detail
            else:
                warnings.insert(0, detail)
        if not self._confirm_relaxation("可行布墩约束已自动放宽", warnings):
            self.status("已取消生成候选点位：请调整禁布区域、最小间距或间距容差")
            return

        self._clear_candidate_items()
        self.candidate_points = points

        xs, ys = self._combination_summary(points)
        x_index = {value: index + 1 for index, value in enumerate(xs)}
        for index, (x, y) in enumerate(points, start=1):
            self._add_temporary_point_item(
                x, y,
                "P{}: X={:.2f}(第{}列), Y={:.2f}".format(
                    index, x, x_index[round(float(x), 6)], y))

        variant_count = info.get("variant_count", 0)
        if variant_count > 1:
            variant_hint = "；可行方案 {}/{}，重复点击可轮换".format(
                info.get("variant_index", 0) + 1, variant_count)
        else:
            variant_hint = ""
        self._candidate_variant_index = (
            (info.get("variant_index", 0) + 1) % variant_count
            if variant_count > 1 else 0)

        if info.get("anchor_xs"):
            pool_hint = (
                "；" + info["pool_hint"] if info.get("pool_hint") else "")
            source = "分段等距主选" if info.get("scan") else "全枚举补充"
            self.status(
                "已生成 {} 个候选点位 = {} 个 X × {} 个 Y（以 {} 个永久墩列为锚点"
                "向两侧等分延拓{}；当前为{}，各段间距 {:.2f}~{:.2f} m，"
                "全线相邻支承间距极差 {:.2f} m（容许 {:.2f} m）{}）；"
                "X 列：{}".format(
                    len(points), len(xs), len(ys),
                    max(0, len(info["anchor_xs"]) - 2),
                    pool_hint, source,
                    info.get("spacing_min", 0.0), info.get("spacing_max", 0.0),
                    info.get("support_spread", info.get("spacing_spread", 0.0)),
                    self.sp_spacing_tol.value(), variant_hint,
                    [round(x, 2) for x in xs]))
        else:
            self.status(
                "已生成 {} 个候选点位 = {} 个 X × {} 个 Y；X 间距 {:.2f} m".format(
                    len(points), len(xs), len(ys),
                    xs[1] - xs[0] if len(xs) > 1 else 0.0)
            )

    # ---------------- 初始种群校验（⑥） ----------------
    def _validation_key(self, ga_params):
        """校验种群的配置指纹：任一影响编码的参数变化后重新生成种群。"""
        return (self._candidate_config_key(),
                tuple(sorted((k, str(v)) for k, v in ga_params.items())))

    def _draw_validation_individual(self, ind):
        """把种群中的一个个体画到图纸上（红色圆点，与临时候选点一致）。"""
        self._clear_candidate_items()
        self.candidate_points = list(ind.genes)
        xs = sorted({round(x, 6) for x, _ in self.candidate_points})
        x_index = {value: index + 1 for index, value in enumerate(xs)}
        for x, y in self.candidate_points:
            self._add_temporary_point_item(
                x, y, "X={:.2f}(第{}列), Y={:.2f}".format(
                    x, x_index[round(float(x), 6)], y))

    def _add_temporary_point_item(self, x, y, tooltip=""):
        """在图纸上添加一个临时候选墩圆点（全流程统一使用红色）。"""
        if self.affine is None:
            return None
        image_point = self.affine.to_image(x, y)
        item = QGraphicsEllipseItem(
            image_point[0] - 6, image_point[1] - 6, 12, 12)
        item.setPen(QPen(CANDIDATE_COLOR, 2))
        item.setBrush(QBrush(CANDIDATE_FILL))
        if tooltip:
            item.setToolTip(tooltip)
        self.scene.addItem(item)
        self.candidate_items.append(item)
        return item

    def validate_initial_population(self):
        """按当前布置方式生成初始种群，并在图纸上逐个校验显示。

        等间距模式得到分段等分种群，非等间距模式得到按 Dirichlet 间距比例
        采样的种群；两种模式共用同一个遗传算法求解器的初始化与修复链路，
        只是不导出任何文件、不启动自动优化。重复点击轮换查看不同个体。
        """
        if not self.grid:
            QMessageBox.warning(self, "提示", "请先生成栅格（含 2 点标定与禁区标记）")
            return
        ga_params = self._collect_ga_params()
        if ga_params["n_min"] > ga_params["n_max"]:
            QMessageBox.warning(self, "参数错误", "最少临时墩列数不能大于最多临时墩列数")
            return
        key = self._validation_key(ga_params)
        if key != self._validation_config_key:
            self._validation_config_key = key
            self._validation_population = []
            self._validation_solver = None
            self._validation_index = 0
        if not self._validation_population:
            # 默认等间距评估方案数；不足阈值时询问是否改用非等间距
            if self._resolve_layout_mode_for_action() is None:
                return
            ga_params = self._collect_ga_params()
            key = self._validation_key(ga_params)
            if key != self._validation_config_key:
                self._validation_config_key = key
                self._validation_population = []
                self._validation_solver = None
                self._validation_index = 0
            try:
                solver = GeneticSolver(
                    self.grid, ga=ga_params,
                    fitness_config=self._collect_fitness_config())
            except ValueError as error:
                QMessageBox.warning(self, "无法生成初始种群", str(error))
                return
            if not solver.permanent_piers_valid:
                QMessageBox.warning(
                    self, "永久墩位置不合法",
                    "存在不合法的永久墩，整批不可行，无法生成初始种群：\n"
                    + "\n".join(solver.permanent_violations))
                return
            warnings = list(getattr(solver, "pool_warnings", []))
            if warnings and not self._confirm_relaxation(
                    "可行布墩约束已自动放宽", warnings):
                self.status("已取消初始种群校验：请调整禁布区域、最小间距或间距容差")
                return
            self._validation_solver = solver
            self._validation_population = list(solver.pop)
        total = len(self._validation_population)
        ind = self._validation_population[self._validation_index % total]
        self._draw_validation_individual(ind)
        self._validation_index = (self._validation_index + 1) % total
        solver = self._validation_solver
        if solver.anchor_xs:
            stat = gap_stats(ind.xs, solver.anchor_xs)
        else:
            gaps = [b - a for a, b in zip(ind.xs, ind.xs[1:])]
            stat = {"min": min(gaps) if gaps else 0.0,
                    "max": max(gaps) if gaps else 0.0,
                    "ratio": (max(gaps) / min(gaps)
                              if gaps and min(gaps) > 0 else 1.0)}
        variable = solver.variable_spacing
        self.status(
            "{}{}校验：第 {}/{} 个初始种群个体（{} 个临时墩，{} 列 × 2 排，"
            "Y 固定 ±{:.2f}；支承间距 {:.2f}~{:.2f} m，间距比 {:.2f}{}，"
            "可行结构 {} 种）；重复点击可轮换查看不同个体".format(
                "初始种群", "非等间距" if variable else "等间距",
                (self._validation_index - 1) % total + 1, total,
                ind.pier_count, ind.n_x, ind.a,
                stat["min"], stat["max"], stat["ratio"],
                "（上限 {:.2f}）".format(solver.gap_ratio_max)
                if variable else "（容许极差 {:.2f} m）".format(
                    getattr(solver, "spacing_tol", 0.0)),
                getattr(solver, "structure_count", 0)))

    # ---------------- 适应度参数 ----------------
    def _on_weight_changed(self, *_args):
        """任一权重变化时刷新合计提示。"""
        self._update_weight_sum()

    def _update_weight_sum(self):
        total = sum(self._fitness_weight_boxes[k].value()
                    for k in self._fitness_metric_keys)
        if abs(total - 1.0) < 1e-3:
            self.lbl_weight_sum.setText("权重合计：{:.4f}".format(total))
            self.lbl_weight_sum.setStyleSheet("")
        else:
            self.lbl_weight_sum.setText(
                "权重合计：{:.4f}（不等于 1，建议调整）".format(total))
            self.lbl_weight_sum.setStyleSheet("color: #C62828;")

    def _collect_fitness_config(self):
        """从界面读取适应度参数，覆盖默认 config 后返回。"""
        cfg = default_fitness_config()
        cfg["penalty_big"] = float(self.sp_penalty_big.value())
        by_key = {m["key"]: m for m in cfg["metrics"]}
        for key in self._fitness_metric_keys:
            metric = by_key.get(key)
            if metric is None:
                continue
            metric["limit_mpa"] = float(self._fitness_limit_boxes[key].value())
            metric["weight"] = float(self._fitness_weight_boxes[key].value())
            # 限值来源由界面输入提供，留痕以区别于 config.py 的占位默认值。
            metric["limit_source"] = "user_input"
        return cfg

    # ---------------- 遗传算法 ----------------
    def _collect_ga_params(self):
        """从界面读取遗传算法参数。"""
        return {
            "pop_size": self.sp_pop.value(),
            "max_gen": self.sp_maxgen.value(),
            "elite": self.sp_elite.value(),
            "pc": self.sp_pc.value(),
            "pm": self.sp_pm.value(),
            "n_min": self.sp_nmin.value(),
            "n_max": self.sp_nmax.value(),
            "min_spacing": self.sp_min_spacing.value(),
            "spacing_tol": self.sp_spacing_tol.value(),
            # 布置方式与双层编码参数（等间距模式下求解器忽略后四项）
            "layout_mode": self.layout_mode(),
            "gap_ratio_max": self.sp_gap_ratio_max.value(),
            "max_gap": self.sp_max_gap.value(),
            "dirichlet_alpha": self.sp_dirichlet_alpha.value(),
            "skew_sigma": self.sp_skew_sigma.value(),
            # 近似结构抑制阈值（两种布置模式共用）
            "similarity_gap": self.sp_similarity_gap.value(),
            "fitness_rel_tol": self.sp_fitness_tol.value() / 100.0,
            # 与“生成候选点位”共用同一个 Y 幅值输入
            "y_amp": self.sp_y_amp.value(),
            "sigma_y": self.sp_sigma_y.value(),
            "sigma_x": self.sp_sigma_x.value(),
            "seed": (None if self.sp_seed.value() < 0 else self.sp_seed.value()),
        }

    def generate_initial_population(self):
        """生成初始种群并导出为多方案 AnalysisRequest JSON。"""
        if not self.grid:
            QMessageBox.warning(self, "提示", "请先生成栅格（含 2 点标定与禁区标记）")
            return

        ga_params = self._collect_ga_params()
        if ga_params["n_min"] > ga_params["n_max"]:
            QMessageBox.warning(self, "参数错误", "最少临时墩列数不能大于最多临时墩列数")
            return
        # 默认等间距评估方案数；不足阈值时询问是否改用非等间距
        if self._resolve_layout_mode_for_action() is None:
            return
        ga_params = self._collect_ga_params()

        try:
            solver = GeneticSolver(
                self.grid,
                ga=ga_params,
                fitness_config=self._collect_fitness_config(),
            )
        except ValueError as error:
            QMessageBox.warning(self, "无法生成初始种群", str(error))
            return

        # 永久墩为全种群共享固定点：不合法即整批不可行，导出前明确提示
        if not solver.permanent_piers_valid:
            QMessageBox.warning(
                self, "永久墩位置不合法",
                "存在不合法的永久墩，整批不可行，无法生成初始种群：\n"
                + "\n".join(solver.permanent_violations))
            return

        # 有效区域不足自动降列 / 间距差容许值无解放宽 / 宽段被迫置空：
        # 自动优化模式也必须显式确认，不再只写状态栏静默放宽
        warnings = list(getattr(solver, "pool_warnings", []))
        if warnings and not self._confirm_relaxation(
                "可行布墩约束已自动放宽", warnings):
            self.status("已取消生成初始种群：请调整禁布区域、最小间距或间距容差")
            return

        # 任务号唯一化：避免多次生成互相覆盖，监控也能区分不同批次
        task_id = "TASK-GA-INIT-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        if self.auto_optimize_enabled:
            path = str(runtime_paths.exports_dir() /
                       "GA_InitialPopulation_{}.json".format(task_id))
        else:
            path, _ = QFileDialog.getSaveFileName(
                self,
                "导出初始种群坐标 JSON",
                str(runtime_paths.exports_dir() / "GA_InitialPopulation.json"),
                "JSON 文件 (*.json)",
            )
            if not path:
                return
        try:
            request = solver.export_population(
                generation=0,
                task_id=task_id,
                project_id="TiedArchBridge_Push_01",
                launch_direction=(1.0, 0.0),
                path=path,
                permanent_piers=self.grid.permanent_piers_dict(),
            )
        except ValueError as error:
            QMessageBox.warning(
                self, "无法导出初始种群",
                "导出校验失败，未写出文件：\n{}\n"
                "请调整最小间距、禁区或永久墩位置后重试。".format(error))
            return
        self.solver = solver

        # 在交换目录留一份规范命名副本，供监控界面扫描与 A 侧回填
        exchange_dir = default_exchange_dir()
        try:
            exchange_dir.mkdir(parents=True, exist_ok=True)
            export_analysis_request(
                exchange_dir / request_filename(task_id), request)
        except Exception as error:
            self.status("警告：交换目录副本写入失败：{}".format(error))

        # 在图上高亮第一个方案，便于用户核对坐标
        self._clear_candidate_items()
        self.candidate_points = list(solver.pop[0].genes)
        xs = sorted({round(x, 6) for x, _ in self.candidate_points})
        ys = sorted({round(y, 6) for _, y in self.candidate_points})
        x_index = {value: index + 1 for index, value in enumerate(xs)}
        for x, y in self.candidate_points:
            self._add_temporary_point_item(
                x, y,
                "X={:.2f}(第{}列), Y={:.2f}".format(
                    x, x_index[round(float(x), 6)], y))

        if solver.variable_spacing:
            stat = gap_stats(solver.pop[0].xs, solver.anchor_xs)
            spacing_text = (
                "非等间距，首方案支承间距 {:.2f}~{:.2f} m（间距比 {:.2f}，"
                "上限 {:.2f}；悬臂跨上限 {:.1f} m，可行结构 {} 种）".format(
                    stat["min"], stat["max"], stat["ratio"],
                    solver.gap_ratio_max, solver.max_gap,
                    getattr(solver, "structure_count", 0)))
        elif solver.anchor_xs is not None:
            active = [s for s, k in zip(solver.best_allocation["spacings"],
                                        solver.best_allocation["counts"]) if k > 1]
            spacing_text = (
                "锚点等分，最优间距 {:.2f}~{:.2f} m（间距极差 {:.2f} m，"
                "容许 {:.2f} m，可行结构 {} 种）".format(
                    min(active) if active else 0.0,
                    max(active) if active else 0.0,
                    solver.best_allocation.get(
                        "support_spread", solver.best_allocation["spread"]),
                    getattr(solver, "spacing_tol", 0.0),
                    getattr(solver, "structure_count", 0)))
        else:
            spacing_text = "x {:.2f}".format(solver.pop[0].step)
        hint_text = " ".join(
            h for h in (getattr(solver, "pool_hint", ""),
                        getattr(solver, "diversity_hint", "")) if h)
        self.status(
            "{}：{} 个方案（每方案 {} 个临时墩，{} 列 × 2 排，"
            "Y 固定 {}, {}；固定永久墩 {} 个），已导出 {}。{}{}".format(
                "自动优化已启动" if self.auto_optimize_enabled else "初始种群已生成",
                len(request["cases"]),
                solver.pop[0].n_x * 2,
                solver.pop[0].n_x,
                "±{:.2f}".format(solver.pop[0].a),
                spacing_text,
                len(self.grid.permanent_piers),
                os.path.basename(path),
                "将自动迭代至收敛并给出推荐方案" if self.auto_optimize_enabled
                else "A 侧 M4 将使用 MIDAS 当前打开的 .mcb 模型自动开始计算，结果回填后按六指标计算适应度",
                (" " + hint_text) if hint_text else "",
            )
        )
        if not self.auto_optimize_enabled:
            QMessageBox.information(
                self,
                "初始种群已导出",
                "已生成 {} 个方案，仅含坐标（无钢筋用料编码）：\n{}\n\n"
                "文件为 B → A 的 AnalysisRequest；\n"
                "已切换到「进度监控」页，A 侧将自动开始 M4 计算；"
                "若 MIDAS 尚未打开模型，会提示先打开 MIDAS 并打开模型。{}{}".format(
                    len(request["cases"]), path,
                    ("\n\n提示：" + hint_text) if hint_text else "",
                    ("\n注意：" + solver.column_hint)
                    if getattr(solver, "column_hint", "") else ""),
            )
        # 通知主窗口切换到监控页、轮询该任务并自动启动 M4
        self.population_exported.emit(task_id, str(exchange_dir))

    def highlight_recommendation(self, scheme):
        """在图纸上高亮推荐方案的临时墩（永久墩由常驻图元单独绘制）。"""
        self._clear_candidate_items()
        temporary = [p for p in scheme.get("piers", [])
                     if p.get("pier_type", "temporary") == "temporary"]
        if self.affine is None:
            return
        xs = sorted({round(float(p["x"]), 6) for p in temporary})
        x_index = {value: idx + 1 for idx, value in enumerate(xs)}
        for pier in temporary:
            x, y = float(pier["x"]), float(pier["y"])
            self._add_temporary_point_item(
                x, y,
                "推荐方案 X={:.2f}(第{}列), Y={:.2f}".format(
                    x, x_index.get(round(x, 6), 0), y))
        self.candidate_points = [(float(p["x"]), float(p["y"]))
                                 for p in temporary]
        self.status("已在图上高亮推荐方案：{}（{} 个临时墩，适应度 {:.4f}）".format(
            scheme.get("label", ""), len(temporary),
            scheme.get("fitness", float("inf"))))

    # ---------------- 导入 ----------------
    # 说明：「导出栅格约束 JSON」与「导出 MIDAS 坐标 JSON」已按需求移除。
    # 栅格约束持久化通过 GridModel.save（供自检/脚本调用），坐标导出统一由
    # 「生成初始种群」完成（generate_initial_population），二者不再在 UI 暴露按钮。

    def import_grid(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "载入栅格约束文件", "", "JSON 文件 (*.json)")
        if not path:
            return

        try:
            self.grid = GridModel.load(path)
            self.affine = self.grid.affine
            self.candidate_points = []
            self._clear_candidate_items()

            if self.affine and self.pixmap_item:
                if self.affine.is_valid():
                    self._draw_grid()
                    self._redraw_permanent()
                else:
                    QMessageBox.warning(
                        self, "标定无效",
                        "约束文件中的仿射参数无效，已载入栅格数据但跳过重绘，"
                        "请重新完成 2 个控制点标定")
            stats = self.grid.stats()
            self.status(
                "约束文件已载入：{}，总栅格 {}，禁布 {}，永久墩 {}".format(
                    os.path.basename(path), stats["total"], stats["forbidden"],
                    len(self.grid.permanent_piers)
                )
            )
        except Exception as error:
            QMessageBox.warning(self, "载入失败", str(error))
