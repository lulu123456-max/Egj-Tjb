import random
import numpy as np

"""
一、问题建模与约束处理
1. 地面约束建模
    - 创建 GroundConstraint 类，将桥梁长度范围划分为离散网格
    - 使用布尔数组 constraint_mask 标记每个网格点是否为约束区域
    - 提供 add_constraint_region 方法添加不可布置支墩的区域
    - 实现 is_valid_position 方法检查位置是否在可行区域内
2. 约束违反惩罚机制
    - 设计 get_penalty 方法，计算违反约束时的惩罚值
    - 对于不可行位置，计算到最近可行点的距离作为惩罚
    - 惩罚值越大表示违反约束越严重
二、遗传算法框架搭建
3. 算法参数初始化
    - 创建 PierGeneticAlgorithm 类，设置种群大小、变异率等参数
    - 传入地面约束对象，确保优化过程考虑约束条件
    - 新增钢材类型编码与价格参数、力学/经济指标权重配置
4. 个体编码与种群初始化
    - 个体编码由纯位置列表改为 dict：{'positions': sorted_list, 'steel_type': 0|1}
    - steel_type=0 表示 Q235，steel_type=1 表示 Q345
    - 实现 generate_initial_population 方法，随机生成可行位置 + 随机钢材类型
三、遗传算法核心操作
5. 适应度函数设计（多指标综合）
    - 力学指标（8 项）：主梁最大正应力、主梁最大负应力、梁体竖向挠度、
      梁体横向偏移、导梁端部挠度、导梁根部应力、临时墩最大竖向反力、
      墩身倾斜/墩底沉降（当前随机生成，预留接口）
    - 经济指标：临时支墩数量 × 所选钢材规格费用
    - 原有几何指标：支墩间距标准差、与理想间距偏差、最小间距惩罚、约束违反惩罚
    - 各指标按参考值归一化后加权求和，权重可配置
6. 选择操作
    - 轮盘赌选择 + 精英保留
7. 交叉操作
    - positions 部分两点交叉，steel_type 从两个父代中随机继承
8. 变异操作
    - positions 部分实数扰动（同原逻辑）
    - steel_type 以 steel_mutation_rate 概率在 0 ↔ 1 间翻转
四、优化流程与输出
    - 迭代逻辑不变，主流程取 best_individual['positions'] 进行验证
"""

# 钢材类型字典：0=Q235（普通碳素钢），1=Q345（桥梁用低合金钢）
STEEL_TYPES = {0: 'Q235', 1: 'Q345'}


class GroundConstraint:
    """地面约束"""
    def __init__(self, bridge_length, grid_size=1.0):
        """
        属性含义说明：
            bridge_length：桥梁总长度，定义了顶推路径的范围
            grid_size=1.0：网格大小，将连续空间离散化为1米间隔的网格点
            grid_points：网格点数量，将桥梁长度按网格大小分割
            constraint_mask：布尔数组，标记每个网格点是否在约束区域内
        """
        self.bridge_length = bridge_length
        self.grid_size = grid_size
        self.grid_points = int(bridge_length / grid_size)
        self.constraint_mask = np.zeros(self.grid_points, dtype=bool)

    def add_constraint_region(self, start, end):
        """
            函数功能：添加地面约束区域
            将连续的约束区域映射到离散的网格上
            start_idx 和 end_idx：约束区域在网格中的起始和结束索引
            将约束区域内的所有网格点标记为 True，表示该位置不可用
        """
        start_idx = int(start / self.grid_size)
        end_idx = int(end / self.grid_size)
        self.constraint_mask[start_idx:end_idx + 1] = True

    def is_valid_position(self, position):
        """
            函数功能：检查位置是否在约束区域外
            检查给定的位置是否在可行区域
            grid_idx：将连续位置转换为离散网格索引
            返回 True 如果位置不在约束区域内
        """
        # 确保位置在有效范围内
        if position < 0 or position > self.bridge_length:
            return False

        # 当position等于bridge_length时，使用最后一个网格点的索引
        grid_idx = min(int(position / self.grid_size), self.grid_points - 1)
        return not self.constraint_mask[grid_idx]

    def get_penalty(self, position):
        """
            计算约束违反的惩罚值
            为遗传算法提供量化的约束违反程度
            如果位置可行，惩罚为0
            如果位置在约束区内，计算到最近可行点的距离作为惩罚值
            惩罚值越大，表示违反约束越严重
        """
        if self.is_valid_position(position):
            return 0.0
        else:
            # 计算到最近可行区域的距离作为惩罚
            grid_idx = int(position / self.grid_size)
            # 找到最近的可行网格点
            distances = []
            for i in range(self.grid_points):
                if not self.constraint_mask[i]:
                    dist = abs(i - grid_idx) * self.grid_size
                    distances.append(dist)
            return min(distances) if distances else self.bridge_length


class PierGeneticAlgorithm:
    def __init__(self, ground_constraint, pop_size=100, mutation_rate=0.2,
                 min_spacing=5.0, mutation_range=8.0, steel_prices=None,
                 steel_mutation_rate=0.1, weights=None, ref_values=None):
        """
        参数说明：
            ground_constraint：地面约束对象
            pop_size：种群大小
            mutation_rate：支墩位置的变异概率
            min_spacing：最小支墩间距 (m)
            mutation_range：位置变异范围 (m)
            steel_prices：钢材规格费用字典 {0: Q235单价, 1: Q345单价}
                          单位：元/墩（或用户自定，需与 ref_values.economic_cost 匹配）
            steel_mutation_rate：钢材类型的变异概率
            weights：各指标权重配置（None 时使用默认值）
            ref_values：各指标归一化参考值（None 时使用默认值）
        """
        self.ground_constraint = ground_constraint
        self.pop_size = pop_size
        self.mutation_rate = mutation_rate
        self.min_spacing = min_spacing
        self.mutation_range = mutation_range
        self.steel_prices = steel_prices if steel_prices is not None else {0: 5000.0, 1: 7000.0}
        self.steel_mutation_rate = steel_mutation_rate

        # 默认权重（越大越重要）
        self.weights = weights if weights is not None else {
            'spacing_std': 1.0,
            'spacing_deviation': 0.5,
            'min_spacing_penalty': 1.0,
            'constraint_penalty': 100.0,
            # 力学指标
            'max_positive_stress': 0.8,
            'max_negative_stress': 0.8,
            'vertical_deflection': 0.8,
            'lateral_offset': 0.6,
            'guide_beam_deflection': 0.7,
            'guide_beam_root_stress': 0.7,
            'max_pier_reaction': 0.6,
            'pier_tilt_settlement': 0.5,
            # 经济指标
            'economic_cost': 1.0,
        }

        # 默认归一化参考值（各指标的典型上限，用于无量纲化）
        self.ref_values = ref_values if ref_values is not None else {
            'spacing_std': 10.0,         # m
            'spacing_deviation': 10.0,   # m
            'constraint_penalty': 1.0,   # 惩罚已在原值里放大
            # 力学
            'max_positive_stress': 200.0,       # MPa
            'max_negative_stress': 200.0,       # MPa
            'vertical_deflection': 100.0,       # mm
            'lateral_offset': 20.0,             # mm
            'guide_beam_deflection': 150.0,     # mm
            'guide_beam_root_stress': 250.0,    # MPa
            'max_pier_reaction': 3000.0,        # kN
            'pier_tilt_settlement': 30.0,       # mm
            # 经济
            'economic_cost': 100000.0,          # 元
        }

    # =========================================================
    # 种群初始化
    # =========================================================
    def generate_initial_population(self, num_piers):
        """
            生成初始种群，每个个体为 dict：
            {'positions': [有序的支墩位置...], 'steel_type': 0|1}
        """
        population = []
        for _ in range(self.pop_size):
            individual = {
                'positions': self._generate_valid_positions(num_piers),
                'steel_type': random.choice([0, 1])
            }
            population.append(individual)
        return population

    def _generate_valid_positions(self, num_piers):
        """连续生成 num_piers 个互不冲突且避开约束区的支墩位置"""
        positions = []
        attempts = 0
        max_attempts = num_piers * 500  # 防死循环
        while len(positions) < num_piers and attempts < max_attempts:
            pos = random.uniform(0, self.ground_constraint.bridge_length)
            if self.ground_constraint.is_valid_position(pos):
                # 检查最小间距
                if all(abs(pos - p) >= self.min_spacing for p in positions):
                    positions.append(pos)
            attempts += 1
        # 如果试了很多次仍未凑齐，就用宽松条件补齐
        while len(positions) < num_piers:
            positions.append(self._generate_valid_position())
        return sorted(positions)

    def _generate_valid_position(self):
        """生成单个可行的支墩位置（无最小间距约束）"""
        while True:
            position = random.uniform(0, self.ground_constraint.bridge_length)
            if self.ground_constraint.is_valid_position(position):
                return position

    # =========================================================
    # 力学指标模拟（后续可替换接口调用）
    # =========================================================
    def _generate_mechanical_indicators(self, individual):
        """
        随机生成一组力学指标。
        Q345 钢材强度更高，因此应力/挠度/偏移等指标的上限设定得比 Q235 小，
        体现高强度钢材对结构行为的改善趋势。
        参数：
            individual: {'positions': [...], 'steel_type': 0|1}
        返回：
            dict，包含 8 项力学指标（单位与 ref_values 保持一致）
        """
        steel_type = individual['steel_type']
        positions = individual['positions']
        num_piers = len(positions)

        # 基本强度系数：Q235 ~1.0, Q345 ~1.5
        strength_factor = 1.0 if steel_type == 0 else 1.55
        # 支墩越多，梁体受力越均匀（挠度/应力趋小）
        pier_factor = max(0.5, 1.0 - (num_piers - 3) * 0.05)

        # 桥梁长度
        L = self.ground_constraint.bridge_length

        # 各指标的随机范围（Q235 基准上限）
        upper = {
            'max_positive_stress': 210.0 / strength_factor,
            'max_negative_stress': 210.0 / strength_factor,
            'vertical_deflection': max(30.0, L * 0.35) / pier_factor,    # 按跨长粗略估计
            'lateral_offset': 25.0 / pier_factor,
            'guide_beam_deflection': max(20.0, L * 0.25) / pier_factor,
            'guide_beam_root_stress': 260.0 / strength_factor,
            'max_pier_reaction': max(500.0, L * 30.0) / pier_factor,
            'pier_tilt_settlement': 35.0 / pier_factor,
        }
        lower = {
            'max_positive_stress': 20.0,
            'max_negative_stress': 20.0,
            'vertical_deflection': 5.0,
            'lateral_offset': 1.0,
            'guide_beam_deflection': 5.0,
            'guide_beam_root_stress': 30.0,
            'max_pier_reaction': 100.0,
            'pier_tilt_settlement': 1.0,
        }

        indicators = {}
        for key in upper:
            lo = min(lower[key], upper[key])
            hi = max(lower[key], upper[key])
            indicators[key] = random.uniform(lo, hi)

        return indicators

    # =========================================================
    # 经济指标计算
    # =========================================================
    def _calculate_economic_cost(self, individual):
        """临时支墩总费用 = 支墩数量 × 所选钢材的规格费用"""
        num_piers = len(individual['positions'])
        steel_type = individual['steel_type']
        unit_price = self.steel_prices.get(steel_type, 5000.0)
        return num_piers * unit_price

    # =========================================================
    # 适应度函数
    # =========================================================
    def fitness_function(self, individual):
        """
            综合适应度（越小越好）：
            适应度 = 权重 × (指标值 / 参考值) 之和
            指标构成：
                (1) 原有几何/约束指标
                (2) 8 项力学指标
                (3) 经济指标
        """
        positions = np.array(individual['positions'])

        # ---------- (1) 原有几何/约束指标 ----------
        spacings = np.diff(positions)
        spacing_std = float(np.std(spacings)) if len(spacings) > 0 else 0.0

        # 最小间距惩罚
        min_spacing_penalty = 0.0
        for spacing in spacings:
            if spacing < self.min_spacing:
                min_spacing_penalty += (self.min_spacing - spacing) * 100.0

        # 约束违反惩罚
        constraint_penalty = 0.0
        for pos in individual['positions']:
            constraint_penalty += self.ground_constraint.get_penalty(pos)

        # 理想间距偏差
        if len(individual['positions']) > 0:
            ideal_spacing = self.ground_constraint.bridge_length / (len(individual['positions']) + 1)
            spacing_deviation = float(np.sum(np.abs(spacings - ideal_spacing)) / len(spacings)) \
                if len(spacings) > 0 else ideal_spacing
        else:
            spacing_deviation = 0.0

        # ---------- (2) 力学指标 ----------
        mech = self._generate_mechanical_indicators(individual)

        # ---------- (3) 经济指标 ----------
        economic_cost = self._calculate_economic_cost(individual)

        # ---------- 加权求和（各指标除以参考值做无量纲化） ----------
        fitness = 0.0

        def add_item(key, value):
            nonlocal fitness
            ref = max(self.ref_values.get(key, 1.0), 1e-9)
            fitness += self.weights.get(key, 0.0) * (value / ref)

        add_item('spacing_std', spacing_std)
        add_item('spacing_deviation', spacing_deviation)
        fitness += self.weights.get('min_spacing_penalty', 1.0) * min_spacing_penalty  # 本身已放大
        add_item('constraint_penalty', constraint_penalty)

        for k, v in mech.items():
            add_item(k, v)

        add_item('economic_cost', economic_cost)

        return fitness

    # =========================================================
    # 交叉 & 变异
    # =========================================================
    def crossover(self, parent1, parent2):
        """
            两点交叉（针对 positions 部分），steel_type 从父代中随机继承。
            child1.steel_type 以 0.5 概率取 parent1.steel_type 或 parent2.steel_type，
            child2.steel_type 取另一个（保证两个 child 一个来自每个父代）。
        """
        p1_pos = parent1['positions']
        p2_pos = parent2['positions']

        # positions 部分用较短父代的长度做交叉点（防止越界）
        min_len = min(len(p1_pos), len(p2_pos))
        if min_len < 2:
            child1_pos = p1_pos.copy()
            child2_pos = p2_pos.copy()
        else:
            cp = random.randint(1, min_len - 1)
            child1_pos = p1_pos[:cp] + p2_pos[cp:]
            child2_pos = p2_pos[:cp] + p1_pos[cp:]
            # 去重、排序
            child1_pos = sorted(list(set(child1_pos)))
            child2_pos = sorted(list(set(child2_pos)))

            # 长度修复
            target_len = len(p1_pos)
            while len(child1_pos) < target_len:
                child1_pos.append(self._generate_valid_position())
                child1_pos = sorted(list(set(child1_pos)))
            while len(child2_pos) < len(p2_pos):
                child2_pos.append(self._generate_valid_position())
                child2_pos = sorted(list(set(child2_pos)))
            if len(child1_pos) > target_len:
                child1_pos = child1_pos[:target_len]
            if len(child2_pos) > len(p2_pos):
                child2_pos = child2_pos[:len(p2_pos)]

        # steel_type 遗传
        if random.random() < 0.5:
            child1_steel = parent1['steel_type']
            child2_steel = parent2['steel_type']
        else:
            child1_steel = parent2['steel_type']
            child2_steel = parent1['steel_type']

        return {'positions': sorted(child1_pos), 'steel_type': child1_steel}, \
               {'positions': sorted(child2_pos), 'steel_type': child2_steel}

    def mutate(self, individual):
        """
            变异：positions 部分实数扰动（同原逻辑）；
                  steel_type 部分以 steel_mutation_rate 概率翻转 0 ↔ 1。
        """
        mutated_positions = individual['positions'].copy()
        for i in range(len(mutated_positions)):
            if random.random() < self.mutation_rate:
                new_pos = mutated_positions[i] + random.uniform(-self.mutation_range, self.mutation_range)
                new_pos = max(0.0, min(new_pos, self.ground_constraint.bridge_length))
                if self.ground_constraint.is_valid_position(new_pos):
                    mutated_positions[i] = new_pos
                else:
                    mutated_positions[i] = self._generate_valid_position()

        mutated_steel = individual['steel_type']
        if random.random() < self.steel_mutation_rate:
            mutated_steel = 1 - mutated_steel  # 0 ↔ 1 翻转

        return {'positions': sorted(mutated_positions), 'steel_type': mutated_steel}


# =========================================================
# 顶层优化函数
# =========================================================
def optimize_pier_locations(bridge_length, num_piers, constraint_regions,
                            pop_size=100, mutation_rate=0.2, min_spacing=5.0,
                            max_generations=100, mutation_range=8.0,
                            steel_prices=None, steel_mutation_rate=0.1):
    """完整的支墩位置 + 钢材类型优化"""
    # 初始化约束系统
    ground_constraint = GroundConstraint(bridge_length)
    for region in constraint_regions:
        ground_constraint.add_constraint_region(*region)

    # 初始化遗传算法
    ga = PierGeneticAlgorithm(ground_constraint, pop_size, mutation_rate, min_spacing,
                              mutation_range, steel_prices, steel_mutation_rate)

    # 生成初始种群
    population = ga.generate_initial_population(num_piers)

    # 遗传算法迭代
    best_individual = None
    best_fitness = float('inf')

    # 保存初始最优解
    initial_fitness_scores = [ga.fitness_function(ind) for ind in population]
    initial_best_idx = np.argmin(initial_fitness_scores)
    best_fitness = initial_fitness_scores[initial_best_idx]
    best_individual = {
        'positions': population[initial_best_idx]['positions'].copy(),
        'steel_type': population[initial_best_idx]['steel_type']
    }

    for generation in range(max_generations):
        # 评估适应度
        fitness_scores = [ga.fitness_function(ind) for ind in population]

        # 精英保留：保留当前最优个体
        elite_idx = int(np.argmin(fitness_scores))
        elite = {
            'positions': population[elite_idx]['positions'].copy(),
            'steel_type': population[elite_idx]['steel_type']
        }
        new_population = [elite]

        # 轮盘赌选择
        total_fitness = sum(1.0 / (score + 1e-10) for score in fitness_scores)
        selection_probs = [(1.0 / (score + 1e-10)) / total_fitness for score in fitness_scores]

        # 生成新种群
        while len(new_population) < ga.pop_size:
            parent1_idx = int(np.random.choice(range(ga.pop_size), p=selection_probs))
            parent2_idx = int(np.random.choice(range(ga.pop_size), p=selection_probs))

            child1, child2 = ga.crossover(population[parent1_idx], population[parent2_idx])

            child1 = ga.mutate(child1)
            child2 = ga.mutate(child2)

            new_population.append(child1)
            if len(new_population) < ga.pop_size:
                new_population.append(child2)

        population = new_population

        # 更新全局最优解
        current_best_idx = int(np.argmin([ga.fitness_function(ind) for ind in population]))
        current_best_fitness = ga.fitness_function(population[current_best_idx])
        if current_best_fitness < best_fitness:
            best_fitness = current_best_fitness
            best_individual = {
                'positions': population[current_best_idx]['positions'].copy(),
                'steel_type': population[current_best_idx]['steel_type']
            }

        # 每 10 代输出一次信息
        if generation % 10 == 0:
            print(f"第 {generation} 代，最佳适应度: {best_fitness:.6f}，"
                  f"最优钢材类型: {STEEL_TYPES[best_individual['steel_type']]}")

    return best_individual, best_fitness


def validate_pier_locations(locations, constraint_regions, bridge_length, min_spacing=5.0):
    """
    验证支墩位置是否满足所有约束条件
    """
    # 检查是否在桥梁范围内
    in_bounds = all(0 <= loc <= bridge_length for loc in locations)

    # 检查是否避开约束区域
    avoid_constraint = True
    for loc in locations:
        for start, end in constraint_regions:
            if start <= loc <= end:
                avoid_constraint = False
                break

    # 检查最小间距
    min_spacing_valid = all(
        locations[i + 1] - locations[i] >= min_spacing
        for i in range(len(locations) - 1)
    ) if len(locations) >= 2 else True

    # 检查位置是否有序
    is_sorted = all(locations[i] <= locations[i + 1] for i in range(len(locations) - 1)) \
        if len(locations) >= 2 else True

    # 打印验证结果
    print("\n===== 支墩位置验证结果 =====")
    print(f"在桥梁范围内:     {'是' if in_bounds else '否'}")
    print(f"避开约束区域:     {'是' if avoid_constraint else '否'}")
    print(f"最小间距满足:     {'是' if min_spacing_valid else '否'}")
    print(f"位置有序:         {'是' if is_sorted else '否'}")
    print(f"所有约束满足:     {'是' if (in_bounds and avoid_constraint and min_spacing_valid and is_sorted) else '否'}")

    # 打印约束区域与支墩位置分布
    print("\n约束区域分布：")
    for i, (start, end) in enumerate(constraint_regions):
        print(f"  约束区域 {i + 1}: {start:.1f} m - {end:.1f} m")

    print("\n支墩位置明细：")
    for i, loc in enumerate(locations):
        near_constraint = ""
        for start, end in constraint_regions:
            if abs(loc - start) < 2 or abs(loc - end) < 2:
                near_constraint = f"  (靠近约束区域: {start:.1f} - {end:.1f} m)"
                break
        print(f"  支墩 {i + 1}: {loc:.2f} m{near_constraint}")


# =========================================================
# 用户输入
# =========================================================
def get_user_inputs():
    """获取用户输入的算法参数"""
    print("=" * 55)
    print("     桥梁顶推临时支墩位置 + 钢材类型优化算法")
    print("=" * 55)
    print("请输入以下参数：\n")

    # ---------- 桥梁参数 ----------
    while True:
        try:
            bridge_length = float(input("1. 桥梁总长度 (m): "))
            if bridge_length > 0:
                break
            print("错误：桥梁长度必须大于 0")
        except ValueError:
            print("错误：请输入有效的数字")

    while True:
        try:
            num_piers = int(input("2. 支墩数量: "))
            if num_piers > 0:
                break
            print("错误：支墩数量必须大于 0")
        except ValueError:
            print("错误：请输入有效的整数")

    while True:
        try:
            num_constraints = int(input("3. 约束区域数量: "))
            if num_constraints >= 0:
                break
            print("错误：约束区域数量不能为负数")
        except ValueError:
            print("错误：请输入有效的整数")

    constraint_regions = []
    for i in range(num_constraints):
        print(f"\n约束区域 {i + 1}:")
        while True:
            try:
                start = float(input(f"  起始位置 (m): "))
                end = float(input(f"  结束位置 (m): "))
                if 0 <= start < end <= bridge_length:
                    constraint_regions.append((start, end))
                    break
                print("错误：约束区域必须在桥梁范围内且起始位置 < 结束位置")
            except ValueError:
                print("错误：请输入有效的数字")

    # ---------- 钢材价格 ----------
    print("\n===== 钢材规格费用（用于经济指标计算） =====")
    print("说明：规格费用指单个临时支墩采用该钢材的综合费用（元/墩）")
    while True:
        try:
            price_q235 = float(input("4. Q235 规格费用 (元/墩): "))
            if price_q235 > 0:
                break
            print("错误：费用必须大于 0")
        except ValueError:
            print("错误：请输入有效的数字")

    while True:
        try:
            price_q345 = float(input("5. Q345 规格费用 (元/墩): "))
            if price_q345 > 0:
                break
            print("错误：费用必须大于 0")
        except ValueError:
            print("错误：请输入有效的数字")

    steel_prices = {0: price_q235, 1: price_q345}

    # ---------- 遗传算法参数 ----------
    print("\n===== 遗传算法参数 =====")

    while True:
        try:
            pop_size = int(input("6. 种群大小 (建议 50-200): "))
            if pop_size > num_piers:
                break
            print("错误：种群大小必须大于支墩数量")
        except ValueError:
            print("错误：请输入有效的整数")

    while True:
        try:
            mutation_rate = float(input("7. 支墩位置变异率 (建议 0.1-0.3): "))
            if 0 <= mutation_rate <= 1:
                break
            print("错误：变异率必须在 0 到 1 之间")
        except ValueError:
            print("错误：请输入有效的数字")

    while True:
        try:
            steel_mutation_rate = float(input("8. 钢材类型变异率 (建议 0.05-0.2): "))
            if 0 <= steel_mutation_rate <= 1:
                break
            print("错误：变异率必须在 0 到 1 之间")
        except ValueError:
            print("错误：请输入有效的数字")

    while True:
        try:
            min_spacing = float(input("9. 最小支墩间距 (m): "))
            if min_spacing > 0:
                break
            print("错误：最小间距必须大于 0")
        except ValueError:
            print("错误：请输入有效的数字")

    while True:
        try:
            max_generations = int(input("10. 最大迭代代数 (建议 100-500): "))
            if max_generations > 0:
                break
            print("错误：最大迭代代数必须大于 0")
        except ValueError:
            print("错误：请输入有效的整数")

    while True:
        try:
            mutation_range = float(input("11. 变异范围 (m, 建议 5-10): "))
            if mutation_range > 0:
                break
            print("错误：变异范围必须大于 0")
        except ValueError:
            print("错误：请输入有效的数字")

    return {
        'bridge_length': bridge_length,
        'num_piers': num_piers,
        'constraint_regions': constraint_regions,
        'pop_size': pop_size,
        'mutation_rate': mutation_rate,
        'steel_mutation_rate': steel_mutation_rate,
        'min_spacing': min_spacing,
        'max_generations': max_generations,
        'mutation_range': mutation_range,
        'steel_prices': steel_prices,
    }


# =========================================================
# 主流程
# =========================================================
if __name__ == '__main__':
    inputs = get_user_inputs()

    bridge_length = inputs['bridge_length']
    num_piers = inputs['num_piers']
    constraint_regions = inputs['constraint_regions']
    pop_size = inputs['pop_size']
    mutation_rate = inputs['mutation_rate']
    steel_mutation_rate = inputs['steel_mutation_rate']
    min_spacing = inputs['min_spacing']
    max_generations = inputs['max_generations']
    mutation_range = inputs['mutation_range']
    steel_prices = inputs['steel_prices']

    print("\n===== 优化参数确认 =====")
    print(f"桥梁长度:       {bridge_length} m")
    print(f"支墩数量:       {num_piers}")
    print(f"约束区域数量:   {len(constraint_regions)}")
    for i, (start, end) in enumerate(constraint_regions):
        print(f"  约束区域 {i + 1}: {start:.1f} - {end:.1f} m")
    print(f"Q235 规格费用:  {steel_prices[0]} 元/墩")
    print(f"Q345 规格费用: {steel_prices[1]} 元/墩")
    print(f"种群大小:       {pop_size}")
    print(f"位置变异率:     {mutation_rate}")
    print(f"钢材变异率:     {steel_mutation_rate}")
    print(f"最小间距:       {min_spacing} m")
    print(f"最大迭代代数:   {max_generations}")
    print(f"变异范围:       {mutation_range} m")
    print("\n开始优化支墩位置 + 钢材类型...\n")

    best_individual, fitness = optimize_pier_locations(
        bridge_length, num_piers, constraint_regions,
        pop_size, mutation_rate, min_spacing, max_generations, mutation_range,
        steel_prices, steel_mutation_rate
    )

    print("\n" + "=" * 55)
    print("   优化完成！")
    print("=" * 55)
    best_positions = best_individual['positions']
    best_steel = best_individual['steel_type']
    best_cost = len(best_positions) * steel_prices[best_steel]

    print(f"最优钢材类型:   {STEEL_TYPES[best_steel]}")
    print(f"最优支墩位置:   {[round(loc, 2) for loc in best_positions]}")
    print(f"综合适应度:     {fitness:.6f}")
    print(f"临时支墩总费用: {best_cost:.2f} 元")

    # 验证位置
    validate_pier_locations(best_positions, constraint_regions, bridge_length, min_spacing)
