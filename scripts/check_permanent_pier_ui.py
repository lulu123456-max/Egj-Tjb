# -*- coding: utf-8 -*-
"""FP-U-05-01 自检：永久墩 UI 标记、差异化显示、随任务保存、导出 pier_type。

覆盖验收标准：
1. 标记若干永久墩后，导出的 AnalysisRequest 中这些点 pier_type=permanent、
   其余 temporary（UI 导出统一走「生成初始种群」；另直测契约构造层）；
2. 清除/修改标记后重新导出结果一致；标记点 UI 显示与普通候选点颜色可区分；
3. GUI 冒烟（offscreen）：进入永久墩模式、增删、导出均不崩、不卡界面。

注：按需求已移除「导出栅格约束 JSON」「导出 MIDAS 坐标 JSON」按钮与方法，
坐标导出统一由「生成初始种群」完成（export_population 注入永久墩）。
"""
import json
import os
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.CoordinateGeneration.grid_modeling.grid_model import GridModel  # noqa: E402
from src.CoordinateGeneration.qt_runtime import configure_qt_environment  # noqa: E402

configure_qt_environment()

from PyQt5.QtWidgets import QApplication  # noqa: E402
from src.CoordinateGeneration.grid_modeling.grid_widget import (  # noqa: E402
    GridTab, MODE_NONE, MODE_PERMANENT, PERMANENT_COLOR, CANDIDATE_COLOR,
)

_checks = []


def check(cond, label):
    _checks.append((bool(cond), label))
    print(("[OK] " if cond else "[FAIL] ") + label)


def make_grid():
    """构造一个横跨 y=0 的 100x100m 栅格（栅格 10m，便于 GA 双排生成）。"""
    grid = GridModel(0.0, -50.0, 100.0, 100.0, 10.0)
    from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer
    # 单位映射：工程坐标 (x,y) 与图像坐标 (u,v) 相同，便于自检坐标断言
    grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
    return grid


def test_model_layer():
    """数据层：增删去重、随栅格文件保存/加载往返。"""
    grid = make_grid()
    check(grid.add_permanent_pier(10.0, 20.0), "新增永久墩 (10,20)")
    check(grid.add_permanent_pier(30.0, 40.0), "新增永久墩 (30,40)")
    check(not grid.add_permanent_pier(10.0, 20.0), "mm 精度去重：重复点不新增")
    check(len(grid.permanent_piers) == 2, "去重后永久墩数为 2")

    perm_dict = grid.permanent_piers_dict()
    check(all(p["pier_type"] == "permanent" for p in perm_dict),
          "permanent_piers_dict 每点带 pier_type=permanent")

    check(grid.remove_permanent_pier(30.0, 40.0), "删除永久墩 (30,40)")
    check(len(grid.permanent_piers) == 1, "删除后剩 1 个")
    grid.clear_permanent_piers()
    check(len(grid.permanent_piers) == 0, "清空永久墩")

    # 保存 / 加载往返
    grid.add_permanent_pier(12.345, 67.89)
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "grid.json")
        grid.save(path, {"image": "test.png"})
        loaded = GridModel.load(path)
    check(len(loaded.permanent_piers) == 1, "保存/加载后永久墩数量一致")
    check(abs(loaded.permanent_piers[0][0] - 12.345) < 1e-6
          and abs(loaded.permanent_piers[0][1] - 67.89) < 1e-6,
          "保存/加载后永久墩坐标可复现")

    # v2 旧文件（无 permanent_piers 字段）兼容：load 不报错、永久墩为空
    with tempfile.TemporaryDirectory() as td:
        old = grid.to_dict()
        old.pop("permanent_piers", None)
        old["version"] = 2
        path = os.path.join(td, "grid_v2.json")
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(old, fp)
        loaded_v2 = GridModel.load(path)
    check(len(loaded_v2.permanent_piers) == 0,
          "v2 旧文件（无 permanent_piers）兼容：加载后永久墩为空")


def test_export_pier_type():
    """导出层：手动/GA 两条路径都注入永久墩且带正确类型。"""
    from src.CoordinateGeneration.optimization.exchange_bridge import (
        build_analysis_case, build_analysis_request, parse_analysis_request,
    )
    from src.CoordinateGeneration.optimization.ga import GeneticSolver

    grid = make_grid()
    grid.add_permanent_pier(10.0, 20.0)
    grid.add_permanent_pier(30.0, 40.0)
    perm = grid.permanent_piers_dict()

    def verify_request(request, label):
        parsed = parse_analysis_request(request)
        case = parsed.cases[0]
        types = [p.pier_type for p in case.piers]
        check(types.count("permanent") == 2, label + "：含 2 个 permanent")
        check(types.count("temporary") >= 1, label + "：含 temporary")
        check(all(p.pier_type in ("permanent", "temporary") for p in case.piers),
              label + "：无非法/缺省类型")

    # --- 路径 1：契约构造层直测（build_analysis_case/build_analysis_request）---
    # UI 的手动导出按钮已移除，此处直测底层构造仍正确透传 pier_type
    temp_piers = [
        {"pier_id": "T01", "x": 5.0, "y": 15.8, "pier_type": "temporary"},
        {"pier_id": "T02", "x": 15.0, "y": -15.8, "pier_type": "temporary"},
    ]
    piers = list(temp_piers)
    for i, perm_i in enumerate(perm, start=1):
        piers.append(dict(perm_i, pier_id="F{:02d}".format(i)))
    case = build_analysis_case("G_TEST_I001", piers)
    request = build_analysis_request(
        task_id="TASK-TEST", project_id="P", cases=[case])
    verify_request(request, "契约构造层直测")

    # --- 路径 2：GA 初始种群导出 ---
    solver = GeneticSolver(grid, ga={"n_min": 2, "n_max": 3})
    req_ga = solver.export_population(generation=0, permanent_piers=perm)
    verify_request(req_ga, "GA 初始种群导出")

    # --- 清除/修改后重新导出一致 ---
    grid.clear_permanent_piers()
    req_after = solver.export_population(
        generation=0, permanent_piers=grid.permanent_piers_dict())
    parsed_after = parse_analysis_request(req_after)
    check(all(p.pier_type == "temporary"
              for c in parsed_after.cases for p in c.piers),
          "清除永久墩后重新导出：全部为 temporary")


def test_gui_smoke(app):
    """GUI 冒烟（offscreen）：模式切换、增删、差异化图元、清除。"""
    tab = GridTab()
    check(tab.grid is None, "GridTab 可 offscreen 构造")

    grid = make_grid()
    tab.grid = grid
    tab.affine = grid.affine
    tab.scene.addItem(tab.hover_item)  # 避免绘制相关图元缺失

    tab.set_mode(MODE_PERMANENT)
    check(tab.mode == MODE_PERMANENT and tab.b_mark_permanent.isChecked(),
          "可进入永久墩标记模式，按钮状态正确")

    tab._add_permanent_at(10.0, 20.0)
    tab._add_permanent_at(30.0, 40.0)
    check(len(tab.permanent_items) == 2, "添加后差异化图元数=2")
    check(len(tab.grid.permanent_piers) == 2, "模型层永久墩数=2")

    tab._remove_permanent_at(10.0, 20.0)
    check(len(tab.permanent_items) == 1, "删除后差异化图元数=1")

    tab.clear_permanent_piers()
    check(len(tab.permanent_items) == 0, "清除后差异化图元数=0")

    # 双排成对点选、自由坐标（不吸附格栅）与「完成点选」按钮
    tab.set_mode(MODE_PERMANENT)
    check(tab.b_finish_permanent.isEnabled(),
          "永久墩标记模式下「完成点选」按钮可用")
    tab._add_permanent_pair_at(55.37)
    check(len(tab.grid.permanent_piers) == 2
          and len(tab.permanent_items) == 2
          and all(abs(y) == 15.8 for _, y in tab.grid.permanent_piers),
          "按 X 成对生成 ±Y 双排永久墩")
    check(abs(tab.grid.permanent_piers[0][0] - 55.37) < 1e-9,
          "永久墩 X 为自由坐标，不吸附格栅（10m 栅格下保留 55.37）")
    tab.finish_permanent_picking()
    check(tab.mode == MODE_NONE and not tab.b_finish_permanent.isEnabled(),
          "「完成点选」退出标记模式并恢复按钮禁用")
    tab.clear_permanent_piers()

    # 颜色区分：永久墩色 != 候选点色
    check(PERMANENT_COLOR != CANDIDATE_COLOR,
          "永久墩与临时候选点配色不同（差异化显示）")

    tab.close()


def main():
    app = QApplication.instance() or QApplication([])
    test_model_layer()
    test_export_pier_type()
    test_gui_smoke(app)
    app.quit()

    failed = [label for ok, label in _checks if not ok]
    print("\n共 {} 项检查，失败 {} 项".format(len(_checks), len(failed)))
    if failed:
        for label in failed:
            print("  - FAIL:", label)
        sys.exit(1)
    print("全部检查通过。")


if __name__ == "__main__":
    main()
