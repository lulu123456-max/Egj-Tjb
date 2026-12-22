# -*- coding: utf-8 -*-
"""图像像素坐标与工程坐标的仿射变换。

正式合作开发版使用两控制点仿射标定：
    x = sx * u + dx
    y = sy * v + dy
其中 (u, v) 为图纸像素坐标，(x, y) 为工程平面坐标，单位 m。
"""

import math


class AffineTransformer:
    """两控制点仿射变换器。"""

    def __init__(self, sx=1.0, sy=-1.0, dx=0.0, dy=0.0):
        self.sx = float(sx)
        self.sy = float(sy)
        self.dx = float(dx)
        self.dy = float(dy)

    @classmethod
    def from_control_points(cls, img_pts, world_pts):
        """由两组控制点生成变换器。

        img_pts: [(u1, v1), (u2, v2)]
        world_pts: [(x1, y1), (x2, y2)]
        """
        if len(img_pts) != 2 or len(world_pts) != 2:
            raise ValueError("仿射标定需要且仅需要 2 个控制点")

        (u1, v1), (u2, v2) = img_pts
        (x1, y1), (x2, y2) = world_pts
        if abs(u2 - u1) < 1e-9 or abs(v2 - v1) < 1e-9:
            raise ValueError("两个控制点在图像上不能处于同一行或同一列")
        if abs(x2 - x1) < 1e-9 or abs(y2 - y1) < 1e-9:
            raise ValueError(
                "两个控制点的工程坐标 X、Y 均不能相同，否则仿射变换不可逆")

        sx = (x2 - x1) / (u2 - u1)
        sy = (y2 - y1) / (v2 - v1)
        dx = x1 - sx * u1
        dy = y1 - sy * v1
        return cls(sx, sy, dx, dy)

    def to_world(self, u, v):
        """图像像素坐标 -> 工程坐标。"""
        return (self.sx * u + self.dx, self.sy * v + self.dy)

    def to_image(self, x, y):
        """工程坐标 -> 图像像素坐标。"""
        if abs(self.sx) < 1e-12 or abs(self.sy) < 1e-12:
            raise ValueError("仿射参数无效，无法反算图像坐标")
        return ((x - self.dx) / self.sx, (y - self.dy) / self.sy)

    def scale(self):
        """返回 X/Y 方向比例尺，单位 m/px。"""
        return abs(self.sx), abs(self.sy)

    def scale_m_per_px(self):
        return self.scale()

    def determinant(self):
        return self.sx * self.sy

    def is_valid(self):
        return abs(self.determinant()) > 1e-12

    def to_dict(self):
        return {
            "sx": self.sx,
            "sy": self.sy,
            "dx": self.dx,
            "dy": self.dy,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(data["sx"], data["sy"], data["dx"], data["dy"])
