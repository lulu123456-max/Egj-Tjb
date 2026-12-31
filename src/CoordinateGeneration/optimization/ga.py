# -*- coding: utf-8 -*-
"""临时支墩布置多目标遗传算法求解器（x 坐标 + 个数编码，Y 由用户输入固定）。

编码规则（FP-B-04-01，决策 D7）
------------------------------
- **y 不纳入编码**：两排临时墩的 y 恒为 ``-Y``、``+Y``（用户输入幅值，
  即 ``ga['y_amp']``，默认界面 15.8），由 :class:`Individual` 的 ``a`` 承载。
  为兼容旧调用，未传 ``y_amp`` 时仍保留旧的幅值随机/变异行为。
- **纳入编码的是临时墩 x 坐标与墩个数**：
  * ``xs``：沿顶推方向的 x 坐标序列，序列长度 ``n_x`` 即 x 列数；
  * 临时墩数目（第二目标）``pier_count = 2 * n_x``，个数变化通过
    ``n_x ± 1`` 的列数变异实现（见 :meth:`GeneticSolver._mutate_count`）。

布置模式（``layout_mode``）
---------------------------
- ``uniform``（默认，等间距）：``xs`` 由段基因 ``counts`` 唯一决定，
  有永久墩时以永久墩 x 列为锚点分段等分，无永久墩时全局等分；
- ``variable``（非等间距）：双层编码 ``counts + ratios``，``counts``
  决定各锚点段内临时墩列数，``ratios`` 决定段内支承间距比例，解码为
  ``x = lo_i + w_i * cumsum(r_i)[:-1]``；间距层需满足 ``Σr=1``、
  ``r_j >= min_spacing/w_i``、全线 ``max/min <= gap_ratio_max`` 与
  ``max_gap`` 三项安全阀。交叉/变异/修复/检查点均按模式分派，
  等分模式行为与改动前完全一致。
- 每列 x 对应两排墩：``[(x, -a), (x, a) for x in xs]``，与
  ``GridModel.combination_candidate_points`` 的生成规则完全一致。

多目标优化（NSGA-II 风格，目标均为越小越优）
--------------------------------------------
1. 目标 1：力学综合得分 ``fitness``（六项力学指标加权归一化利用率 +
   超限重罚，见 :func:`fitness.calculate_fitness`）；
2. 目标 2：临时支墩数目 ``pier_count``（永久墩不计入，见 FP-B-03-02 / B-05-03）。

- 非支配排序：:func:`dominates` / :func:`fast_non_dominated_sort`；
- 拥挤度距离：:func:`crowding_distance`（同一非支配层内维持目标空间多样性）；
- 选择：二元锦标赛（先比非支配层 rank，同层比拥挤度，再比力学得分）；
- 精英保留：优先保留第一非支配层中拥挤度大者，连同适应度原样进入下一代；
- 档案：:attr:`GeneticSolver.archive` 保存跨代非支配解集合（Pareto 档案），
  :meth:`GeneticSolver.pareto_front` 输出当前 Pareto 前沿，
  :attr:`GeneticSolver.front_history` 记录每代前沿（每代档案）。

约束（硬约束，生成即修复）
--------------------------
1. 所有墩位不得落在禁布栅格 / 越出场地；
2. y 坐标恰好为一对相反数 ``-a``、``+a``；
3. x 坐标结构：等间距模式要求无永久墩时全局等间距（相邻差相等，容差内）、
   有永久墩时以永久墩 x 列为锚点分段等间距（段间在永久墩处允许跳空）；
   非等间距模式不校验等分，改用最小间距、最大/最小支承间距比与最大悬臂跨
   三项安全阀。两种模式下列数均在 ``[n_min, n_max]`` 可行集内（不足时自动降列）；
4. 任意临时墩与任一永久墩的欧氏距离不小于 ``min_spacing``（FP-B-05-02；
   永久墩不在个体编码内，由外部注入，见 :func:`check_layout` /
   :func:`permanent_pier_violations`）。

外部评价驱动方式
----------------
由于有限元分析是外部异步过程，本求解器沿用「导出种群 → 外部分析 →
导入结果回填适应度 → 进化一代」的驱动方式，不在迭代内部直接调 API。
"""

import math
import random

from ..grid_modeling.grid_model import (
    anchor_allocations,
    anchor_bounds,
    anchor_candidate_xs,
    anchor_candidate_xs_from_ratios,
    anchor_feasible_allocations,
    anchor_segment_counts,
    anchor_segment_table,
    anchor_x_columns,
    available_x_intervals,
    cdf_child_ratios,
    decode_anchor_counts,
    drop_conflicting_end_columns,
    find_gap_chain,
    gap_stats,
    normalize_ratios,
    permanent_forbidden_x_bands,
    segment_has_alt,
    spacing_ratios_from_xs,
    support_spacing_stats,
    uniform_spacing_ratios,
    variable_segment_positions,
    variable_segment_table,
)
from .config import default_fitness_config
from .fitness import calculate_fitness

# MIDAS JSON 契约：统一走 exchange_bridge（底层复用 midas_opt.exchange 完整实现）
try:
    from .exchange_bridge import build_analysis_request, results_by_case_id
except ImportError:  # 允许单独以脚本方式导入本模块
    from src.CoordinateGeneration.optimization.exchange_bridge import (
        build_analysis_request,
        results_by_case_id,
    )


EPS = 1e-6

# 临时墩布置模式：等间距（现状）/ 非等间距（双层编码 counts + ratios）
LAYOUT_UNIFORM = "uniform"
LAYOUT_VARIABLE = "variable"
LAYOUT_MODES = (LAYOUT_UNIFORM, LAYOUT_VARIABLE)

# 非等间距参数默认值（与可视化 demo 口径一致，另加绝对最大悬臂跨安全阀）
DEFAULT_GAP_RATIO_MAX = 3.0
DEFAULT_MAX_GAP = 60.0
DEFAULT_DIRICHLET_ALPHA = 8.0
DEFAULT_SKEW_SIGMA = 0.15

# 近似结构抑制阈值：布局综合差异小于该值时不直接接受子代，而是重抽样替换。
# 等分模式退化为各锚点段等分数差之和，默认 2.0 与既有 gap=2 行为一致；
# 非等间距模式再叠加间距比例 ratios 的 L1 距离，量纲不同（同 counts 的
# L1 通常只有 0.1~0.3），故默认 0.2，否则几乎全部非等间距子代都会被判近似。
DEFAULT_SIMILARITY_GAP = 2.0  # 兼容旧导入；等间距模式默认值
DEFAULT_SIMILARITY_GAP_UNIFORM = 2.0
DEFAULT_SIMILARITY_GAP_VARIABLE = 0.2


def normalize_layout_mode(value):
    """把界面 / 检查点里的布置模式归一到 ``uniform`` / ``variable``。"""
    text = str(value or LAYOUT_UNIFORM).strip().lower()
    return text if text in LAYOUT_MODES else LAYOUT_UNIFORM


class Individual:
    """一个临时墩布置方案（个体）。

    ``genes`` 是纯坐标 ``[(x, y), ...]``；内部以 ``(xs, a, ratios)``
    参数化保存，其中 ``len(xs)`` 即 x 列数（墩个数的编码）；``ratios``
    仅在非等间距模式使用（按锚点段分组的间距比例），等分模式恒为 None。
    任何时刻都满足「y=±a」及对应模式的 x 结构约束：等分模式为分段/全局
    等间距，非等分模式由 ratios 投影与修复保证三项间距安全阀。
    """

    __slots__ = ("_xs", "_a", "_ratios", "fitness", "feasible", "indicators",
                 "case_base", "index")

    def __init__(self, xs, a, fitness=float("inf"), feasible=True,
                 indicators=None, case_base=None, index=None, ratios=None):
        self._xs = tuple(float(x) for x in sorted(xs))
        self._a = abs(float(a))
        # 非等间距模式的间距层基因：按锚点段分组的 tuple(tuple(float))，
        # 第 i 段长度 = 段等分数 k_i，Σ=1；等间距模式恒为 None（零回归）。
        self._ratios = (tuple(tuple(float(v) for v in seg) for seg in ratios)
                        if ratios is not None else None)
        self.fitness = float(fitness)
        self.feasible = bool(feasible)
        self.indicators = dict(indicators or {})
        self.case_base = case_base
        self.index = index

    # ---------- 核心属性 ----------
    @property
    def xs(self):
        """临时墩 x 序列（元组）；长度即 x 列数（个数基因）。

        无永久墩时全局等间距；有永久墩时按永久墩锚点分段等间距。
        """
        return self._xs

    @property
    def a(self):
        """横向幅值（两排 y = ±a，由用户 Y 值输入固定）。"""
        return self._a

    @property
    def ratios(self):
        """非等间距模式的间距层基因（按锚点段分组），等间距模式为 None。"""
        return self._ratios

    @property
    def step(self):
        """相邻 x 间距；只有一个 x 时返回 0。"""
        if len(self._xs) < 2:
            return 0.0
        return self._xs[1] - self._xs[0]

    @property
    def n_x(self):
        return len(self._xs)

    @property
    def genes(self):
        """纯坐标编码 ``[(x, y), ...]``（无钢筋用料代码）。"""
        return [(x, y) for x in self._xs for y in (-self._a, self._a)]

    @property
    def pier_count(self):
        """临时支墩数目（第二目标）；永久墩由固定层承载，始终不计入。"""
        return 2 * self.n_x

    @property
    def objectives(self):
        """双目标值 ``(力学综合得分, 临时支墩数目)``，均越小越优。"""
        return (self.fitness, self.pier_count)

    def signature(self):
        """布局去重键（同布局不重复进 Pareto 档案）。"""
        return (round(self._a, 6),
                tuple(round(x, 6) for x in self._xs))

    # ---------- 内部写方法（供求解器变异 / 修复使用） ----------
    def _set_xs(self, xs):
        self._xs = tuple(float(x) for x in sorted(xs))

    def _set_a(self, a):
        self._a = abs(float(a))

    def _set_ratios(self, ratios):
        self._ratios = (tuple(tuple(float(v) for v in seg) for seg in ratios)
                        if ratios is not None else None)

    # ---------- 序列化 ----------
    def to_dict(self):
        return {
            "genes": [list(g) for g in self.genes],
            "xs": list(self._xs),
            "a": self._a,
            "ratios": ([list(seg) for seg in self._ratios]
                       if self._ratios is not None else None),
            "fitness": self.fitness,
            "feasible": self.feasible,
            "indicators": self.indicators,
            "case_base": self.case_base,
            "index": self.index,
        }

    @classmethod
    def from_dict(cls, d):
        return cls(
            d.get("xs") or [g[0] for g in d["genes"][::2]],
            d.get("a", max(abs(g[1]) for g in d["genes"])),
            fitness=d.get("fitness", float("inf")),
            feasible=d.get("feasible", True),
            indicators=d.get("indicators", {}),
            case_base=d.get("case_base"),
            index=d.get("index"),
            ratios=d.get("ratios"),
        )

    def __repr__(self):
        return ("Individual(n_x={}, a={:.3f}, step={:.3f}, fitness={})".format(
            self.n_x, self._a, self.step,
            "inf" if math.isinf(self.fitness) else round(self.fitness, 6)))


# ---------------- 多目标排序工具（NSGA-II） ----------------
def dominates(a, b):
    """判断个体 ``a`` 是否 Pareto 支配 ``b``（两目标均越小越优）。

    规则：
    - 未评价 / 评价失败个体（``fitness`` 非有限）不被任何个体支配，也不支配
      其他个体；但已评价个体支配未评价 / 失败个体；
    - 双方均已评价时：``a.fitness <= b.fitness`` 且
      ``a.pier_count <= b.pier_count``，且至少一项严格更小。
    """
    a_ok = math.isfinite(a.fitness)
    b_ok = math.isfinite(b.fitness)
    if not a_ok:
        return False
    if not b_ok:
        return True
    if a.fitness > b.fitness or a.pier_count > b.pier_count:
        return False
    return a.fitness < b.fitness or a.pier_count < b.pier_count


def fast_non_dominated_sort(individuals):
    """快速非支配排序，返回按层排列的下标列表 ``[[层0], [层1], ...]``。"""
    n = len(individuals)
    if n == 0:
        return []
    dominated_by = [[] for _ in range(n)]   # i 支配的个体下标
    dom_count = [0] * n                     # 支配个体 i 的个体数
    fronts = [[]]
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            if dominates(individuals[i], individuals[j]):
                dominated_by[i].append(j)
            elif dominates(individuals[j], individuals[i]):
                dom_count[i] += 1
        if dom_count[i] == 0:
            fronts[0].append(i)
    current = 0
    while current < len(fronts) and fronts[current]:
        nxt = []
        for i in fronts[current]:
            for j in dominated_by[i]:
                dom_count[j] -= 1
                if dom_count[j] == 0:
                    nxt.append(j)
        current += 1
        if nxt:
            fronts.append(nxt)
    return [front for front in fronts if front]


def crowding_distance(points):
    """计算同一非支配层内各点的拥挤度距离。

    ``points`` 为 ``[(目标1, 目标2), ...]``（均越小越优）；边界点距离为
    ``inf``，内部点按各目标归一化跨度累加相邻差。
    """
    m = len(points)
    if m == 0:
        return []
    dist = [0.0] * m
    if m <= 2:
        return [float("inf")] * m
    for obj_index in (0, 1):
        order = sorted(range(m), key=lambda k: points[k][obj_index])
        dist[order[0]] = float("inf")
        dist[order[-1]] = float("inf")
        span = points[order[-1]][obj_index] - points[order[0]][obj_index]
        if span <= 0:
            continue
        for rank in range(1, m - 1):
            prev_v = points[order[rank - 1]][obj_index]
            next_v = points[order[rank + 1]][obj_index]
            dist[order[rank]] += (next_v - prev_v) / span
    return dist


def _normalize_permanent_piers(permanent_piers):
    """把永久墩输入统一成 ``[(x, y), ...]``。

    支持 ``(x, y)`` 元组 / 列表，或 ``{"x": .., "y": ..}`` 字典
    （``GridModel.permanent_piers_dict`` 的输出）。
    """
    result = []
    for item in permanent_piers or []:
        if isinstance(item, dict):
            result.append((float(item["x"]), float(item["y"])))
        else:
            result.append((float(item[0]), float(item[1])))
    return result


def permanent_pier_violations(grid, permanent_piers, tol=1e-4):
    """校验永久墩自身合法性（不越界、不落禁布栅格）。

    永久墩为全种群共享固定点，判定不因个体而异，用于“整批不可行”提示。
    返回违规描述列表；空列表表示全部合法。
    """
    violations = []
    x_lo, x_hi = grid.x0, grid.x0 + grid.width
    y_lo, y_hi = grid.y0, grid.y0 + grid.height
    for index, (x, y) in enumerate(
            _normalize_permanent_piers(permanent_piers), start=1):
        if not (x_lo - tol <= x <= x_hi + tol
                and y_lo - tol <= y <= y_hi + tol):
            violations.append(
                "永久墩 F{:02d} ({:.3f}, {:.3f}) 越出场地范围 "
                "[{:.1f}, {:.1f}] × [{:.1f}, {:.1f}]".format(
                    index, x, y, x_lo, x_hi, y_lo, y_hi))
        elif grid.is_world_forbidden(x, y):
            violations.append(
                "永久墩 F{:02d} ({:.3f}, {:.3f}) 落在禁布栅格".format(
                    index, x, y))
    return violations


def check_layout(genes, grid, min_spacing=None, tol=1e-4,
                 permanent_piers=None, allow_variable_spacing=False,
                 gap_ratio_max=None, max_gap=None):
    """检查一套坐标是否满足硬约束。

    返回字典：``valid``、``y_symmetric``、``x_uniform``、``no_forbidden``、
    ``no_permanent_conflict``、``violations``（违反原因列表）、
    ``spacing_min`` / ``spacing_max`` / ``spacing_ratio``（全线相邻支承间距
    统计）。可独立调用用于验证。

    ``permanent_piers`` 非空且给出 ``min_spacing`` 时，额外校验任意临时墩与
    任一永久墩的欧氏距离不小于 ``min_spacing``（距离恰等于阈值判可行）。

    ``allow_variable_spacing`` 为真（非等间距模式）时，不再把「段内等分」
    作为硬约束，改由 ``min_spacing``（全线真实相邻支承间距）、
    ``gap_ratio_max``（最大/最小支承间距比上限）与 ``max_gap``（绝对最大
    悬臂跨上限）三项安全阀接替；``x_uniform`` 仍如实反映是否等分。
    不传这三个新参数时行为与等分模式完全一致。
    """
    genes = [(float(x), float(y)) for x, y in genes]
    violations = []

    # --- y 关于 0 对称：只允许两个值且互为相反数 ---
    ys = sorted({round(y, 6) for _, y in genes})
    y_symmetric = (
        len(ys) == 2
        and abs(ys[0] + ys[1]) <= tol
        and abs(ys[0]) > tol
    )
    if not y_symmetric:
        violations.append("y 不为一对相反数 / 不止两排：{}".format(ys))

    # --- x 等间距：每个 x 应恰好对应两排 ---
    # 有永久墩时以永久墩 x 列为锚点分段校验（段内等间距，段间允许跳空）；
    # 无永久墩时保持全局等间距校验。
    permanents = _normalize_permanent_piers(permanent_piers)
    perm_x_cols = anchor_x_columns(permanents) if permanents else []
    xs = sorted({round(x, 6) for x, _ in genes})
    if len(genes) != 2 * len(xs):
        violations.append("x 与 y 未构成笛卡尔积（每列应恰好两墩）")
    if perm_x_cols:
        edges = [-math.inf] + sorted(set(perm_x_cols)) + [math.inf]
        groups = []
        for lo, hi in zip(edges, edges[1:]):
            g = [x for x in xs if lo < x < hi]
            if g:
                groups.append(g)
        seg_steps = [b - a for g in groups for a, b in zip(g, g[1:])]
        x_uniform = all(
            (max(b - a for a, b in zip(g, g[1:]))
             - min(b - a for a, b in zip(g, g[1:]))) <= tol
            for g in groups if len(g) >= 2)
        if not x_uniform and not allow_variable_spacing:
            violations.append("x 在永久墩分段内间距不等")
        if seg_steps and min_spacing is not None and min(seg_steps) + tol < min_spacing:
            violations.append("x 间距 {:.3f} 小于最小间距 {:.3f}".format(
                min(seg_steps), min_spacing))
        # 全线相邻支承间距（临时墩 + 内部永久墩锚点）
        supports = sorted(set(xs) | set(perm_x_cols))
        gaps = [b - a for a, b in zip(supports, supports[1:])]
    elif len(xs) >= 2:
        steps = [xs[i + 1] - xs[i] for i in range(len(xs) - 1)]
        x_uniform = (max(steps) - min(steps)) <= tol
        if not x_uniform and not allow_variable_spacing:
            violations.append("x 间距不等：{}".format(
                [round(s, 4) for s in steps]))
        if min_spacing is not None and min(steps) + tol < min_spacing:
            violations.append("x 间距 {:.3f} 小于最小间距 {:.3f}".format(
                min(steps), min_spacing))
        gaps = list(steps)
    else:
        x_uniform = len(xs) == 1
        if not x_uniform:
            violations.append("x 列数不足")
        gaps = []

    # 非等间距模式的安全阀：以「全线真实相邻支承间距」为准
    spacing_min = min(gaps) if gaps else 0.0
    spacing_max = max(gaps) if gaps else 0.0
    spacing_ratio = (spacing_max / spacing_min
                     if spacing_min > 1e-9 else 1.0)
    if allow_variable_spacing and gaps:
        if min_spacing is not None and spacing_min + tol < min_spacing:
            violations.append(
                "相邻支承间距 {:.3f} 小于最小间距 {:.3f}".format(
                    spacing_min, min_spacing))
        if (gap_ratio_max is not None
                and spacing_ratio > float(gap_ratio_max) + 1e-6):
            violations.append(
                "相邻支承间距比 {:.2f} 超过上限 {:.2f}".format(
                    spacing_ratio, float(gap_ratio_max)))
        if max_gap is not None and spacing_max > float(max_gap) + tol:
            violations.append(
                "最大悬臂跨 {:.3f} m 超过上限 {:.3f} m".format(
                    spacing_max, float(max_gap)))

    # --- 不落禁区 / 不越界 ---
    forbidden = [(x, y) for x, y in genes if grid.is_world_forbidden(x, y)]
    no_forbidden = not forbidden
    if forbidden:
        violations.append("{} 个墩位落在禁区 / 越界，例如 {}".format(
            len(forbidden),
            tuple(round(v, 3) for v in forbidden[0])))

    # --- 临时墩避让永久墩：欧氏距离 >= min_spacing（恰好等于阈值判可行）---
    no_permanent_conflict = True
    if permanents and min_spacing is not None:
        conflict = []
        for x, y in genes:
            for px, py in permanents:
                dist = math.hypot(x - px, y - py)
                if dist + tol < min_spacing:
                    conflict.append((x, y, px, py, dist))
                    break
        if conflict:
            no_permanent_conflict = False
            worst = min(conflict, key=lambda c: c[4])
            violations.append(
                "{} 个临时墩与永久墩距离小于最小间距 {:.3f}，例如临时墩 "
                "({:.3f}, {:.3f}) 距永久墩 ({:.3f}, {:.3f}) 仅 {:.3f} m".format(
                    len(conflict), min_spacing,
                    worst[0], worst[1], worst[2], worst[3], worst[4]))

    return {
        "valid": not violations,
        "y_symmetric": y_symmetric,
        "x_uniform": x_uniform,
        "no_forbidden": no_forbidden,
        "no_permanent_conflict": no_permanent_conflict,
        "spacing_min": spacing_min,
        "spacing_max": spacing_max,
        "spacing_ratio": spacing_ratio,
        "violations": violations,
    }


class GeneticSolver:
    """多目标遗传算法求解器（NSGA-II 风格，外部评价驱动）。

    参数 ``ga`` 常用键：
    - ``pop_size`` 种群规模（默认 16）；``max_gen`` 最大代数；``elite`` 精英数
      （≥2 时力学最优与支墩最少各留 1，其余按拥挤度补齐）；
    - ``pc`` 交叉概率；``pm`` 变异概率（每类变异独立以此概率触发）；
    - ``p_count`` 变异中“改变墩个数（x 列数 ±1）”所占比例，默认 0.25；
    - ``n_min`` / ``n_max`` x 方向列数上下限（个数基因的取值范围）；
    - ``sigma_y`` y 变异步长（m）；``sigma_x`` x 变异步长（m）；
    - ``spacing_tol`` 临时墩间距差容许值（m，默认 2.0）：有永久墩的
      锚点模式下，全线相邻支承间距极差不超过该值；无满足方案时自动
      放宽为极差最小的方案并在 ``column_hint`` 提示；
    - ``seed`` 随机种子；``min_spacing`` 最小墩间距（m）；
    - ``y_amp`` 固定的横向幅值（m）。传入后初始种群、修复、交叉、变异
      全程保持 y = ±y_amp（与 GridModel.combination_candidate_points 一致）；
      不传时保留旧行为：在场地允许范围内随机采样并变异 a。
    - ``layout_mode`` 布置模式：``uniform``（默认，等间距，现状行为不变）/
      ``variable``（非等间距，双层编码 ``counts + ratios``）；
    - 非等间距专用参数：``gap_ratio_max``（最大/最小支承间距比上限，默认 3.0）、
      ``max_gap``（绝对最大悬臂跨上限 m，默认 60）、``dirichlet_alpha``
      （初始间距偏离等分的程度，默认 8）、``skew_sigma``（间距变异幅度，默认 0.15）。
      切到非等间距时 ``spacing_tol`` 不再用于结构池过滤与硬校验，降级为提示值。
    """

    def __init__(self, grid, ga=None, fitness_config=None,
                 permanent_piers=None):
        self.grid = grid
        self.ga = dict(ga or {})
        self.cfg = fitness_config or default_fitness_config()

        self.pop_size = max(2, int(self.ga.get("pop_size", 16)))
        self.max_gen = max(1, int(self.ga.get("max_gen", 200)))
        self.elite = max(0, min(int(self.ga.get("elite", 2)), self.pop_size - 1))
        self.pc = min(1.0, max(0.0, float(self.ga.get("pc", 0.8))))
        self.pm = min(1.0, max(0.0, float(self.ga.get("pm", 0.2))))
        self.p_count = min(1.0, max(0.0, float(self.ga.get("p_count", 0.25))))

        soft = self.cfg.get("soft", {})
        self.min_spacing = float(self.ga.get(
            "min_spacing", soft.get("min_spacing", 10.0)))
        self.n_min = max(1, int(self.ga.get("n_min", 3)))
        self.n_max = max(self.n_min, int(self.ga.get("n_max", 8)))
        self.sigma_y = max(0.0, float(self.ga.get("sigma_y", 3.0)))
        self.sigma_x = max(0.0, float(self.ga.get("sigma_x", 3.0)))
        self.seed = self.ga.get("seed", None)
        self.rng = random.Random(self.seed)

        # 场地可用范围（内缩半格，与 combination_candidate_points 一致）
        margin = grid.grid_size * 0.5
        self.x_lo = grid.x0 + margin
        self.x_hi = grid.x0 + grid.width - margin
        y_lo = grid.y0 + margin
        y_hi = grid.y0 + grid.height - margin
        self.a_min = self.min_spacing / 2.0
        self.a_max = min(-y_lo, y_hi)

        if self.a_max < self.a_min - EPS:
            raise ValueError(
                "场地未横跨 y=0 或横向过窄，无法生成关于 y=0 对称的双排支墩："
                "可用幅值上限 {:.3f} < 下限 {:.3f}".format(self.a_max, self.a_min))

        # 固定 Y 幅值：与“生成候选点位”共用同一输入框的值
        y_amp = self.ga.get("y_amp", None)
        self.fixed_yamp = y_amp is not None
        self.y_amp = abs(float(y_amp)) if self.fixed_yamp else None
        if self.fixed_yamp:
            if self.y_amp < self.a_min - EPS or self.y_amp > self.a_max + EPS:
                raise ValueError(
                    "输入支墩 Y 幅值 {:.2f} m 超出场地允许范围 "
                    "[{:.2f}, {:.2f}] m，请调整输入值或框选区域".format(
                        self.y_amp, self.a_min, self.a_max))

        # 永久墩（外部注入固定点，不参与个体编码）：默认取 grid.permanent_piers。
        # FP-B-05-02：临时墩须与任一永久墩保持不小于 min_spacing 的欧氏距离。
        if permanent_piers is None:
            permanent_piers = getattr(grid, "permanent_piers", [])
        self.permanent_piers = _normalize_permanent_piers(permanent_piers)
        self.permanent_violations = permanent_pier_violations(
            grid, self.permanent_piers)
        self.permanent_piers_valid = not self.permanent_violations

        # 布置模式与双层编码参数（等分模式保持全部默认行为不变）
        self.layout_mode = normalize_layout_mode(self.ga.get("layout_mode"))
        self.variable_spacing = self.layout_mode == LAYOUT_VARIABLE
        self.gap_ratio_max = max(1.0, float(self.ga.get(
            "gap_ratio_max", DEFAULT_GAP_RATIO_MAX)))
        self.max_gap = max(self.min_spacing, float(self.ga.get(
            "max_gap", DEFAULT_MAX_GAP)))
        self.dirichlet_alpha = max(0.1, float(self.ga.get(
            "dirichlet_alpha", DEFAULT_DIRICHLET_ALPHA)))
        self.skew_sigma = min(1.0, max(0.0, float(self.ga.get(
            "skew_sigma", DEFAULT_SKEW_SIGMA))))
        # 近似结构差异阈值：子代与已有个体的布局综合差异小于该值时重抽样
        # 替换；<= 0 表示关闭近似抑制。两模式距离量纲不同，默认值按模式
        # 区分（等间距 2.0，非等间距 0.2）；显式传入值始终优先。
        default_gap = (DEFAULT_SIMILARITY_GAP_VARIABLE
                       if self.variable_spacing
                       else DEFAULT_SIMILARITY_GAP_UNIFORM)
        self.similarity_gap = max(0.0, float(self.ga.get(
            "similarity_gap", default_gap)))

        # 永久墩 x 列作为固定锚点：每段按整数等分向两侧延拓临时墩。
        self.permanent_x_cols = (anchor_x_columns(self.permanent_piers)
                                 if self.permanent_piers_valid else [])
        self.anchor_xs = (anchor_bounds(self.x_lo, self.x_hi,
                                        self.permanent_x_cols)
                          if self.permanent_x_cols else None)
        if self.anchor_xs is None and self.variable_spacing:
            # 无永久墩标定：把整段场地可用域作为单一锚点段，复用同一套
            # counts + ratios 编码（界面已提示并由用户确认是否继续）。
            self.anchor_xs = [self.x_lo, self.x_hi]
        # 「临时墩间距差容许值」（m）：等分模式为全线相邻支承间距极差上限；
        # 非等间距模式仅作界面提示值，不参与结构池过滤与硬校验。
        self.spacing_tol = max(0.0, float(self.ga.get("spacing_tol", 2.0)))
        # 段基因可行池（锚点模式）：段级可行表 + 全部合法 counts 向量
        self.segment_table = None
        self.feasible_allocations = []
        self.spacing_tol_relaxed = False
        self.wide_empty_relaxed = False   # 被迫存在空段（已提示）
        self._pool_key = None
        self._pool_meta = {}
        self._has_alt_cache = []
        self._has_alt_key = None
        self._var_positions = []
        self._var_positions_key = None
        self._var_placement_cache = {}
        self.anchor_allocations = []
        self.best_allocation = None
        self.structure_count = 0
        self.scan_count = 0
        self.enum_only = 0
        self.pool_hint = ""
        self.diversity_hint = ""

        # 永久墩避让后的可用 x 区间（无永久墩时的主采样域）
        self.available_x = self._available_x_intervals(
            self.y_amp if self.fixed_yamp else (self.a_min + self.a_max) / 2.0)
        self._main_segment = (max(self.available_x, key=lambda s: s[1] - s[0])
                              if self.available_x else None)

        if self.anchor_xs is not None:
            # 混合可行池：扫描法为主 + 全枚举补充（宽段不空优先于间距容许值）
            pool = self._segment_pool()
            if not pool:
                if self.variable_spacing:
                    raise ValueError(
                        "不存在可行的非等间距临时墩布置：请检查禁布区、"
                        "永久墩避让与间距约束（最小间距 {:.2f} m、最大悬臂跨 "
                        "{:.2f} m、最大/最小间距比 {:.2f}、列数 {}~{}）".format(
                            self.min_spacing, self.max_gap,
                            self.gap_ratio_max, self.n_min, self.n_max))
                raise ValueError(
                    "有效区域不足：扣除永久墩避让范围（最小间距 {:.2f} m）后，"
                    "无法容纳任何临时墩列".format(self.min_spacing))
            self.anchor_allocations = list(pool)
            self.best_allocation = self.anchor_allocations[0]
            self.wide_empty_relaxed = bool(
                self._pool_meta.get("wide_empty_relaxed"))
            self.structure_count = len(pool)
            self.scan_count = int(self._pool_meta.get("scan_count", 0))
            self.enum_only = int(self._pool_meta.get("enum_only", 0))
            self._feasible_n = sorted({c["total"] for c in pool})
            self.effective_n_min = min(self._feasible_n)
            self.effective_n_max = max(self._feasible_n)
            adjusted = bool(self._pool_meta.get("adjusted")
                            or self.effective_n_min < self.n_min)
            self.n_min_adjusted = adjusted
        else:
            # 可行列数按主可用段决定；有效区域不足时自动降列（允许低于 n_min）
            self._feasible_n = self._feasible_n_for(self._main_segment)
            if not self._feasible_n:
                raise ValueError(
                    "有效区域不足：扣除永久墩避让范围（最小间距 {:.2f} m）后，"
                    "无法容纳任何临时墩列".format(self.min_spacing))
            self.effective_n_min = min(self._feasible_n)
            self.effective_n_max = max(self._feasible_n)
            self.n_min_adjusted = self.effective_n_min < self.n_min

        self.column_hint = ""
        if self.n_min_adjusted:
            self.column_hint = (
                "有效区域不足：因永久墩避让与最小间距 {:.2f} m 限制，"
                "最少列数由 {} 自动降为 {}（最多 {} 列）".format(
                    self.min_spacing, self.n_min,
                    self.effective_n_min, self.effective_n_max))
        if self.anchor_xs is not None and self.spacing_tol_relaxed:
            note = (
                "相邻支承间距极差容许值 {:.2f} m 无可行解，已自动放宽并取"
                "极差最小的方案（保证可布墩区段均有临时墩）".format(
                    self.spacing_tol))
            self.column_hint = (self.column_hint + "；" + note
                                if self.column_hint else note)
        if self.anchor_xs is not None and self.wide_empty_relaxed:
            segs = self._pool_meta.get("empty_segments", [])
            names = "、".join("第 {} 段".format(i + 1) for i in segs) or "部分区段"
            note = (
                "{}受列数上限、段宽、禁区或永久墩避让限制无法布设临时墩，"
                "已放宽为该段不布墩".format(names))
            self.column_hint = (self.column_hint + "；" + note
                                if self.column_hint else note)
        # 所有自动降级统一汇总为 pool_warnings，供弹窗确认与推荐结果警示透传
        self.pool_warnings = [
            part for part in self.column_hint.split("；") if part]
        if self.anchor_xs is not None:
            pool_tail = ("注意：约束已自动放宽，详见警示"
                         if self.pool_warnings else
                         "每个可布墩区段均有临时墩")
            self.pool_hint = (
                "可行布墩结构 {} 种（分段等距主选 {} 种 + 全枚举补充 {} 种，"
                "{}）".format(
                    self.structure_count, self.scan_count, self.enum_only,
                    pool_tail))
            if self.structure_count < self.pop_size:
                self.diversity_hint = (
                    "可行结构少于种群规模 {}，相同布局仅提交一次 MIDAS 计算；"
                    "可适当放宽「临时墩间距差容许值」增加结构多样性".format(
                        self.pop_size))
            elif self.structure_count <= 5:
                self.diversity_hint = (
                    "当前仅 {} 种可行结构，多样性受限；可适当放宽"
                    "「临时墩间距差容许值」".format(self.structure_count))
        self.repair_failures = 0

        self.pop = []
        self.gen = 0
        self.best_history = []          # 每代力学最优适应度
        self.front_history = []         # 每代 Pareto 前沿档案
        self.archive = []               # 跨代非支配档案（Pareto archive）
        self.archive_max = max(50, 2 * self.pop_size)
        self._case_to_index = {}        # case_id -> 种群下标
        self._duplicate_alias = {}      # 别名 case_id -> 主 case_id（相同布局）

        self.init_population()

    # ---------------- 段基因 / 段级可行池（锚点模式） ----------------
    def _segment_pool(self, a=None):
        """返回锚点模式的段级可行池（按幅值缓存，a 变化时才重建）。

        池中每个候选是一组 ``counts`` 段基因向量，已由段级可行表保证
        禁区、永久墩欧氏距离、最小间距与间距差容许值全部满足。
        """
        if self.anchor_xs is None:
            return []
        a = (self.y_amp if self.fixed_yamp else
             (float(a) if a is not None else (self.a_min + self.a_max) / 2.0))
        key = round(a, 6)
        if self._pool_key != key:
            self._var_placement_cache = {}
            if self.variable_spacing:
                # 非等间距：段可行表按真实可布采样点做链式 DP，避免等分点
                # 被禁区挡住就把整段误判为只能置空。
                positions = variable_segment_positions(
                    self.grid, self.anchor_xs, a, self.min_spacing,
                    self.permanent_piers)
                self._var_positions = positions
                self._var_positions_key = key
                self.segment_table = variable_segment_table(
                    self.grid, self.anchor_xs, a, self.min_spacing,
                    self.max_gap, self.permanent_piers,
                    positions=positions)

                def count_filter(counts):
                    # 等分骨架在固定段内同时最小化 max gap、最大化 min gap，
                    # 若等分骨架都违反 gap 三项，则任意非等分比例必然违反；
                    # 因此可先用等分骨架安全过滤 counts 结构池。
                    xs_eq = anchor_candidate_xs(self.anchor_xs, counts)
                    st = gap_stats(xs_eq, self.anchor_xs)
                    return (st["min"] + 1e-4 >= self.min_spacing
                            and st["max"] <= self.max_gap + 1e-4
                            and st["ratio"] <= self.gap_ratio_max + 1e-6)
            else:
                self._var_positions = []
                self._var_positions_key = None
                self.segment_table = anchor_segment_table(
                    self.grid, self.anchor_xs, a, self.min_spacing,
                    self.permanent_piers)
                count_filter = None
            pool, meta = anchor_feasible_allocations(
                self.anchor_xs, self.segment_table, self.n_min, self.n_max,
                # 非等间距模式不按「间距差容许值」压窄结构池，否则 ratios
                # 会被等分约束重新压回 11 种骨架，失去打开搜索空间的意义。
                spacing_tol=(None if self.variable_spacing
                             else self.spacing_tol),
                max_candidates=200,
                count_filter=count_filter)
            self.feasible_allocations = pool
            self.spacing_tol_relaxed = bool(meta.get("tol_relaxed"))
            self.wide_empty_relaxed = bool(meta.get("wide_empty_relaxed"))
            self.structure_count = len(pool)
            self.scan_count = int(meta.get("scan_count", 0))
            self.enum_only = int(meta.get("enum_only", 0))
            self._pool_meta = meta
            self._pool_key = key
        return self.feasible_allocations

    def _segment_has_alt(self):
        """各段是否存在可行的 ``k >= 2``（该段能否布设临时墩）。"""
        if self.anchor_xs is None or not self.segment_table:
            return []
        if self._has_alt_key != self._pool_key:
            self._has_alt_cache = segment_has_alt(self.segment_table)
            self._has_alt_key = self._pool_key
        return self._has_alt_cache

    def _exploration_prob(self):
        """全局重采样（强探索）概率：随代数从 0.20 线性退火到 0.05。"""
        ratio = min(1.0, float(self.gen) / max(1, self.max_gen))
        return 0.20 - 0.15 * ratio

    def _counts_of(self, ind):
        """由个体 xs 无损反推段基因 ``counts``。"""
        if self.anchor_xs is None:
            return None
        return decode_anchor_counts(ind.xs, self.anchor_xs)

    def _is_valid_counts(self, counts, xs=None):
        """段级可行表 + 总列数范围 + 宽段不空 + 间距约束是否均满足。

        等分模式沿用「全线相邻支承间距极差 ≤ spacing_tol」；非等间距模式
        改用真实 ``xs`` 的全线间距统计：最小间距、最大悬臂跨与间距比三项
        安全阀。未给 ``xs`` 时按该 counts 的等分坐标作骨架预筛。
        """
        if self.anchor_xs is None or self.segment_table is None:
            return False
        if len(counts) != len(self.segment_table):
            return False
        for i, k in enumerate(counts):
            if not self.segment_table[i].get(int(k), False):
                return False
        total = sum(int(k) - 1 for k in counts)
        if not (min(self.n_min, self.effective_n_min) <= total <= self.n_max):
            return False
        if not self.wide_empty_relaxed:
            # 可布墩的区段不得置空：只有几何 / 禁区 / 列数上限确实放不下时才放宽
            has_alt = self._segment_has_alt()
            for i, k in enumerate(counts):
                if int(k) <= 1 and i < len(has_alt) and has_alt[i]:
                    return False
        if self.spacing_tol_relaxed and not self.variable_spacing:
            # 容许值本身无可行解：已放宽为「取极差最小的方案」，不再拦极差
            return True
        if xs is None:
            xs = anchor_candidate_xs(self.anchor_xs, counts)
        if self.variable_spacing:
            stat = gap_stats(xs, self.anchor_xs)
            return (stat["min"] + 1e-4 >= self.min_spacing
                    and stat["max"] <= self.max_gap + 1e-4
                    and stat["ratio"] <= self.gap_ratio_max + 1e-6)
        spread = support_spacing_stats(xs, self.anchor_xs)["spread"]
        return spread <= self.spacing_tol + 1e-4

    def _apply_counts(self, ind, counts):
        """把段基因 ``counts`` 写回个体（非法时返回 False）。"""
        counts = tuple(int(k) for k in counts)
        if not self._is_valid_counts(counts):
            return False
        if self.variable_spacing:
            return self._assign_counts(ind, counts)
        ind._set_xs(anchor_candidate_xs(self.anchor_xs, counts))
        return True

    def _nearest_feasible_counts(self, counts, pool=None):
        """把 ``counts`` 修正为可行向量。

        优先「保持其余段不变、只改一段到最近的可行 k」（Hamming 距离
        最小）；单段无可修时在可行池中找 Hamming 距离最小者。
        """
        counts = tuple(int(k) for k in counts)
        if self._is_valid_counts(counts):
            return counts
        nseg = len(counts)
        best = None
        for i in range(nseg):
            row = self.segment_table[i]
            for k, ok in sorted(row.items()):
                if not ok:
                    continue
                cand = counts[:i] + (int(k),) + counts[i + 1:]
                if not self._is_valid_counts(cand):
                    continue
                key = (abs(int(k) - counts[i]), i)
                if best is None or key < best[0]:
                    best = (key, cand)
        if best is not None:
            return best[1]
        pool = self.feasible_allocations if pool is None else pool
        best = None
        for cand in pool:
            c = cand["counts"]
            if len(c) != nseg:
                continue
            key = (sum(1 for x, y in zip(counts, c) if x != y),
                   sum(abs(x - y) for x, y in zip(counts, c)))
            if best is None or key < best[0]:
                best = (key, c)
        return best[1] if best else None

    def _ratios_of(self, ind):
        """读取个体的间距层基因；缺失或长度不匹配时由 xs 无损反推。"""
        if self.anchor_xs is None:
            return None
        counts = self._counts_of(ind)
        if (ind.ratios is not None and len(ind.ratios) == len(counts)
                and all(len(ind.ratios[i]) == counts[i]
                        for i in range(len(counts)))):
            return ind.ratios
        return spacing_ratios_from_xs(ind.xs, self.anchor_xs)

    def _fit_ratios(self, ratios, counts):
        """把间距层基因适配到新的段等分数并逐段做合法性投影。

        长度变化（结构层 k±1 / 交叉）时用 CDF 分位插值保持父本疏密形态，
        再由 :func:`normalize_ratios` 保证 ``Σr=1`` 与三项间距约束。
        """
        counts = tuple(int(k) for k in counts)
        out = []
        for i, k in enumerate(counts):
            r = ratios[i] if (ratios is not None and i < len(ratios)) else None
            if r is not None and len(r) == k:
                seg = tuple(float(v) for v in r)
            elif r is not None:
                seg = cdf_child_ratios(r, r, k, 0.5)
            else:
                seg = tuple(1.0 / k for _ in range(k))
            w = self.anchor_xs[i + 1] - self.anchor_xs[i]
            out.append(normalize_ratios(seg, k, w, self.min_spacing,
                                        self.gap_ratio_max, self.max_gap))
        return tuple(out)

    def _shrink_ratios(self, ratios, factor=0.85):
        """全线整体向等分收缩（修复时消除间距比 / 悬臂跨越界）。"""
        out = []
        for i, r in enumerate(ratios):
            k = len(r)
            u = 1.0 / k
            seg = tuple(u + (v - u) * factor for v in r)
            w = self.anchor_xs[i + 1] - self.anchor_xs[i]
            out.append(normalize_ratios(seg, k, w, self.min_spacing,
                                        self.gap_ratio_max, self.max_gap))
        return tuple(out)

    def _assign_counts(self, ind, counts, pool=None, ratios=None):
        """把段基因写回个体：先按段级可行表修正，再落到 xs（失败返回 False）。

        非等间距模式同步写回间距层 ``ratios``，避免子代出现「xs 已变、
        ratios 仍是父本长度」的基因错位。
        """
        fixed = self._nearest_feasible_counts(
            tuple(int(k) for k in counts), pool=pool)
        if fixed is None:
            return False
        if not self.variable_spacing:
            ind._set_xs(anchor_candidate_xs(self.anchor_xs, fixed))
            return True
        fitted = self._fit_ratios(
            self._ratios_of(ind) if ratios is None else ratios, fixed)
        ind._set_xs(anchor_candidate_xs_from_ratios(
            self.anchor_xs, fixed, fitted))
        ind._set_ratios(fitted)
        return True

    def _layout_check(self, ind):
        """按当前布置模式校验个体硬约束（等分模式行为完全不变）。"""
        variable = self.variable_spacing
        return check_layout(
            ind.genes, self.grid, self.min_spacing,
            permanent_piers=self.permanent_piers,
            allow_variable_spacing=variable,
            gap_ratio_max=self.gap_ratio_max if variable else None,
            max_gap=self.max_gap if variable else None)

    # ---------------- 初始化 ----------------
    def _available_x_intervals(self, a):
        """按当前幅值 a 计算可用 x 区间（剔除永久墩避让投影）。"""
        bands = permanent_forbidden_x_bands(
            (-float(a), float(a)), self.min_spacing, self.permanent_piers)
        return available_x_intervals(self.x_lo, self.x_hi, bands)

    def _main_x_segment(self, a):
        """取最宽的可用连续区间作为主采样段。"""
        avail = self._available_x_intervals(a)
        return max(avail, key=lambda s: s[1] - s[0]) if avail else None

    def _feasible_n_for(self, segment):
        """按可用段宽度给出可行列数；仅当区域不足容下 n_min 时才自动降列。"""
        if not segment:
            return []
        lo, hi = segment
        n_cap = max(1, int(math.floor((hi - lo) / self.min_spacing + 1e-9)) + 1)
        start = self.n_min if n_cap >= self.n_min else 1
        return list(range(start, min(self.n_max, n_cap) + 1))

    def _allocations_for_n(self, n=None, pool=None):
        """按目标列数筛选锚点分配候选（无精确匹配时取最接近者）。"""
        if pool is None:
            pool = self.anchor_allocations
        if n is None:
            return list(pool)
        n = int(n)
        exact = [c for c in pool if c["total"] == n]
        if exact:
            return exact
        return sorted(pool, key=lambda c: abs(c["total"] - n))[:1]

    # ---------------- 布局结构签名与相似度 ----------------
    def _struct_key(self, ind):
        """布局的「结构签名」。

        锚点模式取段基因 ``counts``（等分结构相同即视为同一类方案）；
        无永久墩时退回坐标签名。
        """
        counts = self._counts_of(ind)
        if counts is None:
            return ("xs",) + tuple(ind.signature()[1:])
        return ("cnt",) + tuple(counts)

    @staticmethod
    def _struct_distance(k1, k2):
        """两个结构签名的差异度（锚点模式为各段等分数差的绝对值之和）。

        0 表示完全相同；1 表示仅相差一个等分（近似方案）；≥2 表示明显不同。
        """
        if k1[0] != k2[0]:
            return float("inf")
        if k1[0] == "cnt":
            if len(k1) != len(k2):
                return float("inf")
            return float(sum(abs(a - b) for a, b in zip(k1[1:], k2[1:])))
        return 0.0 if k1 == k2 else float("inf")

    def _has_diverse_pool(self, gap=2):
        """可行池内是否存在差异明显的组合（差异度 ≥ gap）。"""
        pool = self.anchor_allocations
        for i in range(len(pool)):
            for j in range(i + 1, len(pool)):
                d = self._struct_distance(
                    ("cnt",) + tuple(pool[i]["counts"]),
                    ("cnt",) + tuple(pool[j]["counts"]))
                if d >= gap:
                    return True
        return False

    def _least_used_allocation(self, pool, use_counter=None):
        """池候选被用尽时，取使用次数最少的一组（并列时随机），使重复均摊。"""
        if not pool:
            return None
        if not use_counter:
            return self.rng.choice(pool)
        best = min(use_counter.get(tuple(c["counts"]), 0) for c in pool)
        tied = [c for c in pool
                if use_counter.get(tuple(c["counts"]), 0) == best]
        return self.rng.choice(tied)

    def _sample_allocation(self, n=None, exclude=None, used_structs=None,
                           use_counter=None, gap=2, pool=None):
        """按列数分层抽取段级可行池候选（扫描法主选 + 全枚举补充）。

        - ``exclude``：已使用的 counts 集合（精确去重）；
        - ``used_structs``：已使用的结构签名列表；存在差异度 ≥ ``gap``
          的候选时优先在这些候选中分层抽样，尽量避免生成近似方案；
        - 优先 0.6 概率从扫描法主选子集取样，主选子集已被排除时自动回退
          到全枚举补充子集，兼顾均匀性与结构多样性；
        - 候选被用尽时按使用次数最少轮转，使重复均匀分布而不是集中到
          某一个方案上。
        """
        if pool is None:
            pool = self.anchor_allocations
        if not pool:
            return None
        all_remaining = [c for c in pool
                         if tuple(c["counts"]) not in (exclude or ())]
        if not all_remaining:
            # 池候选已全部用完：按使用次数最少轮转补足
            return self._least_used_allocation(pool, use_counter)
        scan_remaining = [c for c in all_remaining if c.get("scan")]
        remaining = (scan_remaining
                     if scan_remaining and self.rng.random() < 0.6
                     else all_remaining)
        if used_structs:
            diverse = []
            for cand in remaining:
                key = ("cnt",) + tuple(cand["counts"])
                if all(self._struct_distance(key, s) >= gap
                       for s in used_structs):
                    diverse.append(cand)
            # 软偏好：多数时候挑差异明显的结构，保留少量概率覆盖全集，
            # 避免某些可行候选被系统性跳过。
            if diverse and self.rng.random() < 0.8:
                remaining = diverse
            elif remaining is scan_remaining:
                # 主选子集内无差异候选时，允许全枚举补充提供新结构
                remaining = all_remaining
        if n is not None:
            return self.rng.choice(self._allocations_for_n(n, remaining))
        totals = sorted({c["total"] for c in remaining})
        target = self.rng.choice(totals)
        layer = [c for c in remaining if c["total"] == target]
        return self.rng.choice(layer) if layer else self.rng.choice(remaining)

    def _sample_xs(self, n=None, a=None, segment=None, exclude=None,
                   used_structs=None, use_counter=None):
        """采样临时墩 x 序列。

        有永久墩时按锚点分段等分分配，并按列数分层从段级可行池取样；
        无永久墩时沿用单段等间距随机采样。
        """
        if self.anchor_xs is not None:
            cand = self._sample_allocation(n, exclude=exclude,
                                           used_structs=used_structs,
                                           use_counter=use_counter)
            counts = cand["counts"]
            if self.variable_spacing:
                return anchor_candidate_xs_from_ratios(
                    self.anchor_xs, counts, self._sample_ratios(counts))
            return anchor_candidate_xs(self.anchor_xs, counts)
        if segment is None:
            a = self.y_amp if self.fixed_yamp else a
            if a is None:
                a = self.rng.uniform(self.a_min, self.a_max)
            segment = self._main_x_segment(a) or self._main_segment
        if segment is None:
            raise ValueError("有效区域不足：没有可用于布置临时墩的 x 区间")
        lo, hi = segment
        n_cap = max(1, int(math.floor((hi - lo) / self.min_spacing + 1e-9)) + 1)
        n = min(n or self.rng.choice(self._feasible_n), n_cap, self.n_max)
        n = max(1, n)
        if n == 1:
            return [self.rng.uniform(lo, hi)]
        max_step = (hi - lo) / (n - 1)
        step = min(max(self.min_spacing, max_step * self.rng.uniform(0.35, 1.0)),
                   max_step)
        x_start = self.rng.uniform(lo, max(lo, hi - (n - 1) * step))
        return [x_start + k * step for k in range(n)]

    def _sample_ratios(self, counts):
        """Dirichlet(α) 初始化间距层，并逐段投影到合法域。"""
        out = []
        for i, k in enumerate(counts):
            k = max(1, int(k))
            w = self.anchor_xs[i + 1] - self.anchor_xs[i]
            raw = [self.rng.gammavariate(self.dirichlet_alpha, 1.0)
                   for _ in range(k)]
            out.append(normalize_ratios(raw, k, w, self.min_spacing,
                                        self.gap_ratio_max, self.max_gap))
        return tuple(out)

    def _raw_individual(self, a=None, segment=None, exclude=None,
                        used_structs=None, use_counter=None):
        a = (self.y_amp if self.fixed_yamp
             else (a if a is not None else self.rng.uniform(self.a_min, self.a_max)))
        xs = self._sample_xs(a=a, segment=segment, exclude=exclude,
                            used_structs=used_structs,
                            use_counter=use_counter)
        ratios = (spacing_ratios_from_xs(xs, self.anchor_xs)
                  if self.variable_spacing and self.anchor_xs is not None
                  else None)
        return Individual(xs, a, ratios=ratios)

    def _no_forbidden(self, genes):
        return all(not self.grid.is_world_forbidden(x, y) for x, y in genes)

    def _clearance_ok(self, genes):
        """任意临时墩与任一永久墩的欧氏距离是否均 >= min_spacing。"""
        if not self.permanent_piers:
            return True
        for x, y in genes:
            for px, py in self.permanent_piers:
                if math.hypot(x - px, y - py) + 1e-4 < self.min_spacing:
                    return False
        return True

    def _repair_anchor(self, ind, max_try=200):
        """锚点模式修复：把个体映射到段级可行表内的合法 counts 向量。

        - 由 ``xs`` 无损反推 counts，再用 :meth:`_nearest_feasible_counts`
          修正（优先「只改一段」的最小改动，保留其余段的父代布局）；
        - 不再使用会破坏分段等距结构的「剔除端列」兜底，也不无条件
          回落到最优分配；确实无法修复时返回 False，由调用方回退父本。
        """
        a = (self.y_amp if self.fixed_yamp
             else min(max(ind.a, self.a_min), self.a_max))
        ind._set_a(a)
        pool = self._segment_pool(a=a)
        if not pool:
            return False
        # 已在可行域内（含相位微移产生的段内平移，且宽段不空）则原样保留
        layout = self._layout_check(ind)
        counts = self._counts_of(ind)
        if layout["valid"] and self._is_valid_counts(counts):
            return True
        counts = self._counts_of(ind)
        fixed = self._nearest_feasible_counts(counts, pool=pool)
        if fixed is None:
            return False
        ind._set_xs(anchor_candidate_xs(self.anchor_xs, fixed))
        return self._no_forbidden(ind.genes) and self._clearance_ok(ind.genes)

    def _variable_search_xs(self, counts, a):
        """按 counts 在真实可布点中搜索一组满足间距安全阀的非等分 xs。

        以全线共同缺口区间 ``[L, U]`` 做链式 DP：等分骨架给出安全边界
        （min 间距 / max 跨 / 间距比），这里再在可布采样点中寻找满足
        ``L ≤ 相邻缺口 ≤ U`` 的任意非等分布置，因此不会被禁区挡住等分点
        所误导。结果按 ``(a, counts)`` 缓存。返回 xs 列表或 ``None``。
        """
        key = (round(float(a), 6), tuple(int(k) for k in counts))
        cache = self._var_placement_cache
        if key in cache:
            return cache[key]
        result = None
        positions = self._var_positions
        nseg = len(counts)
        if positions and len(positions) == nseg:
            widths = [float(hi) - float(lo) for lo, hi in
                      zip(self.anchor_xs, self.anchor_xs[1:])]
            active = []
            for i, k in enumerate(counts):
                kk = int(k)
                if kk >= 2:
                    active.append(widths[i] / kk)
                elif 0 < i < nseg - 1:
                    active.append(widths[i])
            if active:
                m_all = min(active)
                M_all = max(active)
                low_l = max(self.min_spacing,
                            M_all / self.gap_ratio_max)
                high_l = min(m_all, self.max_gap)
                if low_l <= high_l + 1e-7:
                    n_try = 15
                    if high_l - low_l <= 1e-9:
                        l_values = [high_l]
                    else:
                        l_values = [
                            high_l - (high_l - low_l) * j / (n_try - 1)
                            for j in range(n_try)]
                    for low_gap in l_values:
                        high_gap = min(self.max_gap,
                                       self.gap_ratio_max * low_gap)
                        if high_gap + 1e-9 < low_gap:
                            continue
                        xs = []
                        ok = True
                        for i, k in enumerate(counts):
                            kk = int(k)
                            lo = float(self.anchor_xs[i])
                            hi = float(self.anchor_xs[i + 1])
                            left_bound = i > 0
                            right_bound = i < nseg - 1
                            if kk <= 1:
                                if left_bound and right_bound:
                                    w = hi - lo
                                    if not (low_gap - 1e-6 <= w
                                            <= high_gap + 1e-6):
                                        ok = False
                                        break
                                continue
                            path = find_gap_chain(
                                positions[i], lo, hi, kk,
                                low_gap, high_gap,
                                left_bound=left_bound,
                                right_bound=right_bound)
                            if path is None:
                                ok = False
                                break
                            xs.extend(path)
                        if ok:
                            result = xs
                            break
        cache[key] = result
        return result

    def _repair_variable(self, ind):
        """非等间距模式修复：先保留父本非等分比例，再搜索可布非等分布置。

        1. 用父本比例尝试投影/收缩，满足 gap 三项且无禁区/避让冲突即接受；
        2. 若父本比例不可用，改随机重采样比例（不再一味向等分收缩）；
        3. 最后按固定 counts 在真实可布采样点中做确定性非等分布置搜索，
           仍不可行再改用可行池内的其他结构。返回 False 绝不交付非法个体。
        """
        a = (self.y_amp if self.fixed_yamp
             else min(max(ind.a, self.a_min), self.a_max))
        ind._set_a(a)
        pool = self._segment_pool(a=a)
        if not pool:
            return False
        counts = self._counts_of(ind)
        fixed = self._nearest_feasible_counts(counts, pool=pool)
        if fixed is None:
            return False
        ratios = self._fit_ratios(self._ratios_of(ind), fixed)
        for _ in range(12):
            xs = anchor_candidate_xs_from_ratios(
                self.anchor_xs, fixed, ratios)
            stat = gap_stats(xs, self.anchor_xs)
            if (stat["min"] + 1e-4 >= self.min_spacing
                    and stat["max"] <= self.max_gap + 1e-4
                    and stat["ratio"] <= self.gap_ratio_max + 1e-6):
                ind._set_xs(xs)
                ind._set_ratios(ratios)
                if self._no_forbidden(ind.genes) and self._clearance_ok(ind.genes):
                    return True
                # gap 已合法、仅位置被禁区/永久墩挡住：继续向等分收缩无用，
                # 改随机比例重采样，之后再做确定性非等分点搜索。
                break
            ratios = self._shrink_ratios(ratios)
        for _ in range(12):
            ratios = self._fit_ratios(
                self._sample_ratios(fixed), fixed)
            xs = anchor_candidate_xs_from_ratios(
                self.anchor_xs, fixed, ratios)
            stat = gap_stats(xs, self.anchor_xs)
            if not (stat["min"] + 1e-4 >= self.min_spacing
                    and stat["max"] <= self.max_gap + 1e-4
                    and stat["ratio"] <= self.gap_ratio_max + 1e-6):
                continue
            ind._set_xs(xs)
            ind._set_ratios(ratios)
            if self._no_forbidden(ind.genes) and self._clearance_ok(ind.genes):
                return True
        # 确定性兜底：在真实可布采样点上做非等分链式搜索
        others = []
        for item in pool:
            cand_counts = tuple(int(k) for k in item["counts"])
            if cand_counts == tuple(int(k) for k in fixed):
                continue
            dist = sum(abs(a0 - b0) for a0, b0 in zip(cand_counts, fixed))
            others.append((dist, abs(sum(cand_counts) - sum(fixed)),
                           cand_counts))
        others.sort(key=lambda t: (t[0], t[1], t[2]))
        candidate_counts = [tuple(int(k) for k in fixed)]
        candidate_counts.extend(c for _, _, c in others[:40])
        for cand_counts in candidate_counts:
            xs = self._variable_search_xs(cand_counts, a)
            if xs is None:
                continue
            ratios = spacing_ratios_from_xs(xs, self.anchor_xs)
            ind._set_xs(xs)
            ind._set_ratios(ratios)
            if (self._no_forbidden(ind.genes)
                    and self._clearance_ok(ind.genes)
                    and self._is_valid_counts(cand_counts, xs)):
                return True
        return False

    def _repair(self, ind, max_try=200):
        """把个体修复到满足全部硬约束。

        - 非等间距：按双层编码修复 counts 骨架与 ratios 间距层；
        - 等分 + 有永久墩：以永久墩为锚点，在分段等分分配候选中修复；
        - 无永久墩：按可用区间重采样等间距 xs，必要时剔除冲突端列。
        """
        if self.anchor_xs is not None:
            if self.variable_spacing:
                return self._repair_variable(ind)
            return self._repair_anchor(ind, max_try=max_try)
        a = (self.y_amp if self.fixed_yamp
             else min(max(ind.a, self.a_min), self.a_max))
        ind._set_a(a)
        segment = self._main_x_segment(a)
        if segment is None:
            return False
        feasible_n = self._feasible_n_for(segment)
        n = min(max(len(ind.xs), feasible_n[0]), feasible_n[-1])

        # 方案 B：在可用区间内重采样，优先保持原列数
        for attempt in range(max_try):
            ind._set_xs(self._sample_xs(n, a=a, segment=segment))
            if self._no_forbidden(ind.genes) and self._clearance_ok(ind.genes):
                return True
            if not self.fixed_yamp and attempt % 3 == 2:
                a = self.rng.uniform(self.a_min, self.a_max)
                segment = self._main_x_segment(a)
                if segment is None:
                    continue
                feasible_n = self._feasible_n_for(segment)
                n = min(n, feasible_n[-1])
                ind._set_a(a)

        # 方案 A 兜底：剔除冲突端列，其余列保持原间距
        trimmed = drop_conflicting_end_columns(
            ind.xs, (-a, a), self.grid, self.permanent_piers, self.min_spacing)
        if len(trimmed) < len(ind.xs) and trimmed:
            ind._set_xs(trimmed)
            if self._no_forbidden(ind.genes) and self._clearance_ok(ind.genes):
                return True

        # 最后兜底：换列数 / 换幅值整体重采样
        for _ in range(max_try):
            fresh = self._raw_individual(a=a, segment=segment)
            if (self._no_forbidden(fresh.genes)
                    and self._clearance_ok(fresh.genes)):
                ind._set_xs(fresh.xs)
                ind._set_a(fresh.a)
                return True
        fresh = self._raw_individual(a=a, segment=segment)
        ind._set_xs(fresh.xs)
        ind._set_a(fresh.a)
        return self._no_forbidden(ind.genes) and self._clearance_ok(ind.genes)

    def init_population(self):
        """生成初始种群（每个个体均为合法布局，适应度待外部分析回填）。

        锚点模式下按列数分层抽样并强制 ``signature`` 去重：优先抽取尚未
        使用过的结构（与已用结构差异度不足时优先选差异更大的），可行池
        候选耗尽时按使用次数最少轮转，使重复均匀分布而不是集中在某一个
        方案上。
        """
        self.pop = []
        self.repair_failures = 0
        seen = set()
        used_counts = set()
        used_structs = []
        use_counter = {}
        anchored = self.anchor_xs is not None
        max_try = max(20, self.pop_size * 5)
        for _ in range(self.pop_size):
            ind = None
            for _attempt in range(max_try):
                cand = self._raw_individual(
                    exclude=used_counts if anchored else None,
                    used_structs=used_structs if anchored else None,
                    use_counter=use_counter if anchored else None)
                if not self._repair(cand):
                    self.repair_failures += 1
                    continue
                counts = self._counts_of(cand) if anchored else None
                if counts is not None:
                    key = self._struct_key(cand)
                    if key not in used_structs:
                        used_structs.append(key)
                    if cand.signature() in seen:
                        if tuple(counts) in used_counts:
                            # 可行池已无新结构：按轮转重复，直接接受
                            ind = cand
                            break
                        continue
                ind = cand
                break
            if ind is None:
                # 初始种群绝不能包含未通过修复的非法个体：额外尝试纯随机
                # 候选，仍失败则明确报错，而不是悄悄把非法个体放入种群。
                for _attempt in range(max_try):
                    cand = self._raw_individual()
                    if self._repair(cand):
                        ind = cand
                        break
                    self.repair_failures += 1
                if ind is None:
                    raise ValueError(
                        "无法生成满足全部硬约束的初始种群：已尝试 {} 次"
                        "修复仍失败，请检查禁布区、列数范围与间距约束".format(
                            self.repair_failures))
            if anchored:
                counts = self._counts_of(ind)
                if counts is not None:
                    key = tuple(counts)
                    used_counts.add(key)
                    use_counter[key] = use_counter.get(key, 0) + 1
            seen.add(ind.signature())
            ind.case_base = "G0000"
            ind.index = len(self.pop) + 1
            self.pop.append(ind)
        self.gen = 0
        self.best_history = []
        self.front_history = []
        self.archive = []
        self._rebuild_case_index()
        return self.pop

    def _rebuild_case_index(self):
        self._case_to_index = {
            self._case_id(ind): i for i, ind in enumerate(self.pop)
        }

    @staticmethod
    def _case_id(ind):
        return "{}_I{:03d}".format(ind.case_base or "G0000", ind.index or 1)

    # ---------------- 导出 / 导入（对接 MIDAS JSON） ----------------
    def export_population(self, generation=None, task_id="TASK-GA",
                          project_id="TiedArchBridge_Push_01",
                          launch_direction=(1.0, 0.0), path=None,
                          permanent_piers=None):
        """把当前种群导出为多方案 AnalysisRequest JSON。

        ``path`` 非空时写盘；无论如何都返回 request 字典。
        ``permanent_piers`` 为可选永久墩 dict 列表（含 pier_type=permanent），
        作为固定点注入每个 case；不传则行为与旧版一致（仅临时墩）。

        导出前校验（FP-B-05-02）：永久墩不越界、不落禁区；每个 case 的临时墩
        与任一永久墩的欧氏距离不小于 ``min_spacing``。违反时抛 ``ValueError``。

        同一代内**坐标完全相同**的个体只提交一次（其余记为别名），A 侧
        无需重复计算同一布局；回填时别名个体复用主 case 的结果。
        """
        gen = self.gen if generation is None else int(generation)
        permanent_piers = list(permanent_piers or [])
        perm_violations = permanent_pier_violations(
            self.grid, permanent_piers)
        if perm_violations:
            raise ValueError(
                "导出校验失败：永久墩不合法：" + "；".join(perm_violations))
        permanents = _normalize_permanent_piers(permanent_piers)
        cases = []
        primary_by_sig = {}
        alias = {}
        for i, ind in enumerate(self.pop):
            ind.case_base = "G{:04d}".format(gen)
            ind.index = i + 1
            for x, y in ind.genes:
                if self.grid.is_world_forbidden(x, y):
                    raise ValueError(
                        "导出校验失败：case {} 临时墩 ({:.3f}, {:.3f}) "
                        "落在禁区 / 越界".format(self._case_id(ind), x, y))
                for px, py in permanents:
                    dist = math.hypot(x - px, y - py)
                    if dist + 1e-4 < self.min_spacing:
                        raise ValueError(
                            "导出校验失败：case {} 临时墩 ({:.3f}, {:.3f}) "
                            "与永久墩 ({:.3f}, {:.3f}) 距离 {:.3f} m 小于"
                            "最小间距 {:.3f} m".format(
                                self._case_id(ind), x, y, px, py,
                                dist, self.min_spacing))
            if self.variable_spacing and self.anchor_xs is not None:
                stat = gap_stats(ind.xs, self.anchor_xs)
                if stat["max"] > self.max_gap + 1e-4:
                    raise ValueError(
                        "导出校验失败：case {} 最大悬臂跨 {:.3f} m 超过"
                        "上限 {:.3f} m".format(
                            self._case_id(ind), stat["max"],
                            self.max_gap))
                if stat["min"] + 1e-4 < self.min_spacing:
                    raise ValueError(
                        "导出校验失败：case {} 最小间距 {:.3f} m 小于"
                        "下限 {:.3f} m".format(
                            self._case_id(ind), stat["min"],
                            self.min_spacing))
                if stat["ratio"] > self.gap_ratio_max + 1e-6:
                    raise ValueError(
                        "导出校验失败：case {} 间距比 {:.3f} 超过上限"
                        " {:.3f}".format(
                            self._case_id(ind), stat["ratio"],
                            self.gap_ratio_max))
            case_id = self._case_id(ind)
            sig = ind.signature()
            if sig in primary_by_sig:
                # 坐标完全相同：A 侧只算一次，回填时复用主 case 的结果
                alias[case_id] = primary_by_sig[sig]
                continue
            primary_by_sig[sig] = case_id
            # 临时墩：仅坐标（不含 section_id / 钢筋用料编码），显式标 temporary
            piers = [
                {"x": round(x, 6), "y": round(y, 6), "pier_type": "temporary"}
                for x, y in ind.genes
            ]
            # 永久墩固定点（FP-U-05-01 标记，Spec v1.1 契约；外部注入、
            # 不进入个体编码——FP-B-05-01 双层编码已取消）
            for perm_index, perm in enumerate(permanent_piers, start=1):
                piers.append(dict(perm, pier_id="F{:02d}".format(perm_index)))
            cases.append({
                "case_id": case_id,
                "piers": piers,
                "generation": gen,
                "individual_id": i + 1,
            })
        self._duplicate_alias = alias
        request = build_analysis_request(
            task_id=task_id,
            project_id=project_id,
            cases=cases,
            launch_direction=launch_direction,
        )
        self._rebuild_case_index()
        if path:
            import json
            import os
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fp:
                json.dump(request, fp, ensure_ascii=False, indent=2)
        return request

    def apply_response(self, response):
        """从 AnalysisResponse（dict / JSON 串 / 路径）回填六指标适应度。

        返回 ``{"applied": n, "failed": n, "missing": [...]}``。
        回填成功后同步更新跨代 Pareto 档案。
        """
        results = results_by_case_id(response)
        applied = 0
        failed = 0
        missing = []
        for case_id, index in self._case_to_index.items():
            ind = self.pop[index]
            item = results.get(case_id)
            if item is None:
                # 同一代内坐标完全相同的别名个体：复用主 case 的结果
                primary = self._duplicate_alias.get(case_id)
                if primary is not None:
                    src = results.get(primary)
                    if src is not None:
                        item = dict(src)
                        item["case_id"] = case_id
                        item["duplicate_of"] = primary
            if item is None:
                missing.append(case_id)
                ind.fitness = float("inf")
                ind.feasible = False
                continue
            res = calculate_fitness(item, self.cfg, pier_count=ind.pier_count)
            ind.indicators = res["values"]
            ind.fitness = res["score"]
            ind.feasible = res["feasible"] and math.isfinite(res["score"])
            if math.isfinite(res["score"]):
                applied += 1
            else:
                failed += 1
        self._update_archive(self._finite_indices())
        return {"applied": applied, "failed": failed, "missing": missing}

    # ---------------- Pareto 档案 / 多目标选择 ----------------
    @staticmethod
    def _clone(ind):
        return Individual(
            ind.xs, ind.a, fitness=ind.fitness, feasible=ind.feasible,
            indicators=dict(ind.indicators), case_base=ind.case_base,
            index=ind.index, ratios=ind.ratios)

    def _update_archive(self, indices=None):
        """把已评价个体并入跨代非支配档案（去重 + 仅保留第一非支配层）。"""
        finite = self._finite_indices() if indices is None else list(indices)
        pool = list(self.archive)
        seen = {ind.signature() for ind in pool}
        for i in finite:
            ind = self.pop[i]
            if not math.isfinite(ind.fitness):
                continue
            sig = ind.signature()
            if sig in seen:
                continue
            seen.add(sig)
            pool.append(self._clone(ind))
        if not pool:
            self.archive = []
            return []
        fronts = fast_non_dominated_sort(pool)
        non_dom = [pool[i] for i in fronts[0]] if fronts else []
        if len(non_dom) > self.archive_max:
            pts = [(x.fitness, x.pier_count) for x in non_dom]
            dist = crowding_distance(pts)
            order = sorted(
                range(len(non_dom)),
                key=lambda k: (-dist[k], non_dom[k].pier_count, non_dom[k].fitness))
            non_dom = [non_dom[k] for k in sorted(order[:self.archive_max])]
        self.archive = sorted(non_dom, key=lambda x: (x.pier_count, x.fitness))
        return self.archive

    def evaluated_individuals(self):
        """跨代档案 ∪ 当前种群中所有已评价个体（按布局签名去重）。"""
        items = list(self.archive)
        items.extend(self.pop[i] for i in self._finite_indices())
        unique = {}
        for ind in items:
            unique.setdefault(ind.signature(), ind)
        return list(unique.values())

    def pareto_front(self, indices=None):
        """返回 Pareto 前沿（非支配解列表），按 (墩数, 力学得分) 升序。

        ``indices`` 省略时取“跨代档案 ∪ 当前种群已评价个体”；传入时仅在该
        批下标内筛选（用于单代前沿）。
        """
        if indices is None:
            items = self.evaluated_individuals()
        else:
            items = [self.pop[i] for i in indices
                     if math.isfinite(self.pop[i].fitness)]
        if not items:
            return []
        fronts = fast_non_dominated_sort(items)
        front = [items[i] for i in fronts[0]] if fronts else []
        return sorted(front, key=lambda x: (x.pier_count, x.fitness))

    def _finite_indices(self):
        return [i for i, ind in enumerate(self.pop)
                if math.isfinite(ind.fitness)]

    def best_individual(self):
        """力学优先最优个体（第一目标 fitness 最小），供旧接口/展示复用。"""
        idx = self._finite_indices()
        if not idx:
            return None
        return self.pop[min(idx, key=lambda i: self.pop[i].fitness)]

    def min_pier_individual(self):
        """支墩数目最少个体（第二目标最小，同墩数取力学得分更优者）。"""
        idx = self._finite_indices()
        if not idx:
            return None
        return self.pop[min(idx, key=lambda i: (
            self.pop[i].pier_count, self.pop[i].fitness))]

    def _tournament(self, pool, rank, crowd):
        """二元锦标赛：先比非支配层 rank，同层比拥挤度大者，再比得分小者。

        ``pool`` 为候选父本列表（当前已评价种群 ∪ 跨代档案），``rank`` /
        ``crowd`` 以候选列表下标为键。
        """
        if len(pool) == 1:
            return pool[0]
        a = self.rng.randrange(len(pool))
        b = self.rng.randrange(len(pool))
        key_a = (rank[a], -crowd[a], pool[a].fitness, pool[a].pier_count)
        key_b = (rank[b], -crowd[b], pool[b].fitness, pool[b].pier_count)
        return pool[a] if key_a <= key_b else pool[b]

    # ---------------- 交叉 / 变异 ----------------
    def _uniform_segment_crossover(self, k1, k2):
        """段级均匀交叉：每段独立以 0.5 概率取自父本 1 或 2，两子代互补。"""
        c1, c2 = [], []
        for a, b in zip(k1, k2):
            if self.rng.random() < 0.5:
                c1.append(a)
                c2.append(b)
            else:
                c1.append(b)
                c2.append(a)
        return tuple(c1), tuple(c2)

    def _two_point_segment_crossover(self, k1, k2):
        """段级两点交叉：一个连续段区间来自一方，其余来自另一方。"""
        n = len(k1)
        if n < 2:
            return tuple(k1), tuple(k2)
        i = self.rng.randrange(n - 1)
        j = self.rng.randrange(i + 1, n)
        c1 = tuple(k2[:i]) + tuple(k1[i:j]) + tuple(k2[j:])
        c2 = tuple(k1[:i]) + tuple(k2[i:j]) + tuple(k1[j:])
        return c1, c2

    def _blend_segment_crossover(self, k1, k2):
        """段级算术插值交叉：按 alpha∈[0.2,0.8] 对双亲等分数取整混合。"""
        alpha = self.rng.uniform(0.2, 0.8)
        c1 = tuple(int(round(alpha * a + (1.0 - alpha) * b))
                   for a, b in zip(k1, k2))
        c2 = tuple(int(round((1.0 - alpha) * a + alpha * b))
                   for a, b in zip(k1, k2))
        return c1, c2

    def _ratio_crossover(self, r_a, r_b, counts):
        """间距层交叉：同 k 线性插值、不同 k 用 CDF 分位插值。"""
        lam = self.rng.uniform(0.3, 0.7)
        out = []
        for i, k in enumerate(counts):
            k = max(1, int(k))
            a = r_a[i] if (r_a is not None and i < len(r_a)) else None
            b = r_b[i] if (r_b is not None and i < len(r_b)) else None
            if a and b and len(a) == k and len(b) == k:
                seg = tuple(lam * a[j] + (1.0 - lam) * b[j]
                            for j in range(k))
            elif a and b:
                seg = cdf_child_ratios(a, b, k, lam)
            elif a or b:
                seg = cdf_child_ratios(a or b, a or b, k, 0.5)
            else:
                seg = tuple(1.0 / k for _ in range(k))
            w = self.anchor_xs[i + 1] - self.anchor_xs[i]
            out.append(normalize_ratios(seg, k, w, self.min_spacing,
                                        self.gap_ratio_max, self.max_gap))
        return tuple(out)

    def _crossover(self, p1, p2):
        """交叉：有永久墩时按段基因重组；无永久墩保持参数交换。

        段级交叉（FP-B-04 后续算子）三种方式按 0.6 / 0.2 / 0.2 选择：
        均匀交叉（逐段继承父代优点）、两点交叉（保留连续块）、
        算术插值（取双亲目标间距的折中）；子代组合后查段级可行表
        修正，仍不可行则回退到较优父本副本。非等间距模式下结构层
        （counts）与间距层（ratios）解耦：结构层沿用三种段级交叉，
        间距层同 k 线性插值 / 不同 k CDF 分位插值。
        """
        c1 = Individual(p1.xs, p1.a, ratios=p1.ratios)
        c2 = Individual(p2.xs, p2.a, ratios=p2.ratios)
        if self.anchor_xs is not None:
            if self.rng.random() <= self.pc:
                pool = self._segment_pool()
                k1 = self._counts_of(p1)
                k2 = self._counts_of(p2)
                roll = self.rng.random()
                if roll < 0.6:
                    cc1, cc2 = self._uniform_segment_crossover(k1, k2)
                elif roll < 0.8:
                    cc1, cc2 = self._two_point_segment_crossover(k1, k2)
                else:
                    cc1, cc2 = self._blend_segment_crossover(k1, k2)
                fallback = (p1 if (p1.fitness, p1.pier_count)
                            <= (p2.fitness, p2.pier_count) else p2)
                for child, cc in ((c1, cc1), (c2, cc2)):
                    ratios = (self._ratio_crossover(p1.ratios, p2.ratios, cc)
                              if self.variable_spacing else None)
                    if not self._assign_counts(child, cc, pool,
                                               ratios=ratios):
                        child._set_xs(fallback.xs)
                        child._set_ratios(fallback.ratios)
                        if not self.fixed_yamp:
                            child._set_a(fallback.a)
            return c1, c2

        if self.rng.random() <= self.pc:
            # a 固定时只交换 x，避免改变 y 幅值
            if self.fixed_yamp:
                c1._set_xs(p2.xs)
                c2._set_xs(p1.xs)
            elif self.rng.random() < 0.5:
                # 交换幅值（两排间距改变，x 列保持各自父本）
                c1._set_a(p2.a)
                c2._set_a(p1.a)
            else:
                # 交换 x 序列（x 点位置/列数改变，幅值保持各自父本）
                c1._set_xs(p2.xs)
                c2._set_xs(p1.xs)
        return c1, c2

    def _mutate_count(self, ind):
        """个数基因变异：x 列数 ±1（在可行列数集合内），保持等间距结构。"""
        n = ind.n_x
        options = [m for m in (n - 1, n + 1) if m in self._feasible_n]
        if not options:
            return
        new_n = self.rng.choice(options)
        if self.anchor_xs is not None:
            ind._set_xs(self._sample_xs(new_n))
            return
        if n >= 2 and new_n >= 2:
            # 尽量沿用原起点与间距；放不下时压缩间距 / 平移起点
            max_step = (self.x_hi - self.x_lo) / (new_n - 1)
            step = min(max(ind.step, self.min_spacing), max_step)
            x_start = min(max(ind.xs[0], self.x_lo),
                          self.x_hi - (new_n - 1) * step)
            ind._set_xs([x_start + k * step for k in range(new_n)])
        else:
            ind._set_xs(self._sample_xs(new_n))

    # ---------- 段级变异（有永久墩的锚点模式：保优 + 探索分级） ----------
    def _mutate_count_segment(self, ind, pool=None):
        """段等分数 ±1：随机选一段使 ``k_i ± 1``（查段级可行表）。

        其余段完全继承父本，是最保优的局部变异；减少列数（k-1）略加权
        （0.55），服务「临时支墩数目」第二目标。
        """
        pool = pool or self._segment_pool()
        counts = list(self._counts_of(ind))
        has_alt = self._segment_has_alt()
        order = list(range(len(counts)))
        self.rng.shuffle(order)
        for i in order:
            k = counts[i]
            row = self.segment_table[i]
            opts = []
            if row.get(k - 1, False) and not (
                    k - 1 <= 1 and i < len(has_alt) and has_alt[i]):
                opts.append((k - 1, 0.55))
            if row.get(k + 1, False):
                opts.append((k + 1, 0.45))
            if not opts:
                continue
            if len(opts) == 1 or self.rng.random() < opts[0][1]:
                pick = opts[0][0]
            else:
                pick = opts[1][0]
            tries = [pick] + [o for o, _ in opts if o != pick]
            for new_k in tries:
                cand = counts[:i] + [new_k] + counts[i + 1:]
                total = sum(v - 1 for v in cand)
                if not (min(self.n_min, self.effective_n_min)
                        <= total <= self.n_max):
                    continue
                if self._assign_counts(ind, cand, pool):
                    return
        self._mutate_global(ind, pool)

    def _mutate_global(self, ind, pool=None):
        """全局重采样：按列数分层从段级可行池均匀抽样一组 counts。

        排除当前个体自身的结构，避免"变异后仍是同一个方案"；池中只剩
        当前结构时按轮转补足。
        """
        pool = pool or self._segment_pool()
        if not pool:
            return
        if len(pool) == 1:
            self._assign_counts(ind, pool[0]["counts"], pool)
            return
        cur = self._counts_of(ind)
        exclude = {tuple(cur)} if cur is not None else None
        pick = self._sample_allocation(exclude=exclude, pool=pool)
        if pick is None:
            return
        self._assign_counts(ind, pick["counts"], pool)

    def _mutate_neighbor_segments(self, ind, pool=None):
        """邻段重采样：选 2~3 个相邻段，按扰动后的目标间距重算其等分数。"""
        pool = pool or self._segment_pool()
        counts = list(self._counts_of(ind))
        nseg = len(counts)
        if nseg < 2:
            self._mutate_count_segment(ind, pool)
            return
        width = min(nseg, self.rng.choice((2, 2, 3)))
        start = self.rng.randrange(0, nseg - width + 1)
        base = []
        for i in range(start, start + width):
            if counts[i] > 1:
                w = self.anchor_xs[i + 1] - self.anchor_xs[i]
                base.append(w / counts[i])
        if base:
            mean_d = sum(base) / len(base)
        else:
            span = self.anchor_xs[start + width] - self.anchor_xs[start]
            mean_d = span / max(1, width)
        d_target = max(self.min_spacing,
                       mean_d * self.rng.uniform(0.75, 1.30))
        sub_anchors = self.anchor_xs[start:start + width + 1]
        ks, _ = anchor_segment_counts(sub_anchors, d_target, self.min_spacing)
        has_alt = self._segment_has_alt()
        for rel, k in enumerate(ks):
            seg = start + rel
            if (k <= 1 and seg < len(has_alt) and has_alt[seg]
                    and self.segment_table[seg].get(2, False)):
                ks[rel] = 2
        cand = counts[:start] + list(ks) + counts[start + width:]
        if self._assign_counts(ind, cand, pool):
            return
        self._mutate_count_segment(ind, pool)

    def _mutate_phase(self, ind, pool=None):
        """段内相位微移：保持段内等距与等分数，整段平移 δ。

        约束：两端锚点到首/末临时墩的间距仍 ≥ min_spacing；移动后全线
        相邻支承间距极差不超过「临时墩间距差容许值」（该容许值本身无
        可行解而放宽时，不得比原布局更差）；不落禁区、不碰永久墩。
        """
        counts = list(self._counts_of(ind))
        nseg = len(counts)
        seg = self.rng.randrange(nseg)
        if counts[seg] <= 1:
            nonempty = [i for i, k in enumerate(counts) if k > 1]
            if not nonempty:
                return
            seg = self.rng.choice(nonempty)
        k = counts[seg]
        lo = self.anchor_xs[seg]
        hi = self.anchor_xs[seg + 1]
        w = hi - lo
        d = w / k
        delta_lo = self.min_spacing - d
        delta_hi = d - self.min_spacing
        if delta_lo > delta_hi + 1e-9:
            return
        sigma = min(0.15 * d, 1.0)
        if sigma <= 0:
            return
        base_xs = list(ind.xs)
        seg_idx = [i for i, x in enumerate(base_xs)
                   if lo + 1e-6 < x < hi - 1e-6]
        if len(seg_idx) != k - 1:
            return
        pts = [lo + j * d for j in range(1, k)]
        base_stat = support_spacing_stats(base_xs, self.anchor_xs)
        limit = self.spacing_tol
        if self.spacing_tol_relaxed:
            limit = max(limit, base_stat["spread"])   # 放宽时不得比父本更差
        for _ in range(24):
            delta = min(max(self.rng.gauss(0.0, sigma), delta_lo), delta_hi)
            if abs(delta) < 1e-9:
                continue
            new_xs = list(base_xs)
            for pos, pt in zip(seg_idx, pts):
                new_xs[pos] = pt + delta
            genes = [(x, y) for x in new_xs for y in (-ind.a, ind.a)]
            if not self._no_forbidden(genes) or not self._clearance_ok(genes):
                continue
            stat = support_spacing_stats(new_xs, self.anchor_xs)
            if stat["spread"] > limit + 1e-4:
                continue
            ind._set_xs(new_xs)
            return

    def _mutate_ratios(self, ind):
        """间距层变异：质量转移 / 间隔交换 / 收缩放大 / 形态传播。

        变异幅度 ``sigma = skew_sigma * 退火系数``（随代数从 1 线性降到 0.35），
        与可视化 demo 的四类算子口径一致；变异后逐段投影回合法域并同步 xs。
        """
        if not self.variable_spacing or self.anchor_xs is None:
            return
        counts = self._counts_of(ind)
        ratios = [list(seg) for seg in self._ratios_of(ind)]
        viable = [i for i, seg in enumerate(ratios) if len(seg) >= 2]
        if not viable:
            return
        sigma = self.skew_sigma * max(
            0.35, 1.0 - float(self.gen) / max(1, self.max_gen))
        i = self.rng.choice(viable)
        r = ratios[i]
        k = len(r)
        op = self.rng.random()
        propagate_to = None
        if op < 0.35:                      # 质量转移：相邻间隔之间挪动一小份
            j = self.rng.randrange(k - 1)
            eps = (0.15 + 0.6 * self.rng.random()) * min(1.0, sigma * 4)
            move = r[j] * eps
            r[j] -= move
            r[j + 1] += move
        elif op < 0.60:                    # 间隔交换：把疏密形态重排
            p = self.rng.randrange(k)
            q = self.rng.randrange(k)
            r[p], r[q] = r[q], r[p]
        elif op < 0.85:                    # 收缩 / 放大：向等分或新形态混合
            lam = 0.3 + 0.6 * self.rng.random()
            if self.rng.random() < 0.5:
                target = [1.0 / k] * k
            else:
                target = [self.rng.gammavariate(
                    max(2.0, self.dirichlet_alpha / 2.0), 1.0)
                    for _ in range(k)]
                total = sum(target)
                target = ([v / total for v in target] if total > 0
                          else [1.0 / k] * k)
            r = [(1.0 - lam) * r[j] + lam * target[j] for j in range(k)]
        else:                              # 形态传播到相邻段
            j = max(0, min(len(ratios) - 1,
                           i + self.rng.choice((-1, 1))))
            if j != i:
                ratios[j] = list(cdf_child_ratios(
                    r, r, len(ratios[j]), 0.5))
                propagate_to = j
        # 轻微扰动，避免过早停滞在少数形态
        r = [max(1e-4, v * (1.0 + sigma * 0.5 * self.rng.gauss(0.0, 1.0)))
             for v in r]
        total = sum(r)
        ratios[i] = [v / total for v in r] if total > 0 else [1.0 / k] * k
        for seg_index in (i, propagate_to):
            if seg_index is None:
                continue
            k2 = len(ratios[seg_index])
            w = (self.anchor_xs[seg_index + 1]
                 - self.anchor_xs[seg_index])
            ratios[seg_index] = list(normalize_ratios(
                ratios[seg_index], k2, w, self.min_spacing,
                self.gap_ratio_max, self.max_gap))
        fitted = self._fit_ratios(
            tuple(tuple(seg) for seg in ratios), counts)
        ind._set_ratios(fitted)
        ind._set_xs(anchor_candidate_xs_from_ratios(
            self.anchor_xs, counts, fitted))

    def _mutate_segment(self, ind):
        """锚点模式段级变异：按探索率退火分配互斥分支。

        等分模式：全局重采样（``p_global`` 随代数 0.20 → 0.05 退火）+
        段 ``k±1``（``p_count``）/ 邻段重采样（0.25）/ 段内相位微移（0.20）。

        非等间距模式：段内相位微移基于等分假设，改由
        :meth:`_mutate_ratios` 的四类间距变异替代；结构层分支结果由
        ``_assign_counts`` 自动把 ratios 适配到新等分数。
        """
        do_structure = self.rng.random() <= self.pm
        # 非等间距模式下间距层独立以 pm 触发：即使结构层本次不触发，
        # 仍可只改变段内疏密（两层的联合触发概率为 pm*pm，而非嵌套门控）
        do_ratios = (self.variable_spacing
                     and self.rng.random() <= self.pm)
        if not do_structure:
            if do_ratios:
                self._mutate_ratios(ind)
            return
        pool = self._segment_pool(a=ind.a)
        if not pool:
            if do_ratios:
                self._mutate_ratios(ind)
            return
        if (not self.fixed_yamp and self.a_max > self.a_min
                and self.rng.random() <= 0.3):
            a_new = min(max(ind.a + self.rng.gauss(0.0, self.sigma_y),
                            self.a_min), self.a_max)
            ind._set_a(a_new)
            pool = self._segment_pool(a=a_new)
            if not pool:
                return
        p_global = self._exploration_prob()
        w_count = max(0.05, self.p_count)
        w_neighbor = 0.25
        if self.variable_spacing:
            total_w = w_count + w_neighbor
            roll = self.rng.random()
            if roll < p_global:
                self._mutate_global(ind, pool)
            else:
                local = (roll - p_global) / max(1e-9, 1.0 - p_global)
                if local < w_count / total_w:
                    self._mutate_count_segment(ind, pool)
                else:
                    self._mutate_neighbor_segments(ind, pool)
            # 间距层独立触发，使结构不变时也能持续探索新的疏密形态
            if do_ratios:
                self._mutate_ratios(ind)
            return
        w_phase = 0.20
        total_w = w_count + w_neighbor + w_phase
        roll = self.rng.random()
        if roll < p_global:
            self._mutate_global(ind, pool)
            return
        local = (roll - p_global) / max(1e-9, 1.0 - p_global)
        if local < w_count / total_w:
            self._mutate_count_segment(ind, pool)
        elif local < (w_count + w_neighbor) / total_w:
            self._mutate_neighbor_segments(ind, pool)
        else:
            self._mutate_phase(ind, pool)

    def _mutate(self, ind):
        """按约定变异。有永久墩时走段级分级变异；无永久墩保持原逻辑。

        无永久墩：y 只改 |a| 再取 ±a；x 改起点/终点/间距并保持等间距，
        并以 ``p_count`` 比例触发“个数变异”（列数 ±1）。
        """
        if self.anchor_xs is not None:
            self._mutate_segment(ind)
            return

        # y 变异：a 固定（用户 Y 输入）时跳过；否则在取值范围内改变绝对值
        if (not self.fixed_yamp and self.rng.random() <= self.pm
                and self.a_max > self.a_min):
            a_new = ind.a + self.rng.gauss(0.0, self.sigma_y)
            a_new = min(max(a_new, self.a_min), self.a_max)
            ind._set_a(a_new)

        if self.rng.random() > self.pm:
            return

        # 个数变异（列数 ±1）
        if len(self._feasible_n) > 1 and self.rng.random() < self.p_count:
            self._mutate_count(ind)
            return

        # x 位置变异：改最小 x / 最大 x / 间距三者之一，再重建等间距序列
        if ind.n_x >= 2:
            n = ind.n_x
            x_start, step = ind.xs[0], ind.step
            x_end = x_start + (n - 1) * step
            mode = self.rng.randint(0, 2)
            if mode == 0:  # 变异最小 x（整列平移）
                low, high = self.x_lo, self.x_hi - (n - 1) * step
                if high >= low:
                    x_start = min(max(x_start + self.rng.gauss(0, self.sigma_x),
                                      low), high)
            elif mode == 1:  # 变异最大 x（反推间距）
                low, high = x_start + (n - 1) * self.min_spacing, self.x_hi
                if high >= low:
                    x_end = min(max(x_end + self.rng.gauss(0, self.sigma_x),
                                    low), high)
                    step = (x_end - x_start) / (n - 1)
            else:  # 变异间距（起点不变）
                low = self.min_spacing
                high = (self.x_hi - x_start) / (n - 1)
                if high >= low:
                    step = min(max(step + self.rng.gauss(0, self.sigma_x),
                                   low), high)
            ind._set_xs([x_start + k * step for k in range(n)])

    def _record_front(self, gen):
        """记录指定代 Pareto 前沿摘要（每代档案，JSON 友好）。"""
        front = self.pareto_front()
        record = {
            "gen": int(gen),
            "front": [
                {"pier_count": ind.pier_count,
                 "score": round(ind.fitness, 6)}
                for ind in front
            ],
        }
        self.front_history.append(record)
        return record

    @staticmethod
    def _ratio_distance(a, b):
        """两个间距层基因的 L1 距离（按段拼接成扁平比例向量）。

        非等间距模式下「同 counts 不同疏密」不应被判为同一种结构，
        否则新增的搜索空间会被相似抑制与档案去重重新抹平。
        """
        if a is None or b is None:
            return 0.0
        fa = [v for seg in a for v in seg]
        fb = [v for seg in b for v in seg]
        n = min(len(fa), len(fb))
        return (sum(abs(fa[i] - fb[i]) for i in range(n))
                + abs(len(fa) - len(fb)))

    def _layout_distance(self, a, b):
        """两个个体的「布局综合差异度」，用于近似结构抑制阈值判定。

        等分模式：结构签名差异（各锚点段等分数差绝对值之和）；
        非等间距模式：结构差异 + 间距比例 ratios 的 L1 距离，使「同段数、
        不同疏密」的方案也能被阈值量化，而不是一律判为同一种结构。
        签名类型不一致（锚点 / 非锚点、段数不同）时返回 inf。
        """
        dist = self._struct_distance(self._struct_key(a), self._struct_key(b))
        if self.variable_spacing and math.isfinite(dist):
            dist += self._ratio_distance(a.ratios, b.ratios)
        return dist

    def _suppress_similar(self, child, existing, max_retry=6, gap=None):
        """剔除近似子代：布局综合差异小于阈值时换成差异更大的结构。

        ``gap`` 默认取界面/求解器参数 ``similarity_gap``（<= 0 关闭抑制）：
        与 ``existing`` 中任一个体的 :meth:`_layout_distance` 小于该值即判为
        近似，重新抽样段基因；非等间距模式另做一次间距变异以拉开疏密差异，
        最多重试 ``max_retry`` 次。

        重抽样仍无法达标时不返回 ``None`` 让 :meth:`step` 丢弃子代（否则
        种群补位会复制已评价父本、产生重复个体），而是返回重试中经过修复、
        与已有方案综合差异最大的候选（初始子代本身合法，作为兜底）。
        等间距模式在可行池本身无差异结构候选时直接返回原合法子代，保持小
        可行池的既有行为。
        """
        if self.anchor_xs is None:
            return child
        gap = self.similarity_gap if gap is None else max(0.0, float(gap))
        if gap <= 0:
            return child
        pool = self._segment_pool()
        if not pool:
            return child
        if not self.variable_spacing and not self._has_diverse_pool(gap):
            return child

        def _score(ind):
            return min((self._layout_distance(ind, other)
                        for other in existing), default=float("inf"))

        if _score(child) >= gap - 1e-9:
            return child
        best = self._clone(child)
        best_score = _score(best)
        for _ in range(max_retry):
            cur = self._counts_of(child)
            exclude = {tuple(cur)} if cur is not None else None
            used = [self._struct_key(item) for item in existing]
            used.append(self._struct_key(child))
            # 优先在「与已有结构差异已达标」的段基因候选中重抽样；
            # 非等间距模式池内无此类候选时退回全集并允许同 counts，靠
            # ratios 变异继续拉开疏密差异。
            viable = [c for c in pool
                      if all(self._struct_distance(
                          ("cnt",) + tuple(c["counts"]), s) >= gap - 1e-9
                          for s in used)]
            exclude_arg = (None if (self.variable_spacing and not viable)
                           else exclude)
            pick = self._sample_allocation(
                exclude=exclude_arg, used_structs=used,
                pool=(viable or pool), gap=max(1.0, gap))
            if pick is None:
                break
            if self.variable_spacing:
                if not self._assign_counts(child, pick["counts"], pool):
                    break
                if self.rng.random() <= 0.5:
                    self._mutate_ratios(child)
            else:
                child._set_xs(anchor_candidate_xs(
                    self.anchor_xs, pick["counts"]))
            if not self._repair(child):
                break
            candidate_score = _score(child)
            if candidate_score >= gap - 1e-9:
                return child
            if candidate_score > best_score + 1e-12:
                best = self._clone(child)
                best_score = candidate_score
        return best

    def step(self):
        """进化一代：非支配排序 + 锦标赛选择 → 交叉 → 变异 → 约束修复。

        要求当前种群已通过 :meth:`apply_response` 回填适应度，否则抛错。
        子代适应度置 inf，需再次导出分析后才可继续下一代。
        """
        finite = self._finite_indices()
        if not finite:
            raise ValueError("种群尚无有效适应度，请先导出 JSON 分析并 apply_response")

        # 进化前先把当前已评价种群的 Pareto 前沿记入每代档案
        self._update_archive(finite)
        self._record_front(self.gen)

        # 1) 候选父本池 = 当前已评价种群 ∪ 跨代 Pareto 档案（去重）
        pool = [self.pop[i] for i in finite]
        seen = {ind.signature() for ind in pool}
        for ind in self.archive:
            if ind.signature() not in seen:
                seen.add(ind.signature())
                pool.append(ind)

        # 2) 非支配排序 + 同层拥挤度
        fronts = fast_non_dominated_sort(pool)
        rank = {}
        crowd = {}
        for layer, front in enumerate(fronts):
            points = [(pool[k].fitness, pool[k].pier_count) for k in front]
            distances = crowding_distance(points)
            for k, dist in zip(front, distances):
                rank[k] = layer
                crowd[k] = dist

        # 3) 精英保留：力学最优 + 支墩最少各留 1（双目标保优，防止少墩方向
        #    早期被抹掉）；其余名额按非支配层与拥挤度补齐，带适应度复制
        ranked = sorted(range(len(pool)), key=lambda k: (
            rank[k], -crowd[k], pool[k].fitness, pool[k].pier_count))
        next_pop = []
        elite_sigs = set()

        def _keep_elite(k):
            if len(next_pop) >= self.elite:
                return
            src = pool[k]
            sig = src.signature()
            if sig in elite_sigs:
                return
            elite_sigs.add(sig)
            next_pop.append(Individual(
                src.xs, src.a, fitness=src.fitness, feasible=src.feasible,
                indicators=dict(src.indicators),
                # 精英是已评价个体的副本，不是即将提交的新 case；保留原始
                # case_id 才能让最终方案的逐事件轨迹找到对应求解结果。
                case_base=src.case_base, index=src.index,
                ratios=src.ratios))

        if self.elite >= 2:
            _keep_elite(min(range(len(pool)), key=lambda k: (
                pool[k].fitness, pool[k].pier_count)))
            _keep_elite(min(range(len(pool)), key=lambda k: (
                pool[k].pier_count, pool[k].fitness)))
        for k in ranked:
            if len(next_pop) >= self.elite:
                break
            _keep_elite(k)

        # 4) 锦标赛选择父本 → 交叉 → 变异 → 修复，填满种群
        attempts = 0
        max_attempts = max(10, self.pop_size * 20)
        while len(next_pop) < self.pop_size and attempts < max_attempts:
            attempts += 1
            p1 = self._tournament(pool, rank, crowd)
            p2 = self._tournament(pool, rank, crowd)
            c1, c2 = self._crossover(p1, p2)
            for child in (c1, c2):
                if len(next_pop) >= self.pop_size:
                    break
                self._mutate(child)
                if not self._repair(child):
                    # 修复失败：回退到较优父本副本，绝不放入违规个体
                    fallback = (p1 if (p1.fitness, p1.pier_count)
                                <= (p2.fitness, p2.pier_count) else p2)
                    child = Individual(fallback.xs, fallback.a,
                                       ratios=fallback.ratios)
                    if not self._repair(child):
                        continue
                else:
                    # 抑制近似子代：布局综合差异小于 similarity_gap 即剔除
                    # 并重抽样；重试耗尽时丢弃该子代、继续生成下一轮，
                    # 避免回退父本副本反而造成同一结构反复出现。
                    child = self._suppress_similar(child, next_pop)
                    if child is None:
                        continue
                child.fitness = float("inf")
                child.feasible = True
                next_pop.append(child)   # 适应度 inf，待外部分析

        if len(next_pop) < self.pop_size:
            # 极端兜底：按排名复制已评价个体补满（保持合法）
            sources = [pool[k] for k in ranked]
            idx = 0
            while len(next_pop) < self.pop_size and sources:
                src = sources[idx % len(sources)]
                idx += 1
                next_pop.append(Individual(src.xs, src.a,
                                           ratios=src.ratios))

        for i, ind in enumerate(next_pop):
            # 精英复制体保留已评价编号；只有待评价的新个体才分配下一代编号。
            if math.isfinite(ind.fitness) and ind.case_base:
                continue
            ind.case_base = "G{:04d}".format(self.gen + 1)
            ind.index = i + 1

        self.pop = next_pop
        self.gen += 1
        self._rebuild_case_index()
        best = self.best_individual()
        self.best_history.append(best.fitness if best else float("inf"))
        return not self._converged()

    def _converged(self):
        """终止条件：达到最大代数即收敛结束。"""
        return self.gen >= self.max_gen

    # ---------------- 检查点 ----------------
    def checkpoint(self):
        return {
            "gen": self.gen,
            "ga": self.ga,
            "pop": [ind.to_dict() for ind in self.pop],
            "best_history": self.best_history,
            "front_history": self.front_history,
            "archive": [ind.to_dict() for ind in self.archive],
        }

    def restore(self, ck):
        saved_ga = ck.get("ga") or {}
        has_saved_mode = ("layout_mode" in saved_ga
                          and saved_ga.get("layout_mode") is not None)
        saved_mode = normalize_layout_mode(saved_ga.get("layout_mode"))
        if saved_mode != self.layout_mode:
            if not has_saved_mode:
                raise ValueError(
                    "旧检查点未记录布置模式，按等间距检查点处理，仅支持等间距"
                    "模式续算；当前为非等间距模式，不能续算，请新建批次或"
                    "改回等间距模式")
            raise ValueError(
                "检查点布置模式（{}）与当前设置（{}）不一致，不能续算；"
                "请新建批次或改回原布置模式".format(
                    "等间距" if saved_mode == LAYOUT_UNIFORM else "非等间距",
                    "等间距" if self.layout_mode == LAYOUT_UNIFORM else "非等间距"))
        self.pop = [Individual.from_dict(d) for d in ck["pop"]]
        self.gen = int(ck.get("gen", 0))
        self.best_history = list(ck.get("best_history", []))
        self.front_history = list(ck.get("front_history", []))
        self.archive = [Individual.from_dict(d) for d in ck.get("archive", [])]
        # 同一布置模式的旧格式检查点有 layout_mode 但个体无 ratios 字段：
        # 非等间距模式按坐标无损反推；真正的旧版检查点（无 layout_mode）
        # 只允许等间距续算，见上方模式校验。
        if self.variable_spacing and self.anchor_xs is not None:
            for ind in list(self.pop) + list(self.archive):
                counts = self._counts_of(ind)
                if (ind.ratios is None or len(ind.ratios) != len(counts)
                        or any(len(ind.ratios[i]) != counts[i]
                               for i in range(len(counts)))):
                    ind._set_ratios(spacing_ratios_from_xs(
                        ind.xs, self.anchor_xs))
        # 仅修复真正违规的个体：checkpoint 中已合法的坐标必须原样恢复
        for ind in self.pop:
            ok = (self._no_forbidden(ind.genes)
                  and self._clearance_ok(ind.genes))
            if ok and self.variable_spacing:
                ok = self._layout_check(ind)["valid"]
            if not ok:
                self._repair(ind)
        self._rebuild_case_index()
