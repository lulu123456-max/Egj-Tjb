# -*- coding: utf-8 -*-
"""回归测试：框选区域在标定/点击/缩放后保持有效。

场景（含用户反馈的 bug）：
1. 框选完成后区域应常驻显示，region_img 已提交；
2. 后续在地图上点击（含误入标定模式、框选模式残留点击）不得抹掉框；
3. 缩放只改视图变换，不动区域数据；
4. 标定完成、生成栅格不应提示“未选择区域”；
5. 再次点击“框选”才会清除旧区域；过小的拖拽不改变已提交区域。
使用 offscreen 平台，无需真实显示器。
"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(BASE_DIR, "src")
for path in (BASE_DIR, SRC_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtWidgets import (  # noqa: E402
    QApplication, QGraphicsPixmapItem, QGraphicsRectItem, QMessageBox,
)
from PyQt5.QtTest import QTest  # noqa: E402
from PyQt5.QtGui import QPixmap, QPen, QColor, QMouseEvent  # noqa: E402
from PyQt5.QtCore import Qt, QRectF, QPointF, QEvent  # noqa: E402

from src.CoordinateGeneration.grid_modeling.grid_widget import (  # noqa: E402
    GridTab, MODE_NONE, MODE_SELECT, MODE_CALIB,
)
from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer  # noqa: E402


class FakeEvent:
    def __init__(self, pos, button=Qt.LeftButton, buttons=Qt.LeftButton):
        self._pos = pos
        self._button = button
        self._buttons = buttons

    def pos(self):
        return self._pos

    def button(self):
        return self._button

    def buttons(self):
        return self._buttons


def send_view(tab, typ, scene_pt, button=Qt.LeftButton, buttons=None):
    """把鼠标事件发给 view 本身，覆盖 GridGraphicsView -> GridTab 的完整链路。"""
    pos = tab.view.mapFromScene(QPointF(*scene_pt))
    ev = QMouseEvent(typ, pos, button, button if buttons is None else buttons, Qt.NoModifier)
    QApplication.sendEvent(tab.view.viewport(), ev)


def setup_image(tab):
    tab.scene.clear()
    pixmap = QPixmap(600, 400)
    pixmap.fill(QColor("white"))
    tab.pixmap_item = QGraphicsPixmapItem(pixmap)
    tab.scene.addItem(tab.pixmap_item)
    tab.scene.setSceneRect(QRectF(pixmap.rect()))
    for attr, pen in (
        ("rect_item", QPen(QColor(0, 120, 215), 2, Qt.DashLine)),
        ("region_item", QPen(QColor(0, 160, 90), 2)),
    ):
        item = QGraphicsRectItem()
        item.setPen(pen)
        item.hide()
        tab.scene.addItem(item)
        setattr(tab, attr, item)
    tab.region_img = None
    tab._rubber_origin = None
    tab.view.fit_image()


def drag_select(tab, p1, p2):
    # 真实点击“框选研究区域”按钮，覆盖 clicked -> set_mode 的完整链路
    QTest.mouseClick(tab.b_region, Qt.LeftButton)
    assert tab.mode == MODE_SELECT, "点击框选按钮后未进入 SELECT 模式"
    send_view(tab, QEvent.MouseButtonPress, p1)
    send_view(tab, QEvent.MouseMove, p2, Qt.NoButton, Qt.LeftButton)
    send_view(tab, QEvent.MouseButtonRelease, p2, Qt.LeftButton, Qt.NoButton)


def assert_region(tab, expected=None):
    assert tab.region_img is not None, "region_img 丢失"
    assert tab.region_item.isVisible(), "已提交区域未常驻显示"
    assert not tab.rect_item.isVisible(), "橡皮筋框未隐藏"
    if expected is not None:
        got = (tab.region_img.left(), tab.region_img.top(),
               tab.region_img.width(), tab.region_img.height())
        assert all(abs(a - b) < 1.0 for a, b in zip(got, expected)), \
            "区域被改动: {} != {}".format(got, expected)


def main():
    app = QApplication.instance() or QApplication([])
    tab = GridTab()
    setup_image(tab)

    # 1) 框选：完成后自动退出 SELECT，区域常驻显示
    drag_select(tab, (50, 50), (250, 180))
    assert tab.mode == MODE_NONE, "框选完成后应退出 SELECT 模式"
    assert_region(tab, (50.0, 50.0, 200.0, 130.0))
    print("框选完成：region=(50,50,200,130)，已提交并常驻显示")

    # 2) 缩放：region_img 与显示都不变
    saved = QRectF(tab.region_img)
    tab.view.scale(2, 2)
    tab.view.scale(0.5, 0.5)
    tab.view.fit_image()
    assert_region(tab, (50.0, 50.0, 200.0, 130.0))
    assert abs(tab.region_img.width() - saved.width()) < 1e-6
    print("缩放/平移后：区域保持 ok")

    # 3) 用户反馈场景：进入标定模式后点击地图，区域不得消失
    tab.set_mode(MODE_CALIB)
    picked = []
    tab._pick_control_point = lambda pos: picked.append((pos.x(), pos.y()))
    send_view(tab, QEvent.MouseButtonPress, (120, 100))
    send_view(tab, QEvent.MouseButtonRelease, (120, 100), Qt.LeftButton, Qt.NoButton)
    assert len(picked) == 1, "标定点击未被处理"
    assert_region(tab, (50.0, 50.0, 200.0, 130.0))
    print("标定模式下点击地图：区域保持 ok")

    # 4) 普通左键点击也不得抹掉区域（旧实现会重置橡皮筋并隐藏框）
    send_view(tab, QEvent.MouseButtonPress, (300, 250))
    send_view(tab, QEvent.MouseButtonRelease, (300, 250), Qt.LeftButton, Qt.NoButton)
    assert_region(tab, (50.0, 50.0, 200.0, 130.0))
    print("任意地图点击：区域保持 ok")

    # 5) 标定 + 生成栅格：不应提示“未框选”
    tab.affine = AffineTransformer.from_control_points(
        [(0, 0), (100, 100)], [(0, 0), (100, 100)])
    tab.sp_grid.setValue(5.0)
    warnings = []
    orig_warning = QMessageBox.warning
    QMessageBox.warning = staticmethod(
        lambda *a, **k: warnings.append(a[2] if len(a) > 2 else ""))
    try:
        tab.build_grid()
    finally:
        QMessageBox.warning = orig_warning
    assert not any("框选" in str(w) for w in warnings), \
        "生成栅格仍提示未框选: {}".format(warnings)
    assert tab.grid is not None, "栅格未生成"
    assert_region(tab, (50.0, 50.0, 200.0, 130.0))
    print("生成栅格 ok：{} cells，无'未选择区域'提示".format(tab.grid.stats()["total"]))

    # 6) 生成栅格后处于禁区标记模式，任意拖拽不得破坏已提交区域
    send_view(tab, QEvent.MouseButtonPress, (300, 250))
    send_view(tab, QEvent.MouseMove, (320, 270), Qt.NoButton, Qt.LeftButton)
    send_view(tab, QEvent.MouseButtonRelease, (320, 270), Qt.LeftButton, Qt.NoButton)
    assert_region(tab, (50.0, 50.0, 200.0, 130.0))
    print("标记模式下拖拽：保留原区域 ok")

    # 7) 显式重新框选才清旧区域
    tab.set_mode(MODE_SELECT)
    assert tab.region_img is None, "点击‘重新框选’后旧区域未清除"
    drag_select(tab, (100, 80), (220, 160))
    assert_region(tab, (100.0, 80.0, 120.0, 80.0))
    print("重新框选：旧区域清除、新区域提交 ok")

    # 8) GA 参数收集：y_amp 与“生成候选点位”共用同一输入框
    assert tab._collect_ga_params()["y_amp"] == tab.sp_y_amp.value()
    tab.sp_y_amp.setValue(12.5)
    assert tab._collect_ga_params()["y_amp"] == 12.5, \
        "生成初始种群未使用支墩 Y 幅值输入框"
    print("GA 参数：y_amp 与候选点位输入框一致 ok")

    # 9) 端到端：点击“生成初始种群并导出 JSON”，文件里 y 必须是 ±输入值
    import json
    import importlib
    gw = importlib.import_module(
        "src.CoordinateGeneration.grid_modeling.grid_widget")
    out = os.path.join(BASE_DIR, "exports", "check_region_ga_population.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)

    ui_warnings = []

    class FakeDialogs:
        warning = staticmethod(lambda *a, **k: ui_warnings.append(
            a[2] if len(a) > 2 else ""))
        information = staticmethod(lambda *a, **k: None)

    class FakeFileDialog:
        getSaveFileName = staticmethod(lambda *a, **k: (out, ""))

    orig_msg, orig_fd = gw.QMessageBox, gw.QFileDialog
    gw.QMessageBox, gw.QFileDialog = FakeDialogs, FakeFileDialog
    try:
        # 初始种群需要横跨 y=0 的场地，这里单独准备一个合法栅格
        from src.CoordinateGeneration.grid_modeling.grid_model import GridModel
        tab.grid = GridModel(0.0, -30.0, 120.0, 60.0, 1.0)
        tab.sp_y_amp.setValue(15.8)
        tab.sp_pop.setValue(6)
        tab.generate_initial_population()
    finally:
        gw.QMessageBox, gw.QFileDialog = orig_msg, orig_fd
    assert not ui_warnings, "生成初始种群被拦截: {}".format(ui_warnings)
    with open(out, "r", encoding="utf-8") as fp:
        request = json.load(fp)
    assert len(request["cases"]) == 6, "导出方案数不符"
    for case in request["cases"]:
        for pier in case["piers"]:
            assert abs(abs(pier["y"]) - 15.8) < 1e-6, \
                "导出 JSON 中 y 不是 ±15.8: {}".format(pier["y"])
    print("端到端导出 JSON：6 个方案 y 恒为 ±15.8 ok")

    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
