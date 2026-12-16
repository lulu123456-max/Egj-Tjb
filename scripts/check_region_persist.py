# -*- coding: utf-8 -*-
"""回归测试：框选方式对齐初始版本。

初始版本用单个 rect_item 常驻显示框选区域，region_img 保存数据；
缩放只改变视图变换，不动矩形数据；标定/生成栅格不应提示“未选择区域”。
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
from PyQt5.QtGui import QPixmap, QPen, QColor  # noqa: E402
from PyQt5.QtCore import Qt, QRectF, QPointF  # noqa: E402

from src.CoordinateGeneration.grid_modeling.grid_widget import GridTab, MODE_SELECT  # noqa: E402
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


def main():
    app = QApplication.instance() or QApplication([])
    tab = GridTab()

    # 模拟加载图纸
    tab.scene.clear()
    pixmap = QPixmap(400, 300)
    pixmap.fill()
    tab.pixmap_item = QGraphicsPixmapItem(pixmap)
    tab.scene.addItem(tab.pixmap_item)
    tab.scene.setSceneRect(QRectF(pixmap.rect()))
    # scene.clear() 会销毁原 rect_item，按 load_image 的方式重建
    tab.rect_item = QGraphicsRectItem()
    tab.rect_item.setPen(QPen(QColor(0, 120, 215), 2, Qt.DashLine))
    tab.rect_item.hide()
    tab.scene.addItem(tab.rect_item)
    tab.view.fit_image()

    # 1) 框选：rect_item 常驻显示，region_img 保存数据
    tab.set_mode(MODE_SELECT)
    p1 = tab.view.mapFromScene(QPointF(50, 50))
    p2 = tab.view.mapFromScene(QPointF(200, 150))
    tab.on_view_press(FakeEvent(p1))
    tab.on_view_move(FakeEvent(p2))
    tab.on_view_release(FakeEvent(p2))
    assert tab.region_img is not None, "框选后 region_img 为空"
    assert tab.rect_item.isVisible(), "框选后矩形未显示"
    saved = QRectF(tab.region_img)
    print("框选完成: region={}".format((
        round(saved.left(), 1), round(saved.top(), 1),
        round(saved.width(), 1), round(saved.height(), 1))))

    # 2) 缩放（模拟滚轮）：矩形数据不变、仍显示
    tab.view.scale(2, 2)
    tab.view.scale(0.5, 0.5)
    tab.view.fit_image()
    assert tab.region_img is not None, "缩放后 region_img 丢失"
    assert tab.rect_item.isVisible(), "缩放后矩形消失"
    assert abs(tab.region_img.width() - saved.width()) < 1e-6, "缩放后矩形数据被改动"
    print("缩放/平移后: 矩形保持 ok")

    # 3) 标定 + 生成栅格：不应提示“未选择区域”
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
    print("生成栅格 ok: {} cells, 无‘未选择区域’提示".format(
        tab.grid.stats()["total"]))

    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
