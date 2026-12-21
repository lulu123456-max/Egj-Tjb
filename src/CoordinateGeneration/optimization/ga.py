# -*- coding: utf-8 -*-
"""临时支墩布置遗传算法求解器（X 等间距 × Y 关于 0 对称双排编码）。

编码规则
--------
个体对外表现为**纯坐标列表** ``[(x, y), ...]``，不包含截面 / 钢筋用料编码
（参考软件中的第三位 ``mat_code`` 已删除）。

坐标由一组参数唯一确定，便于在保证约束的前提下做遗传操作：
- ``xs``：沿顶推方向等间距的 x 坐标序列（长度 n_x）；
- ``a``：横向幅值，两排临时墩的 y 恒为 ``-a`` 与 ``+a``（关于 y=0 对称）。
  传入 ``ga['y_amp']`` 时 a 固定为该输入值（默认界面 15.8），与
  ``GridModel.combination_candidate_points`` 的生成规则一致。

因此一个个体共 ``2 * n_x`` 个墩：``[(x, -a), (x, a) for x in xs]``，
与 ``GridModel.combination_candidate_points`` 的生成规则完全一致。

遗传算子
--------
- 选择：轮盘赌 + 精英保留（适应度越小越优）。
- 交叉：参数级交叉，交换父本的 ``a``（幅值）或 ``xs``（等间距序列），
  子代天然满足对称与等间距；交叉后再做约束检查 / 修复。
- 变异（严格按约定）：
  * y 变异：只在取值范围内改变 ``|a|``，再取 ``±a`` 两个相反数；
  * x 变异：只改变「最小 x」「最大 x」「x 间距」三者之一，
    并据此重建整列等间距 x，保证相邻 x 间距相同。

约束（硬约束，生成即修复）
--------------------------
1. 所有墩位不得落在禁布栅格 / 越出场地；
2. y 坐标恰好为一对相反数 ``-a``、``+a``；
3. x 坐标等间距（相邻差相等，容差内）。

适应度
------
使用 MIDAS 通过 AnalysisResponse JSON 回传的**六项力学指标**，经
:func:`fitness.calculate_fitness` 计算力学综合得分；第二目标为临时支墩数目
（永久墩不计入，见 FP-B-03-02），不含任何经济 / 造价指标。
由于有限元分析是外部异步过程，本求解器采用「导出种群 → 外部分析 →
导入结果回填适应度 → 进化一代」的驱动方式，而不在迭代内部直接调 API。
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
    保证任何时刻都满足「x 等间距、y=±a」的结构约束。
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
        """等间距的 x 序列（元组）。"""
        return self._xs

    @property
    def a(self):
        """横向幅值（两排 y = ±a）。"""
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
    """遗传算法求解器。

    参数 ``ga`` 常用键：
    - ``pop_size`` 种群规模；``max_gen`` 最大代数；``elite`` 精英数；
    - ``pc`` 交叉概率；``pm`` 变异概率（每类变异独立以此概率触发）；
    - ``n_min`` / ``n_max`` x 方向列数上下限；
- ``sigma_y`` y 变异步长（m）；``sigma_x`` x 变异步长（m）；
- ``seed`` 随机种子；``min_spacing`` 最小墩间距（m）；
- ``y_amp`` 固定的横向幅值（m）。传入后初始种群、修复、交叉、变异
  全程保持 y = ±y_amp（与 GridModel.combination_candidate_points 一致）；
  不传时保持原行为：在场地允许范围内随机采样并变异 a。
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
        self.best_history = []          # 每代最优适应度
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
        return {"applied": applied, "failed": failed, "missing": missing}

    # ---------------- 适应度 / 选择 ----------------
    def _finite_indices(self):
        return [i for i, ind in enumerate(self.pop)
                if math.isfinite(ind.fitness)]

    def best_individual(self):
        idx = self._finite_indices()
        if not idx:
            return None
        return self.pop[min(idx, key=lambda i: self.pop[i].fitness)]

    def _selection_weights(self):
        """越小越优：权重 ∝ 1/(fitness+eps)，未评价/失败个体权重为 0。"""
        weights = []
        for ind in self.pop:
            if not math.isfinite(ind.fitness) or ind.fitness < 0:
                weights.append(0.0)
            else:
                weights.append(1.0 / (ind.fitness + EPS))
        return weights

    def _roulette(self, weights):
        total = sum(weights)
        if total <= 0:
            return self.rng.choice(self.pop)
        r = self.rng.random() * total
        acc = 0.0
        for ind, w in zip(self.pop, weights):
            acc += w
            if acc >= r:
                return ind
        return self.pop[-1]

    # ---------------- 交叉 / 变异 ----------------
    def _crossover(self, p1, p2):
        """参数级交叉：交换幅值 a 或等间距 x 序列，子代天然满足结构约束。"""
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
                # 交换 x 序列（x 点位置改变，幅值保持各自父本）
                c1._set_xs(p2.xs)
                c2._set_xs(p1.xs)
        return c1, c2

    def _mutate(self, ind):
        """按约定变异：y 只改 |a| 再取 ±a；x 改起点/终点/间距并保持等间距。"""
        # y 变异：a 固定时跳过；否则在取值范围内改变绝对值
        if (not self.fixed_yamp and self.rng.random() <= self.pm
                and self.a_max > self.a_min):
            a_new = ind.a + self.rng.gauss(0.0, self.sigma_y)
            a_new = min(max(a_new, self.a_min), self.a_max)
            ind._set_a(a_new)

        # x 变异：改最小 x / 最大 x / 间距三者之一，再重建等间距序列
        if self.rng.random() <= self.pm and ind.n_x >= 2:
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

    def step(self):
        """进化一代：选择 → 交叉 → 变异 → 约束修复。

        要求当前种群已通过 :meth:`apply_response` 回填适应度，否则抛错。
        子代适应度置 inf，需再次导出分析后才可继续下一代。
        """
        finite = self._finite_indices()
        if not finite:
            raise ValueError("种群尚无有效适应度，请先导出 JSON 分析并 apply_response")

        weights = self._selection_weights()
        # 精英保留（连同适应度原样复制）
        ranked = sorted(finite, key=lambda i: self.pop[i].fitness)
        next_pop = []
        for i in ranked[:self.elite]:
            src = self.pop[i]
            next_pop.append(Individual(
                src.xs, src.a, fitness=src.fitness, feasible=src.feasible,
                indicators=dict(src.indicators)))

        # 生成子代
        while len(next_pop) < self.pop_size:
            p1 = self._roulette(weights)
            p2 = self._roulette(weights)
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
        if self.gen >= self.max_gen:
            return True
        # 若无可行个体，继续搜索
        best = self.best_individual()
        return best is None

    # ---------------- 检查点 ----------------
    def checkpoint(self):
        return {
            "gen": self.gen,
            "ga": self.ga,
            "pop": [ind.to_dict() for ind in self.pop],
            "best_history": self.best_history,
        }

    def restore(self, ck):
        self.pop = [Individual.from_dict(d) for d in ck["pop"]]
        self.gen = int(ck.get("gen", 0))
        self.best_history = list(ck.get("best_history", []))
        for ind in self.pop:
            self._repair(ind)
        self._rebuild_case_index()
