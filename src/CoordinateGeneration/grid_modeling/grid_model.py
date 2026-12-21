# -*- coding: utf-8 -*-
"""二值栅格场地模型。

约定：
- permission = 0：可行，允许布墩；
- permission = 1：禁布，不允许布墩；
- 栅格索引 (i, j)：i 为列号，沿工程 X 方向；j 为行号，沿工程 Y 方向；
- 行优先存储：idx = j * ncols + i。
"""

import json
import math
import random

from .affine import AffineTransformer


class GridModel:
    """施工场地栅格模型。"""

    def __init__(self, x0, y0, width, height, grid_size=0.5):
        self.x0 = float(x0)
        self.y0 = float(y0)
        self.width = float(width)
        self.height = float(height)
        self.grid_size = float(grid_size)
        if self.grid_size <= 0:
            raise ValueError("栅格尺寸必须大于 0")

        self.ncols = int(math.ceil(self.width / self.grid_size))
        self.nrows = int(math.ceil(self.height / self.grid_size))
        self.permission = [0] * (self.ncols * self.nrows)

        self.affine = None
        self.push_direction_deg = 0.0
        # 永久墩（既有永久支承）坐标列表，元素为 (x, y) 工程坐标。
        # 由 UI 标记录入（决策 D12），随栅格约束文件保存，作为双层编码固定点输入。
        self.permanent_piers: list[tuple[float, float]] = []

    # ---------------- 永久墩 ----------------
    def add_permanent_pier(self, x, y):
        """新增一个永久墩（工程坐标），返回是否成功新增。

        与已有永久墩按 mm 精度去重，避免重复点击产生重复点。
        """
        x, y = float(x), float(y)
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("永久墩坐标必须是有限数字")
        if any(round(px, 3) == round(x, 3) and round(py, 3) == round(y, 3)
               for px, py in self.permanent_piers):
            return False
        self.permanent_piers.append((x, y))
        return True

    def remove_permanent_pier(self, x, y):
        """删除最接近 (x, y) 的永久墩（mm 精度命中），返回是否删除成功。"""
        rx, ry = round(float(x), 3), round(float(y), 3)
        for index, (px, py) in enumerate(self.permanent_piers):
            if round(px, 3) == rx and round(py, 3) == ry:
                self.permanent_piers.pop(index)
                return True
        return False

    def clear_permanent_piers(self):
        self.permanent_piers = []

    def permanent_piers_dict(self):
        """返回可直接喂给 _normalize_piers 的 dict 列表（带 permanent 类型）。"""
        return [
            {"x": round(float(x), 6), "y": round(float(y), 6),
             "pier_type": "permanent"}
            for x, y in self.permanent_piers
        ]

    # ---------------- 坐标映射 ----------------
    def cell_center_world(self, i, j):
        return (self.x0 + (i + 0.5) * self.grid_size,
                self.y0 + (j + 0.5) * self.grid_size)

    def world_to_cell(self, x, y):
        return (int(math.floor((x - self.x0) / self.grid_size)),
                int(math.floor((y - self.y0) / self.grid_size)))

    def in_bounds(self, i, j):
        return 0 <= i < self.ncols and 0 <= j < self.nrows

    # ---------------- 禁布 / 可行标记 ----------------
    def set_cell(self, i, j, forbidden):
        if self.in_bounds(i, j):
            self.permission[j * self.ncols + i] = 1 if forbidden else 0

    def is_forbidden(self, i, j):
        if not self.in_bounds(i, j):
            return True
        return self.permission[j * self.ncols + i] == 1

    def is_world_forbidden(self, x, y):
        return self.is_forbidden(*self.world_to_cell(x, y))

    def mark_world_point(self, x, y, forbidden):
        i, j = self.world_to_cell(x, y)
        self.set_cell(i, j, forbidden)
        return i, j

    def forbidden_cells(self):
        out = []
        for j in range(self.nrows):
            for i in range(self.ncols):
                if self.permission[j * self.ncols + i] == 1:
                    out.append([i, j])
        return out

    def feasible_cells(self):
        out = []
        for j in range(self.nrows):
            for i in range(self.ncols):
                if self.permission[j * self.ncols + i] == 0:
                    out.append([i, j])
        return out

    def clear_marks(self):
        self.permission = [0] * (self.ncols * self.nrows)

    def stats(self):
        total = self.ncols * self.nrows
        forbidden = sum(self.permission)
        return {
            "total": total,
            "forbidden": forbidden,
            "feasible": total - forbidden,
            "ratio": forbidden / total if total else 0.0,
        }

    # ---------------- 生成即修复 ----------------
    def repair_point(self, x, y, max_radius=30):
        """禁区点修复到最近可行栅格中心；可行点保持原坐标。

        可行点不吸附到栅格中心，避免同一染色体重复评价时发生漂移。
        """
        i, j = self.world_to_cell(x, y)
        i = max(0, min(self.ncols - 1, i))
        j = max(0, min(self.nrows - 1, j))

        if not self.is_forbidden(i, j):
            return (x, y)

        for radius in range(1, max_radius + 1):
            candidates = []
            for di in range(-radius, radius + 1):
                for dj in range(-radius, radius + 1):
                    if max(abs(di), abs(dj)) != radius:
                        continue
                    ii, jj = i + di, j + dj
                    if self.in_bounds(ii, jj) and not self.is_forbidden(ii, jj):
                        candidates.append((ii, jj))
            if candidates:
                best = min(
                    candidates,
                    key=lambda c: (c[0] - i) ** 2 + (c[1] - j) ** 2,
                )
                return self.cell_center_world(*best)
        return None

    # ---------------- 随机候选点位 ----------------
    def random_points(self, n, min_spacing=10.0, max_try=5000):
        feasible = self.feasible_cells()
        if not feasible:
            return []

        points = []
        for _ in range(max_try):
            if len(points) >= n:
                break
            i, j = random.choice(feasible)
            point = self.cell_center_world(i, j)
            if all(math.hypot(point[0] - q[0], point[1] - q[1]) >= min_spacing
                   for q in points):
                points.append(point)
        return points

    # ---------------- 组合候选点位 ----------------
    def combination_candidate_points(
            self, y_amp=15.8, min_spacing=None, min_x_count=3,
            max_x_count=8, max_try=500):
        """按“X 等间距点 × Y 两个相反数”组合生成临时墩坐标。

        生成步骤：
        1. x 方向随机生成若干个点，相邻点的 x 间距完全相同；
        2. y 方向取输入幅值 a，生成一对互为相反数的值 ±a
           （关于 y=0 对称，桥轴居中），两排临时墩分列桥梁两侧；
        3. x、y 做笛卡尔积，得到临时墩坐标。

        参数：
        - y_amp：用户输入的输出 y 幅值（m），默认 15.8，生成 ±y_amp；
          不再随机生成，由界面输入框传入。

        约束：
        - x 等间距不小于 min_spacing（通过限制点数保证）；
        - y 两值为 -a 与 +a，间距为 2a，须不小于 min_spacing，
          即 a >= min_spacing / 2；
        - ±a 必须都落在场地的 y 取值范围内，因此场地须横跨 y=0，
          且可用半宽不小于 y_amp；
        - 所有组合点均避开禁布栅格，否则整体重试。

        返回点列表 [(x, y), ...]，先按 x、再按 y 排序；
        y_amp 不满足约束、场地不横跨 y=0 或可用半宽不足时返回 []。
        """
        y_amp = abs(float(y_amp))
        min_spacing = float(
            min_spacing if min_spacing is not None else self.grid_size * 4)
        min_x_count = max(2, int(min_x_count))
        max_x_count = max(min_x_count, int(max_x_count))
        max_try = max(1, int(max_try))

        # 内缩半个栅格，避免边界点落到栅格外被误判为禁区。
        margin = self.grid_size * 0.5
        x_min = self.x0 + margin
        x_max = self.x0 + self.width - margin
        y_min = self.y0 + margin
        y_max = self.y0 + self.height - margin

        # y 两值互为相反数 ±a，故场地须横跨 y=0。
        # 可用半宽 a 的上限：正负两侧都不能越出 [y_min, y_max]。
        a_limit = min(-y_min, y_max)
        a_min = min_spacing / 2.0  # 保证两值间距 2a >= min_spacing
        if x_max <= x_min or a_limit < a_min - 1e-9:
            return []
        # 用户输入的幅值须同时满足：2a >= min_spacing 且 ±a 落在场地内。
        if y_amp < a_min - 1e-9 or y_amp > a_limit + 1e-9:
            return []

        # 等间距覆盖 [x_min, x_max]；间距须不小于 min_spacing。
        feasible_counts = [
            n for n in range(min_x_count, max_x_count + 1)
            if (x_max - x_min) / (n - 1) >= min_spacing - 1e-9
        ]
        if not feasible_counts:
            return []

        for _ in range(max_try):
            x_count = random.choice(feasible_counts)
            step = (x_max - x_min) / (x_count - 1)
            xs = [x_min + k * step for k in range(x_count)]

            # 直接使用用户输入的幅值 y_amp，得到对称的两个 y 值 ±a。
            ys = [-y_amp, y_amp]

            points = [(x, y) for x in xs for y in ys]
            if all(not self.is_world_forbidden(px, py) for px, py in points):
                return points

        return []

    # ---------------- 顶推方向 ----------------

    # ---------------- 顶推方向 ----------------
    def push_dir_radians(self):
        return math.radians(self.push_direction_deg)

    def project_along_push(self, x, y):
        """工程坐标 -> (沿顶推方向里程, 横向偏距)。"""
        angle = self.push_dir_radians()
        dx, dy = x - self.x0, y - self.y0
        return (dx * math.cos(angle) + dy * math.sin(angle),
                -dx * math.sin(angle) + dy * math.cos(angle))

    def world_from_mile_lat(self, mileage, lateral):
        """(里程, 横向偏距) -> 工程坐标。"""
        angle = self.push_dir_radians()
        return (self.x0 + mileage * math.cos(angle) - lateral * math.sin(angle),
                self.y0 + mileage * math.sin(angle) + lateral * math.cos(angle))

    # ---------------- 序列化 ----------------
    def to_dict(self, meta=None):
        data = {
            "type": "grid_constraint",
            "version": 3,  # v3 增 permanent_piers（可选，load 兼容 v2 旧文件）
            "grid_size": self.grid_size,
            "origin": [self.x0, self.y0],
            "size": [self.width, self.height],
            "ncols": self.ncols,
            "nrows": self.nrows,
            "forbidden": self.forbidden_cells(),
            "push_direction_deg": self.push_direction_deg,
            "permanent_piers": [[round(float(x), 6), round(float(y), 6)]
                                for x, y in self.permanent_piers],
            "affine": self.affine.to_dict() if self.affine else None,
            "stats": self.stats(),
        }
        if meta:
            data["meta"] = meta
        return data

    def save(self, path, meta=None):
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(self.to_dict(meta), fp, ensure_ascii=False, indent=2)

    @classmethod
    def load(cls, path):
        with open(path, "r", encoding="utf-8") as fp:
            data = json.load(fp)

        model = cls(
            data["origin"][0],
            data["origin"][1],
            data["size"][0],
            data["size"][1],
            data.get("grid_size", 0.5),
        )
        model.ncols = data["ncols"]
        model.nrows = data["nrows"]
        model.permission = [0] * (model.ncols * model.nrows)
        for i, j in data.get("forbidden", []):
            model.set_cell(i, j, True)
        model.push_direction_deg = data.get("push_direction_deg", 0.0)
        for point in data.get("permanent_piers", []):
            model.add_permanent_pier(point[0], point[1])
        if data.get("affine"):
            model.affine = AffineTransformer.from_dict(data["affine"])
        return model
