# -*- coding: utf-8 -*-
"""临时支墩布置多目标遗传算法求解器（x 坐标 + 个数编码，Y 由用户输入固定）。

编码规则（FP-B-04-01，决策 D7）
------------------------------
- **y 不纳入编码**：两排临时墩的 y 恒为 ``-Y``、``+Y``（用户输入幅值，
  即 ``ga['y_amp']``，默认界面 15.8），由 :class:`Individual` 的 ``a`` 承载。
  为兼容旧调用，未传 ``y_amp`` 时仍保留旧的幅值随机/变异行为。
- **纳入编码的是临时墩 x 坐标与墩个数**：
  * ``xs``：沿顶推方向等间距的 x 坐标序列，序列长度 ``n_x`` 即 x 列数；
  * 临时墩数目（第二目标）``pier_count = 2 * n_x``，个数变化通过
    ``n_x ± 1`` 的列数变异实现（见 :meth:`GeneticSolver._mutate_count`）。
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
3. x 坐标等间距（相邻差相等，容差内）；列数在 ``[n_min, n_max]`` 可行集内。

外部评价驱动方式
----------------
由于有限元分析是外部异步过程，本求解器沿用「导出种群 → 外部分析 →
导入结果回填适应度 → 进化一代」的驱动方式，不在迭代内部直接调 API。
"""

import math
import random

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


class Individual:
    """一个临时墩布置方案（个体）。

    ``genes`` 是纯坐标 ``[(x, y), ...]``；内部以 ``(xs, a)`` 参数化保存，
    其中 ``len(xs)`` 即 x 列数（墩个数的编码），保证任何时刻都满足
    「x 等间距、y=±a」的结构约束。
    """

    __slots__ = ("_xs", "_a", "fitness", "feasible", "indicators",
                 "case_base", "index")

    def __init__(self, xs, a, fitness=float("inf"), feasible=True,
                 indicators=None, case_base=None, index=None):
        self._xs = tuple(float(x) for x in sorted(xs))
        self._a = abs(float(a))
        self.fitness = float(fitness)
        self.feasible = bool(feasible)
        self.indicators = dict(indicators or {})
        self.case_base = case_base
        self.index = index

    # ---------- 核心属性 ----------
    @property
    def xs(self):
        """等间距的 x 序列（元组）；长度即 x 列数（个数基因）。"""
        return self._xs

    @property
    def a(self):
        """横向幅值（两排 y = ±a，由用户 Y 值输入固定）。"""
        return self._a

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

    # ---------- 序列化 ----------
    def to_dict(self):
        return {
            "genes": [list(g) for g in self.genes],
            "xs": list(self._xs),
            "a": self._a,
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


def check_layout(genes, grid, min_spacing=None, tol=1e-4):
    """检查一套坐标是否满足三项硬约束。

    返回字典：``valid``、``y_symmetric``、``x_uniform``、``no_forbidden``、
    ``violations``（违反原因列表）。可独立调用用于验证。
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

    # --- x 等间距：每个 x 应恰好对应两排，且相邻差相等 ---
    xs = sorted({round(x, 6) for x, _ in genes})
    if len(genes) != 2 * len(xs):
        violations.append("x 与 y 未构成笛卡尔积（每列应恰好两墩）")
    if len(xs) >= 2:
        steps = [xs[i + 1] - xs[i] for i in range(len(xs) - 1)]
        x_uniform = (max(steps) - min(steps)) <= tol
        if not x_uniform:
            violations.append("x 间距不等：{}".format(
                [round(s, 4) for s in steps]))
        if min_spacing is not None and min(steps) + tol < min_spacing:
            violations.append("x 间距 {:.3f} 小于最小间距 {:.3f}".format(
                min(steps), min_spacing))
    else:
        x_uniform = len(xs) == 1
        if not x_uniform:
            violations.append("x 列数不足")

    # --- 不落禁区 / 不越界 ---
    forbidden = [(x, y) for x, y in genes if grid.is_world_forbidden(x, y)]
    no_forbidden = not forbidden
    if forbidden:
        violations.append("{} 个墩位落在禁区 / 越界，例如 {}".format(
            len(forbidden),
            tuple(round(v, 3) for v in forbidden[0])))

    return {
        "valid": not violations,
        "y_symmetric": y_symmetric,
        "x_uniform": x_uniform,
        "no_forbidden": no_forbidden,
        "violations": violations,
    }


class GeneticSolver:
    """多目标遗传算法求解器（NSGA-II 风格，外部评价驱动）。

    参数 ``ga`` 常用键：
    - ``pop_size`` 种群规模；``max_gen`` 最大代数；``elite`` 精英数；
    - ``pc`` 交叉概率；``pm`` 变异概率（每类变异独立以此概率触发）；
    - ``p_count`` 变异中“改变墩个数（x 列数 ±1）”所占比例，默认 0.25；
    - ``n_min`` / ``n_max`` x 方向列数上下限（个数基因的取值范围）；
    - ``sigma_y`` y 变异步长（m）；``sigma_x`` x 变异步长（m）；
    - ``seed`` 随机种子；``min_spacing`` 最小墩间距（m）；
    - ``y_amp`` 固定的横向幅值（m）。传入后初始种群、修复、交叉、变异
      全程保持 y = ±y_amp（与 GridModel.combination_candidate_points 一致）；
      不传时保留旧行为：在场地允许范围内随机采样并变异 a。
    """

    def __init__(self, grid, ga=None, fitness_config=None):
        self.grid = grid
        self.ga = dict(ga or {})
        self.cfg = fitness_config or default_fitness_config()

        self.pop_size = max(2, int(self.ga.get("pop_size", 50)))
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

        # 可行的列数（保证 (n-1)*min_spacing 放得下）
        self._feasible_n = [
            n for n in range(self.n_min, self.n_max + 1)
            if (n - 1) * self.min_spacing <= (self.x_hi - self.x_lo) + EPS
        ]
        if not self._feasible_n:
            raise ValueError("研究区域沿 x 方向过短，容不下最小间距要求的支墩列数")

        self.pop = []
        self.gen = 0
        self.best_history = []          # 每代力学最优适应度
        self.front_history = []         # 每代 Pareto 前沿档案
        self.archive = []               # 跨代非支配档案（Pareto archive）
        self.archive_max = max(50, 2 * self.pop_size)
        self._case_to_index = {}        # case_id -> 种群下标

        self.init_population()

    # ---------------- 初始化 ----------------
    def _sample_xs(self, n=None):
        """按等间距采样 n 个 x（起点、间距均在合法域内）。"""
        n = n or self.rng.choice(self._feasible_n)
        span = self.x_hi - self.x_lo
        max_step = span / (n - 1) if n > 1 else span
        step = self.rng.uniform(self.min_spacing, max_step)
        if n == 1:
            return [self.rng.uniform(self.x_lo, self.x_hi)]
        x_start = self.rng.uniform(self.x_lo, self.x_hi - (n - 1) * step)
        return [x_start + k * step for k in range(n)]

    def _raw_individual(self):
        a = (self.y_amp if self.fixed_yamp
             else self.rng.uniform(self.a_min, self.a_max))
        return Individual(self._sample_xs(), a)

    def _no_forbidden(self, genes):
        return all(not self.grid.is_world_forbidden(x, y) for x, y in genes)

    def _repair(self, ind, max_try=200):
        """把个体修复到满足全部硬约束：先钳位参数，再处理禁区冲突。"""
        # 1) 参数钳位：保证 a、x 起点/终点、间距都在合法域内
        a = self.y_amp if self.fixed_yamp else min(max(ind.a, self.a_min), self.a_max)
        xs = list(ind.xs)
        n = len(xs)
        if n not in self._feasible_n:
            n = self.rng.choice(self._feasible_n)
            xs = self._sample_xs(n)
        if n == 1:
            xs = [min(max(xs[0], self.x_lo), self.x_hi)]
        else:
            step = min(max(ind.step if ind.step > 0 else self.min_spacing,
                           self.min_spacing),
                       (self.x_hi - self.x_lo) / (n - 1))
            x_start = min(max(xs[0], self.x_lo),
                          self.x_hi - (n - 1) * step)
            xs = [x_start + k * step for k in range(n)]
        ind._set_xs(xs)
        ind._set_a(a)

        # 2) 禁区冲突：a 固定时只重采样 x；否则仍交替调整 a / x
        for attempt in range(max_try):
            if self._no_forbidden(ind.genes):
                return True
            if self.fixed_yamp:
                ind._set_xs(self._sample_xs(n))
            elif attempt % 2 == 0:
                ind._set_a(self.rng.uniform(self.a_min, self.a_max))
            else:
                ind._set_xs(self._sample_xs(n))

        # 3) 兜底：整体重采样
        fresh = self._raw_individual()
        ind._set_xs(fresh.xs)
        ind._set_a(fresh.a)
        return self._no_forbidden(ind.genes)

    def init_population(self):
        """生成初始种群（每个个体均为合法布局，适应度待外部分析回填）。"""
        self.pop = []
        for _ in range(self.pop_size):
            ind = self._raw_individual()
            self._repair(ind)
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
        """
        gen = self.gen if generation is None else int(generation)
        permanent_piers = list(permanent_piers or [])
        cases = []
        for i, ind in enumerate(self.pop):
            ind.case_base = "G{:04d}".format(gen)
            ind.index = i + 1
            # 临时墩：仅坐标（不含 section_id / 钢筋用料编码），显式标 temporary
            piers = [
                {"x": round(x, 6), "y": round(y, 6), "pier_type": "temporary"}
                for x, y in ind.genes
            ]
            # 永久墩固定点（FP-U-05-01 标记，Spec v1.1 契约）；
            # 与 FP-B-05-01 双层编码的衔接点：届时 permanent_piers 改由
            # 个体编码层提供，本导出接口保持不变。
            for perm_index, perm in enumerate(permanent_piers, start=1):
                piers.append(dict(perm, pier_id="F{:02d}".format(perm_index)))
            cases.append({
                "case_id": self._case_id(ind),
                "piers": piers,
                "generation": gen,
                "individual_id": i + 1,
            })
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
            index=ind.index)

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

    def pareto_front(self, indices=None):
        """返回 Pareto 前沿（非支配解列表），按 (墩数, 力学得分) 升序。

        ``indices`` 省略时取“跨代档案 ∪ 当前种群已评价个体”；传入时仅在该
        批下标内筛选（用于单代前沿）。
        """
        if indices is None:
            candidates = list(self.archive)
            candidates.extend(self.pop[i] for i in self._finite_indices())
        else:
            candidates = [self.pop[i] for i in indices
                          if math.isfinite(self.pop[i].fitness)]
        if not candidates:
            return []
        unique = {}
        for ind in candidates:
            unique.setdefault(ind.signature(), ind)
        items = list(unique.values())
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
    def _crossover(self, p1, p2):
        """参数级交叉：交换幅值 a 或等间距 x 序列（含列数/个数基因）。

        两个父本的 x 序列长度可以不同：交换整段 xs 即同时交换了 x 坐标与
        支墩个数，子代天然满足等间距与对称约束。
        """
        c1 = Individual(p1.xs, p1.a)
        c2 = Individual(p2.xs, p2.a)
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
        if n >= 2 and new_n >= 2:
            # 尽量沿用原起点与间距；放不下时压缩间距 / 平移起点
            max_step = (self.x_hi - self.x_lo) / (new_n - 1)
            step = min(max(ind.step, self.min_spacing), max_step)
            x_start = min(max(ind.xs[0], self.x_lo),
                          self.x_hi - (new_n - 1) * step)
            ind._set_xs([x_start + k * step for k in range(new_n)])
        else:
            ind._set_xs(self._sample_xs(new_n))

    def _mutate(self, ind):
        """按约定变异：y 只改 |a| 再取 ±a；x 改起点/终点/间距并保持等间距。

        FP-B-04-01 起 x 变异事件中以 ``p_count`` 比例触发“个数变异”
        （列数 ±1），使支墩个数成为可遗传、可变的编码基因。
        """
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

        # 3) 精英保留：同层拥挤度大者优先（维持前沿多样性），带适应度复制
        ranked = sorted(range(len(pool)), key=lambda k: (
            rank[k], -crowd[k], pool[k].fitness, pool[k].pier_count))
        next_pop = []
        for k in ranked[:self.elite]:
            src = pool[k]
            next_pop.append(Individual(
                src.xs, src.a, fitness=src.fitness, feasible=src.feasible,
                indicators=dict(src.indicators)))

        # 4) 锦标赛选择父本 → 交叉 → 变异 → 修复，填满种群
        while len(next_pop) < self.pop_size:
            p1 = self._tournament(pool, rank, crowd)
            p2 = self._tournament(pool, rank, crowd)
            c1, c2 = self._crossover(p1, p2)
            for child in (c1, c2):
                self._mutate(child)
                self._repair(child)
                if len(next_pop) < self.pop_size:
                    next_pop.append(child)   # 适应度 inf，待外部分析

        for i, ind in enumerate(next_pop):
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
        self.pop = [Individual.from_dict(d) for d in ck["pop"]]
        self.gen = int(ck.get("gen", 0))
        self.best_history = list(ck.get("best_history", []))
        self.front_history = list(ck.get("front_history", []))
        self.archive = [Individual.from_dict(d) for d in ck.get("archive", [])]
        for ind in self.pop:
            self._repair(ind)
        self._rebuild_case_index()
