# -*- coding: utf-8 -*-
"""建模页布局自检（offscreen）：验证参数设置已移到显示区下方且宽度充足。

检查项：
1. 根布局为上下分区（上部内容区 + 下部参数区），参数区位于显示区下方；
2. 遗传算法参数与适应度函数参数横向并排，各自宽度充足；
3. 遗传算法参数拆成两列 form，降低参数区高度；
4. 适应度三列表格（指标/限值/权重）各列宽度充足，无文字挤压；
5. 显示区仍保有足够高度。
"""

import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtWidgets import (  # noqa: E402
    QApplication, QFormLayout, QGridLayout, QHBoxLayout, QVBoxLayout,
)

from src.CoordinateGeneration.grid_modeling.grid_widget import GridTab  # noqa: E402


def main():
    app = QApplication.instance() or QApplication([])

    widget = GridTab()
    widget.resize(1280, 800)
    widget.show()
    app.processEvents()

    root = widget.layout()
    assert isinstance(root, QVBoxLayout), "根布局应为上下分区 QVBoxLayout"
    assert root.count() == 2, "根布局应只有上部内容区与下部参数区两项"
    content = root.itemAt(0).layout()
    params_panel = root.itemAt(1).widget()
    assert isinstance(content, QHBoxLayout), "上部应为左右分区 QHBoxLayout"
    assert params_panel is not None, "下部参数区应存在"
    panel = content.itemAt(0).widget()
    view = content.itemAt(1).widget()
    assert panel is not None and view is not None, "上部应含工具面板与显示区"

    # 1. 参数区在显示区下方，且不吞掉整个窗口高度
    assert params_panel.y() >= view.y() + view.height() - 2, \
        "参数区应位于显示区下方：params.y={} view.bottom={}".format(
            params_panel.y(), view.y() + view.height())
    assert params_panel.height() < 400, \
        "参数区不应占用过多高度：{}".format(params_panel.height())
    print("[1/5] 上下分区与参数区位置 OK")

    # 2. 两组参数横排且各自宽度充足（旧版窄栏仅 250px）
    params_layout = params_panel.layout()
    assert isinstance(params_layout, QHBoxLayout), "参数区应横向并排"
    assert params_layout.count() == 2, "参数区应有两组参数"
    ga_group = params_layout.itemAt(0).widget()
    fitness_group = params_layout.itemAt(1).widget()
    assert ga_group.width() > 400, \
        "遗传算法参数组宽度不足：{}".format(ga_group.width())
    assert fitness_group.width() > 400, \
        "适应度参数组宽度不足：{}".format(fitness_group.width())
    print("[2/5] 两组参数横排宽度 OK（{} / {}）".format(
        ga_group.width(), fitness_group.width()))

    # 3. GA 参数拆两列
    ga_cols = ga_group.layout()
    assert isinstance(ga_cols, QHBoxLayout), "GA 参数应为两列布局"
    forms = [ga_cols.itemAt(i).layout() for i in range(ga_cols.count())]
    assert len(forms) == 2 and all(isinstance(f, QFormLayout) for f in forms), \
        "GA 参数应拆成两个 QFormLayout"
    print("[3/5] GA 参数双列布局 OK")

    # 4. 适应度三列表格各列宽度充足
    fitness_layout = fitness_group.layout()
    assert isinstance(fitness_layout, QVBoxLayout), "适应度参数应为纵向布局"
    metrics_grid = next(
        (fitness_layout.itemAt(i).layout() for i in range(fitness_layout.count())
         if isinstance(fitness_layout.itemAt(i).layout(), QGridLayout)),
        None,
    )
    assert metrics_grid is not None, "未找到六项指标表格"
    name_label = metrics_grid.itemAtPosition(1, 0).widget()
    limit_box = metrics_grid.itemAtPosition(1, 1).widget()
    weight_box = metrics_grid.itemAtPosition(1, 2).widget()
    assert name_label.width() > 90, \
        "指标名列过窄：{}".format(name_label.width())
    assert limit_box.width() > 90, \
        "限值列过窄：{}".format(limit_box.width())
    assert weight_box.width() > 50, \
        "权重列过窄：{}".format(weight_box.width())
    assert widget.sp_penalty_big.width() > 80, \
        "惩罚系数输入框过窄：{}".format(widget.sp_penalty_big.width())
    print("[4/5] 适应度表格列宽 OK（{} / {} / {}）".format(
        name_label.width(), limit_box.width(), weight_box.width()))

    # 5. 显示区高度
    assert view.height() > 300, \
        "显示区高度不足：{}".format(view.height())
    print("[5/5] 显示区高度 OK（{}）".format(view.height()))

    widget.close()
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
