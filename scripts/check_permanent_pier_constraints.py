# -*- coding: utf-8 -*-
"""FP-B-05-02 自检：临时墩避让永久墩最小间距 + 永久墩合法性校验（轻量版）。

覆盖验收标准：
1. 临时墩落在任一永久墩 min_spacing 范围内时 check_layout 判不可行，
   _repair 后合规；
2. 边界：距离恰好等于 min_spacing 判可行；重叠 / 小于 min_spacing 判不可行；
3. 永久墩越界 / 落禁区时给出明确提示 / 整批不可行标记（不因个体而异）；
4. 导出校验：每个 case 临时墩与永久墩无重复 / 过近支承，pier_type 不变；
5. 候选点位生成避让永久墩；UI 录入非法永久墩被拒绝（offscreen 冒烟）。
"""
import math
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.CoordinateGeneration.grid_modeling.grid_model import GridModel  # noqa: E402
from src.CoordinateGeneration.optimization.ga import (  # noqa: E402
    GeneticSolver, Individual, check_layout, permanent_pier_violations,
)

_checks = []


def check(cond, label):
    _checks.append((bool(cond), label))
    print(("[OK] " if cond else "[FAIL] ") + label)


def make_grid():
    return GridModel(0.0, -30.0, 100.0, 60.0, grid_size=1.0)


def symmetric_genes(xs, a=15.8):
    return [(x, -a) for x in xs] + [(x, a) for x in xs]


GA = {
    "pop_size": 8, "max_gen": 3, "elite": 2, "pc": 0.9, "pm": 1.0,
    "p_count": 0.3, "n_min": 2, "n_max": 5, "min_spacing": 10.0,
    "y_amp": 15.8, "sigma_x": 4.0, "seed": 13,
}


def test_check_layout_boundary():
    grid = make_grid()
    genes = symmetric_genes([10.0, 40.0, 70.0])

    # 距离恰好等于 min_spacing（10.0）：边界判可行
    res = check_layout(genes, grid, min_spacing=10.0,
                       permanent_piers=[(50.0, 15.8)])
    check(res["valid"] and res["no_permanent_conflict"],
          "边界：临时墩与永久墩距离 = min_spacing 判可行")

    # 距离 9.9 < 10：判不可行
    res = check_layout(genes, grid, min_spacing=10.0,
                       permanent_piers=[(49.9, 15.8)])
    check(not res["valid"] and not res["no_permanent_conflict"],
          "临时墩与永久墩距离 < min_spacing 判不可行")

    # 完全重叠：判不可行
    res = check_layout(genes, grid, min_spacing=10.0,
                       permanent_piers=[(40.0, 15.8)])
    check(not res["valid"], "临时墩与永久墩重叠判不可行")
    check(any("永久墩" in v for v in res["violations"]),
          "违规原因包含永久墩间距描述")


def test_permanent_legality():
    grid = make_grid()
    check(permanent_pier_violations(grid, [(10.0, 20.0)]) == [],
          "合法永久墩（场地内且非禁区）无违规")

    v = permanent_pier_violations(grid, [(120.0, 0.0)])
    check(len(v) == 1 and "越出场地" in v[0], "越界永久墩给出明确违规描述")

    grid.set_cell(50, 50, True)
    v = permanent_pier_violations(grid, [(50.5, 20.5)])
    check(len(v) == 1 and "禁布栅格" in v[0], "禁布栅格永久墩给出明确违规描述")

    # 永久墩非法 -> 整批不可行标记（与个体无关）
    solver = GeneticSolver(
        grid, ga=GA, permanent_piers=[(120.0, 0.0)])
    check(not solver.permanent_piers_valid and solver.permanent_violations,
          "永久墩越界 -> 求解器标记整批不可行（不因个体而异）")


def test_repair_and_population():
    grid = make_grid()
    permanents = [(50.0, 15.8), (20.0, -15.8)]
    solver = GeneticSolver(grid, ga=GA, permanent_piers=permanents)
    check(solver.permanent_piers == permanents,
          "求解器自动接收永久墩列表")

    all_valid = all(
        check_layout(ind.genes, grid, min_spacing=10.0,
                     permanent_piers=permanents)["valid"]
        for ind in solver.pop)
    check(all_valid, "初始种群全部临时墩与永久墩距离 >= min_spacing")

    ind = Individual([50.0, 75.0], 15.8)   # 与永久墩 (50, 15.8) 重叠
    check(not check_layout(ind.genes, grid, min_spacing=10.0,
                           permanent_piers=permanents)["valid"],
          "冲突个体（重叠）初始判不可行")
    solver._repair(ind)
    res = check_layout(ind.genes, grid, min_spacing=10.0,
                       permanent_piers=permanents)
    check(res["valid"], "_repair 后冲突个体合规（避开永久墩）")

    # 进化一代后子代仍全部合规
    for item in solver.pop:
        item.fitness = 1.0
        item.feasible = True
    solver.step()
    children_valid = all(
        check_layout(item.genes, grid, min_spacing=10.0,
                     permanent_piers=permanents)["valid"]
        for item in solver.pop)
    check(children_valid, "step() 后子代临时墩仍全部避让永久墩")


def test_export_guard():
    grid = make_grid()
    grid.add_permanent_pier(50.0, 15.8)
    solver = GeneticSolver(grid, ga=GA)
    perm = grid.permanent_piers_dict()
    request = solver.export_population(generation=0, permanent_piers=perm)

    ok_types = True
    ok_clear = True
    for case in request["cases"]:
        permanents = [p for p in case["piers"]
                      if p.get("pier_type") == "permanent"]
        temporaries = [p for p in case["piers"]
                       if p.get("pier_type") == "temporary"]
        ok_types = ok_types and len(permanents) == 1 and bool(temporaries)
        for t in temporaries:
            for p in permanents:
                if math.hypot(t["x"] - p["x"], t["y"] - p["y"]) + 1e-4 < 10.0:
                    ok_clear = False
    check(ok_types, "导出：pier_type 语义保持（1 permanent + 若干 temporary）")
    check(ok_clear, "导出：已校验 case 中临时墩与永久墩无重复 / 过近支承")

    x0, y0 = solver.pop[0].genes[0]
    try:
        solver.export_population(
            permanent_piers=[{"x": x0, "y": y0, "pier_type": "permanent"}])
        rejected = False
    except ValueError as err:
        rejected = "导出校验失败" in str(err)
    check(rejected, "导出：临时墩与永久墩过近时拒绝导出（抛 ValueError）")

    try:
        solver.export_population(
            permanent_piers=[{"x": 999.0, "y": 0.0,
                              "pier_type": "permanent"}])
        rejected = False
    except ValueError as err:
        rejected = "永久墩不合法" in str(err)
    check(rejected, "导出：永久墩越界时拒绝导出（抛 ValueError）")


def test_candidate_points():
    grid = make_grid()
    x_min = grid.x0 + grid.grid_size * 0.5
    info = {}
    pts = grid.combination_candidate_points(
        y_amp=15.8, min_spacing=10.0,
        permanent_piers=[(x_min, 15.8)], max_try=20, out=info)
    edge_ok = (bool(pts)
               and info.get("available_intervals")
               and info["available_intervals"][0][0] >= x_min + 9.0
               and all(math.hypot(x - x_min, y - 15.8) + 1e-4 >= 10.0
                       for x, y in pts))
    check(edge_ok, "候选点位：边缘永久墩仍可生成且 x 可用区间收缩")

    pts = grid.combination_candidate_points(
        y_amp=15.8, min_spacing=10.0,
        permanent_piers=[(50.0, 0.0)], max_try=50)
    far_ok = bool(pts) and all(
        math.hypot(x - 50.0, y) + 1e-4 >= 10.0 for x, y in pts)
    check(far_ok, "候选点位：与远处永久墩距离保持 >= min_spacing")

    # 有效区域不足：自动降列并回传提示
    small = GridModel(0.0, -30.0, 28.0, 60.0, grid_size=1.0)
    small.add_permanent_pier(27.0, 15.8)
    info = {}
    pts = small.combination_candidate_points(
        y_amp=15.8, min_spacing=10.0, min_x_count=3, max_x_count=6,
        permanent_piers=small.permanent_piers, max_try=20, out=info)
    check(bool(pts) and info.get("column_adjusted")
          and info.get("actual_min_count", 99) < 3
          and all(math.hypot(x - 27.0, y - 15.8) + 1e-4 >= 10.0
                  for x, y in pts),
          "候选点位：有效区域不足自动降列并给出标记")


def test_edge_permanent_solver():
    """边缘永久墩下求解器：可用区间收缩、初始种群与导出全部合法。"""
    grid = GridModel(0.0, -30.0, 200.0, 60.0, grid_size=1.0)
    grid.add_permanent_pier(199.0, 15.8)
    solver = GeneticSolver(grid, ga=dict(GA, pop_size=20, n_min=3, n_max=8))
    ok = (solver.available_x
          and solver.available_x[0][1] <= 189.0 + 1e-3
          and solver.repair_failures == 0
          and all(check_layout(ind.genes, grid, min_spacing=10.0,
                               permanent_piers=solver.permanent_piers)["valid"]
                  for ind in solver.pop))
    check(ok, "求解器：右边缘永久墩下初始种群全部合法且未局限于边缘")

    request = solver.export_population(permanent_piers=grid.permanent_piers_dict())
    # 坐标完全相同的个体只提交一次（A 侧不重复计算），别名个体回填复用
    unique = len({ind.signature() for ind in solver.pop})
    check(len(request["cases"]) == unique and len(request["cases"]) <= 20,
          "求解器：边缘永久墩下导出校验通过（{} 个唯一 case / 20 个个体）".format(
              len(request["cases"])))

    # 有效区域不足：自动降列并给出 column_hint
    tight = GridModel(0.0, -30.0, 28.0, 60.0, grid_size=1.0)
    tight.add_permanent_pier(27.0, 15.8)
    s2 = GeneticSolver(tight, ga=dict(GA, pop_size=8, n_min=3, n_max=6))
    check(s2.n_min_adjusted and "有效区域不足" in s2.column_hint
          and all(check_layout(ind.genes, tight, min_spacing=10.0,
                               permanent_piers=s2.permanent_piers)["valid"]
                  for ind in s2.pop),
          "求解器：有效区域不足自动降列并给出提示")


def test_gui_invalid_permanent(app):
    from src.CoordinateGeneration.grid_modeling import grid_widget
    from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer

    grid = make_grid()
    grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
    tab = grid_widget.GridTab()
    tab.grid = grid
    tab.affine = grid.affine
    tab.scene.addItem(tab.hover_item)

    # 屏蔽模态弹窗，避免 offscreen 冒烟阻塞
    original_warning = grid_widget.QMessageBox.warning
    grid_widget.QMessageBox.warning = staticmethod(lambda *a, **k: None)
    try:
        tab._add_permanent_at(120.0, 0.0)   # 越界
        check(len(grid.permanent_piers) == 0,
              "UI 冒烟：越界坐标录入永久墩被拒绝")

        grid.set_cell(10, 50, True)         # 世界坐标约 x∈[10,11), y∈[20,21)
        tab._add_permanent_at(10.5, 20.5)   # 禁布栅格
        check(len(grid.permanent_piers) == 0,
              "UI 冒烟：禁布栅格永久墩被拒绝")

        tab._add_permanent_at(30.0, 20.0)   # 合法（远离禁区）
        check(len(grid.permanent_piers) == 1,
              "UI 冒烟：合法永久墩正常录入")
    finally:
        grid_widget.QMessageBox.warning = original_warning
        tab.close()


def test_gui_export_error_dialog(app):
    """导出校验抛 ValueError 时 UI 应弹窗提示，而不是未捕获异常。"""
    from src.CoordinateGeneration.grid_modeling import grid_widget
    from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer

    grid = make_grid()
    grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
    tab = grid_widget.GridTab()
    tab.grid = grid
    tab.affine = grid.affine

    warnings = []

    class FakeSolver:
        permanent_piers_valid = True
        n_min_adjusted = False
        spacing_tol_relaxed = False
        spacing_tol = 2.0
        column_hint = ""

        def export_population(self, **_kwargs):
            raise ValueError("导出校验失败：模拟冲突")

    orig_warning = grid_widget.QMessageBox.warning
    orig_information = grid_widget.QMessageBox.information
    orig_solver = grid_widget.GeneticSolver
    orig_fd = grid_widget.QFileDialog.getSaveFileName
    grid_widget.QMessageBox.warning = staticmethod(
        lambda *a, **k: warnings.append(
            "{} | {}".format(a[1], a[2]) if len(a) > 2 else ""))
    grid_widget.QMessageBox.information = staticmethod(lambda *a, **k: None)
    grid_widget.GeneticSolver = lambda *a, **k: FakeSolver()
    grid_widget.QFileDialog.getSaveFileName = staticmethod(
        lambda *a, **k: ("exports/fake.json", ""))
    try:
        tab.generate_initial_population()
    finally:
        grid_widget.QMessageBox.warning = orig_warning
        grid_widget.QMessageBox.information = orig_information
        grid_widget.GeneticSolver = orig_solver
        grid_widget.QFileDialog.getSaveFileName = orig_fd
        tab.close()
    check(any("无法导出初始种群" in w and "导出校验失败" in w
              for w in warnings),
          "UI：导出校验异常弹窗提示且不崩溃")


def test_anchor_extension():
    print("\n--- 多列永久墩锚点延拓 ---")
    grid = make_grid()
    perms = [(30.0, 15.8), (30.0, -15.8), (60.0, 15.8), (60.0, -15.8)]
    info = {}
    pts = grid.combination_candidate_points(
        y_amp=15.8, min_spacing=10.0, min_x_count=2, max_x_count=8,
        permanent_piers=perms, out=info)
    xs = sorted({round(x, 6) for x, _ in pts})
    check(any(30.0 < x < 60.0 for x in xs), "两列永久墩之间生成临时墩")
    check(any(x < 30.0 for x in xs) and any(x > 60.0 for x in xs),
          "两列永久墩外侧均生成临时墩")
    check(info.get("spacing_spread", 99) <= 3.0,
          "各段间距极差 <= 3 m（实测 {:.2f} m）".format(
              info.get("spacing_spread", 99)))

    for x, y in perms:
        grid.add_permanent_pier(x, y)
    ga = dict(GA, pop_size=10, n_min=2, n_max=8, seed=13)
    solver = GeneticSolver(grid, ga=ga)
    check(solver.repair_failures == 0, "锚点模式初始种群修复失败数为 0")
    ok_all = True
    for ind in solver.pop:
        res = check_layout(ind.genes, grid, min_spacing=10.0,
                           permanent_piers=solver.permanent_piers)
        ok_all = ok_all and res["valid"] and any(
            30.0 < x < 60.0 for x in ind.xs)
    check(ok_all, "锚点模式所有初始个体合法且覆盖永久墩中间区间")
    for ind in solver.pop:
        ind.fitness = 10.0 + ind.pier_count
        ind.feasible = True
    solver.step()
    ok_children = all(
        check_layout(ind.genes, grid, min_spacing=10.0,
                     permanent_piers=solver.permanent_piers)["valid"]
        for ind in solver.pop)
    check(ok_children, "锚点模式 step() 后子代仍全部合法")
    req = solver.export_population(permanent_piers=grid.permanent_piers_dict())
    ok_types = all(
        sum(1 for p in case["piers"] if p["pier_type"] == "permanent") == 4
        for case in req["cases"])
    check(ok_types, "锚点模式导出仍遵守 Spec v1.1：每 case 注入 4 个永久墩")


def test_gui_candidate_variant_rotation(app):
    """重复点击「生成候选点位」按钮应轮换可行方案，参数变化后重置为最优。"""
    from src.CoordinateGeneration.grid_modeling import grid_widget
    from src.CoordinateGeneration.grid_modeling.affine import AffineTransformer

    grid = make_grid()
    grid.affine = AffineTransformer(sx=1.0, sy=1.0, dx=0.0, dy=0.0)
    tab = grid_widget.GridTab()
    tab.grid = grid
    tab.affine = grid.affine
    tab.scene.addItem(tab.hover_item)
    for x in (30.0, 60.0):
        for y in (15.8, -15.8):
            grid.add_permanent_pier(x, y)

    orig_warning = grid_widget.QMessageBox.warning
    orig_info = grid_widget.QMessageBox.information
    grid_widget.QMessageBox.warning = staticmethod(lambda *a, **k: None)
    grid_widget.QMessageBox.information = staticmethod(lambda *a, **k: None)
    statuses = []
    orig_status = tab.status
    tab.status = lambda msg: statuses.append(msg)
    try:
        variants = []
        for _ in range(4):
            tab.b_random.click()
            xs = tuple(sorted({round(x, 6) for x, _ in tab.candidate_points}))
            variants.append(xs)
        distinct = len(set(variants))
        check(distinct >= 3,
              "UI 重复点击候选点位：轮换出 {} 组不同方案".format(distinct))
        check(variants[0] == variants[3] or distinct >= 4,
              "UI 方案轮换一轮后回到最优解")
        check(all(any(30.0 < x < 60.0 for x in xs) for xs in variants),
              "UI 每组轮换方案均在两列永久墩之间布有点")
        check(all("可行方案" in msg for msg in statuses),
              "UI 状态栏提示当前方案序号与轮换方式")

        # 配置变化后应重置回该配置下的最优分配
        tab.sp_min_spacing.setValue(10.5)
        tab.b_random.click()
        best_info = {}
        best_pts = grid.combination_candidate_points(
            y_amp=tab.sp_y_amp.value(), min_spacing=10.5,
            permanent_piers=grid.permanent_piers, out=best_info,
            variant_index=0)
        best_xs = tuple(sorted({round(x, 6) for x, _ in best_pts}))
        actual_xs = tuple(sorted({round(x, 6) for x, _ in tab.candidate_points}))
        expected_next = (
            (best_info.get("variant_index", 0) + 1)
            % best_info["variant_count"]
            if best_info.get("variant_count", 0) > 1 else 0)
        check(actual_xs == best_xs
              and tab._candidate_variant_index == expected_next,
              "UI 参数变化后重置到最优解并重新计数")
    finally:
        grid_widget.QMessageBox.warning = orig_warning
        grid_widget.QMessageBox.information = orig_info
        tab.status = orig_status
        tab.close()


def main():
    from PyQt5.QtWidgets import QApplication
    from src.CoordinateGeneration.qt_runtime import configure_qt_environment
    configure_qt_environment()
    app = QApplication.instance() or QApplication([])

    test_check_layout_boundary()
    test_permanent_legality()
    test_repair_and_population()
    test_export_guard()
    test_candidate_points()
    test_edge_permanent_solver()
    test_anchor_extension()
    test_gui_invalid_permanent(app)
    test_gui_export_error_dialog(app)
    test_gui_candidate_variant_rotation(app)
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
