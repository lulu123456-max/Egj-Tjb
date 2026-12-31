# -*- coding: utf-8 -*-
"""二值栅格场地模型。

约定：
- permission = 0：可行，允许布墩；
- permission = 1：禁布，不允许布墩；
- 栅格索引 (i, j)：i 为列号，沿工程 X 方向；j 为行号，沿工程 Y 方向；
- 行优先存储：idx = j * ncols + i。
"""

import bisect
import json
import math
import random

from .affine import AffineTransformer


def normalize_permanent_piers(permanent_piers):
    """把永久墩坐标统一成 ``[(x, y), ...]``（支持 dict 与二元组）。"""
    result = []
    for item in permanent_piers or []:
        if isinstance(item, dict):
            result.append((float(item["x"]), float(item["y"])))
        else:
            result.append((float(item[0]), float(item[1])))
    return result


def permanent_forbidden_x_bands(ys, min_spacing, permanent_piers,
                                tol=1e-4, safety=1e-3):
    """计算给定 y 排上永久墩导致的禁用 x 区间（合并重叠）。

    对某排 y 与永久墩 (px, py)，欧氏距离 < min_spacing 等价于
    ``|x - px| < sqrt(min_spacing^2 - (y - py)^2)``（仅当
    ``|y - py| < min_spacing`` 时存在禁用区间）。禁用区间向外放宽
    ``safety``（1 mm），使可用端点与永久墩的距离略大于阈值，避免
    浮点误差导致端点在 ``check_layout`` / 导出校验中被误判冲突。
    """
    min_spacing = float(min_spacing)
    bands = []
    for y in ys:
        for px, py in normalize_permanent_piers(permanent_piers):
            dy = float(y) - py
            if abs(dy) >= min_spacing - tol:
                continue
            half = math.sqrt(max(0.0, min_spacing ** 2 - dy ** 2)) + safety
            if half > 0:
                bands.append((px - half, px + half))
    merged = []
    for lo, hi in sorted(bands):
        if merged and lo <= merged[-1][1] + tol:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def available_x_intervals(x_lo, x_hi, forbidden_bands, tol=1e-4):
    """从 ``[x_lo, x_hi]`` 中剔除禁用区间，返回可用 x 区间列表。"""
    x_lo, x_hi = float(x_lo), float(x_hi)
    if x_hi <= x_lo + tol:
        return []
    result = []
    cursor = x_lo
    for lo, hi in sorted(forbidden_bands):
        if hi <= cursor + tol or lo >= x_hi - tol:
            continue
        seg_end = min(x_hi, max(cursor, lo))
        if seg_end - cursor > tol:
            result.append((cursor, seg_end))
        cursor = max(cursor, min(x_hi, hi))
        if cursor >= x_hi - tol:
            return result
    if x_hi - cursor > tol:
        result.append((cursor, x_hi))
    return result


def anchor_x_columns(permanent_piers, tol=1e-6):
    """把永久墩按 x 聚合成「墩列」，返回排序去重后的锚点 x 列表。

    同一 x 上不同 y 的多个永久墩属于同一列，在顶推方向（x 轴）上
    共享同一个支承锚点；其全部 y 坐标仍参与欧氏最小间距校验。
    """
    xs = sorted(x for x, _ in normalize_permanent_piers(permanent_piers))
    cols = []
    for x in xs:
        if not cols or abs(x - cols[-1]) > tol:
            cols.append(x)
    return cols


def anchor_bounds(x_lo, x_hi, perm_x_cols, tol=1e-6):
    """构造锚点序列 ``[x_lo] + 永久墩列 + [x_hi]``。

    边界与永久墩重合时去重，避免零宽段。
    """
    anchors = [float(x_lo)]
    for x in perm_x_cols:
        x = float(x)
        if x > anchors[-1] + tol and x < float(x_hi) - tol:
            anchors.append(x)
    anchors.append(float(x_hi))
    return anchors


def anchor_segment_counts(anchors, d_target, min_spacing, tol=1e-9):
    """按目标间距 ``d_target`` 计算每个锚点段的整数等分数与段内间距。

    对段宽 ``w = hi - lo``，取 ``k = round(w / d_target)``；若段内间距
    ``w / k < min_spacing`` 则递减 ``k``，直到满足最小间距或 ``k = 1``
    （该段过窄，不布临时墩）。
    """
    counts, spacings = [], []
    d_target = float(d_target)
    min_spacing = float(min_spacing)
    for lo, hi in zip(anchors, anchors[1:]):
        w = float(hi) - float(lo)
        if w <= tol:
            counts.append(1)
            spacings.append(0.0)
            continue
        k = max(1, int(round(w / d_target)))
        while k > 1 and w / k + tol < min_spacing:
            k -= 1
        counts.append(k)
        spacings.append(w / k)
    return counts, spacings


def anchor_candidate_xs(anchors, counts):
    """按各段等分数生成临时墩 x 序列（不含锚点本身）。

    段内点为 ``lo + j * (hi - lo) / k, j = 1..k-1``，因此锚点（永久墩）
    与相邻临时墩的纵向间距恰好等于该段间距，全线支承间距连续均匀。
    """
    xs = []
    for (lo, hi), k in zip(zip(anchors, anchors[1:]), counts):
        if k <= 1:
            continue
        step = (float(hi) - float(lo)) / k
        xs.extend(lo + j * step for j in range(1, k))
    return xs


def uniform_spacing_ratios(counts):
    """按段基因 ``counts`` 生成等分间距比例 ``ratios``。

    返回值按段分组，第 ``i`` 段是长度 ``k_i`` 的元组，元素恒为 ``1/k_i``。
    与 :func:`anchor_candidate_xs` 完全等价：``ratios`` 的最后一个元素表示
    末个临时墩到该段右锚点的闭合间隔，故长度取 ``k_i`` 而非 ``k_i - 1``。
    """
    out = []
    for k in counts:
        k = max(1, int(k))
        out.append(tuple(1.0 / k for _ in range(k)))
    return tuple(out)


def spacing_ratios_from_xs(xs, anchors, tol=1e-6):
    """由临时墩 x 序列无损反推各锚点段的间距比例 ``ratios``。

    第 ``i`` 段以 ``[lo] + 段内墩位 + [hi]`` 为分点，比例取相邻分点间距
    与段宽之比，长度恰为 ``k_i``（段内临时墩数 + 1）。与
    :func:`decode_anchor_counts` 口径一致，可精确还原非等间距布局。
    """
    xs = sorted(float(x) for x in xs)
    ratios = []
    for lo, hi in zip(anchors, anchors[1:]):
        lo, hi = float(lo), float(hi)
        pts = [x for x in xs if lo + tol < x < hi - tol]
        bounds = [lo] + pts + [hi]
        w = hi - lo
        if w <= 0:
            ratios.append((1.0,))
            continue
        ratios.append(tuple(
            (bounds[j + 1] - bounds[j]) / w
            for j in range(len(bounds) - 1)))
    return tuple(ratios)


def anchor_candidate_xs_from_ratios(anchors, counts, ratios):
    """按段基因 ``counts`` 与间距比例 ``ratios`` 生成临时墩 x 序列。

    编码公式（双层编码的解码层）：``x = lo_i + w_i * cumsum(r_i)[:-1]``，
    即第 ``i`` 段内部第 ``j`` 个临时墩位于该段归一化累计比例处。
    ``ratios[i]`` 长度应为 ``counts[i]``，且 ``Σ ratios[i] = 1``。
    """
    xs = []
    for i, ((lo, hi), k) in enumerate(
            zip(zip(anchors, anchors[1:]), counts)):
        lo, hi = float(lo), float(hi)
        k = max(1, int(k))
        if k <= 1:
            continue
        r = ratios[i] if i < len(ratios) else None
        w = hi - lo
        c = 0.0
        for j in range(k - 1):
            c += float(r[j]) if (r is not None and j < len(r)) else 1.0 / k
            xs.append(lo + w * c)
    return xs


def normalize_ratios(raw, k, width, min_spacing, gap_ratio_max,
                     max_gap=None):
    """把任意正向量投影成合法的段内间距比例（向等分二分收缩）。

    保证：`Σr = 1`、`r_j >= min_spacing/width`、`r_j <= max_gap/width`、
    `max(r)/min(r) <= gap_ratio_max`。投影路径为
    ``uniform + (v - uniform) * m``，用二分求最大的可行 ``m``，因此
    在保留原始偏斜形态的同时尽可能靠近等分（安全阀）。
    段宽不足或等分本身已违规时退化为等分比例，由上层修复继续处理。
    """
    k = max(1, int(k))
    width = float(width)
    uniform = 1.0 / k
    gap_ratio_max = max(1.0, float(gap_ratio_max))
    if width <= 0:
        return tuple(uniform for _ in range(k))
    r_min = float(min_spacing) / width
    r_max = (min(1.0, float(max_gap) / width)
             if max_gap is not None else 1.0)
    vals = [max(0.0, float(v)) for v in (raw or [])]
    if len(vals) != k:
        vals = (vals + [uniform] * k)[:k]
    total = sum(vals)
    v = [x / total for x in vals] if total > 0 else [uniform] * k

    def _ok(z):
        mn, mx = min(z), max(z)
        if mn < r_min - 1e-9 or mx > r_max + 1e-9:
            return False
        if mn > 0 and mx / mn > gap_ratio_max + 1e-9:
            return False
        return abs(sum(z) - 1.0) < 1e-6

    if not _ok([uniform] * k):
        return tuple(uniform for _ in range(k))
    lo, hi = 0.0, 1.0
    for _ in range(48):
        m = (lo + hi) / 2.0
        z = [uniform + (v[j] - uniform) * m for j in range(k)]
        if _ok(z):
            lo = m
        else:
            hi = m
    return tuple(uniform + (v[j] - uniform) * lo for j in range(k))


def _point_cdf(ratios):
    """把比例向量转成分段线性 CDF 函数 F(t)（t∈[0,1]）。"""
    cum = [0.0]
    for v in ratios:
        cum.append(cum[-1] + float(v))
    total = cum[-1]
    if total > 0:
        cum = [c / total for c in cum]
    k = len(ratios)

    def _F(x):
        if x <= 0.0:
            return 0.0
        if x >= 1.0:
            return 1.0
        j = 0
        while j < k - 1 and cum[j + 1] < x:
            j += 1
        t0, t1 = cum[j], cum[j + 1]
        f0, f1 = j / k, (j + 1) / k
        if t1 - t0 <= 1e-12:
            return f1
        return f0 + (f1 - f0) * (x - t0) / (t1 - t0)

    return _F


def cdf_child_ratios(r_a, r_b, k, lam=0.5):
    """CDF 分位插值：把不同长度（不同 k）的两组间距比例混合成 ``k`` 份。

    先由双亲比例构造分布函数 ``F_A``/``F_B``，按 ``lam`` 混合后取均匀分位
    ``j/k`` 的逆函数值作为分点，差分得到子代比例。用于段等分数改变时
    保持父本的疏密形态（不同 k 的间距层交叉 / 形态传播）。
    """
    k = max(1, int(k))
    lam = min(1.0, max(0.0, float(lam)))
    fa, fb = _point_cdf(r_a or ()), _point_cdf(r_b or ())
    if not r_a and not r_b:
        return tuple(1.0 / k for _ in range(k))
    if not r_a:
        fa = fb
    if not r_b:
        fb = fa
    pts = [0.0]
    for j in range(1, k):
        p = j / k
        lo, hi = 0.0, 1.0
        for _ in range(36):
            m = (lo + hi) / 2.0
            if lam * fa(m) + (1.0 - lam) * fb(m) < p:
                lo = m
            else:
                hi = m
        pts.append((lo + hi) / 2.0)
    pts.append(1.0)
    return tuple(max(1e-9, pts[j + 1] - pts[j]) for j in range(k))


def gap_stats(xs, anchors):
    """全线相邻支承间距统计（在 :func:`support_spacing_stats` 上补 ``ratio``）。

    ``ratio = max/min``，用于「最大/最小支承间距比上限」安全阀；
    ``max`` 用于「绝对最大悬臂跨硬上限」。无间距时 ``ratio`` 为 1.0。
    """
    stat = support_spacing_stats(xs, anchors)
    ratio = (stat["max"] / stat["min"]
             if stat["min"] > 1e-9 else 1.0)
    return dict(stat, ratio=ratio)


def anchor_allocations(anchors, min_spacing, n_min, n_max,
                       d_step=0.05, max_candidates=12):
    """在列数范围 ``[n_min, n_max]`` 内自动寻优目标间距，返回分配候选。

    扫描 ``d_target`` 得到所有不同的段等分数向量 ``counts``，按
    「段内间距极差最小 → 最大间距最小 → 变异系数最小」排序，保留前
    ``max_candidates`` 个供 GA 采样以维持种群多样性。找不到满足
    ``n_min`` 的分配时自动降列（``[1, n_max]``）并置 ``adjusted=True``。

    返回 ``(candidates, adjusted)``；候选元素含 ``d_target``、``counts``、
    ``spacings``、``total``、``spread``、``max_gap``、``cv``。
    """
    if len(anchors) < 2:
        return [], False
    min_spacing = float(min_spacing)
    n_min, n_max = max(1, int(n_min)), max(1, int(n_max))
    n_max = max(n_min, n_max)
    span = float(anchors[-1]) - float(anchors[0])
    d_hi = max(min_spacing, span / max(1, n_min) * 1.05)

    def _scan(low_n):
        seen = set()
        found = []
        d = min_spacing
        while d <= d_hi + 1e-9:
            counts, spacings = anchor_segment_counts(anchors, d, min_spacing)
            key = tuple(counts)
            if key not in seen:
                seen.add(key)
                total = sum(k - 1 for k in counts)
                if low_n <= total <= n_max:
                    active = [s for s, k in zip(spacings, counts) if k > 1]
                    if active:
                        mean = sum(active) / len(active)
                        cv = (sum((s - mean) ** 2 for s in active)
                              / len(active)) ** 0.5 / mean
                        found.append({
                            "d_target": d,
                            "counts": counts,
                            "spacings": spacings,
                            "total": total,
                            "spread": max(active) - min(active),
                            "max_gap": max(active),
                            "cv": cv,
                        })
            d += max(0.01, float(d_step))
        found.sort(key=lambda c: (c["spread"], c["max_gap"], c["cv"], c["total"]))
        return found

    cands = _scan(n_min)
    adjusted = False
    if not cands:
        cands = _scan(1)
        adjusted = bool(cands)
    return cands[:max_candidates], adjusted


def decode_anchor_counts(xs, anchors, tol=1e-6):
    """从临时墩 x 序列无损反推各锚点段的等分数 ``k_i``（段基因）。

    段基因定义：``k_i = 段内临时墩列数 + 1``，即把该锚点段等分成
    ``k_i`` 份、内部 ``k_i - 1`` 个分点作为临时墩位置；``k_i = 1``
    表示该段不布临时墩。``anchor_candidate_xs(anchors, counts)`` 可
    精确还原 ``xs``。
    """
    xs = [float(x) for x in xs]
    counts = []
    for lo, hi in zip(anchors, anchors[1:]):
        lo, hi = float(lo), float(hi)
        counts.append(sum(1 for x in xs if lo + tol < x < hi - tol) + 1)
    return tuple(counts)


def support_spacing_stats(xs, anchors):
    """全线相邻支承间距统计（临时墩 + 内部永久墩锚点，不含场地边界）。

    返回 dict：``gaps``（相邻支承间距列表）、``spread``（极差 max-min）、
    ``min`` / ``max``、``cv``（变异系数）。
    """
    supports = sorted(
        [float(x) for x in xs] + [float(a) for a in anchors[1:-1]])
    gaps = [supports[i + 1] - supports[i] for i in range(len(supports) - 1)]
    if not gaps:
        return {"gaps": [], "spread": 0.0, "min": 0.0, "max": 0.0,
                "cv": 0.0}
    mean = sum(gaps) / len(gaps)
    cv = ((sum((g - mean) ** 2 for g in gaps) / len(gaps)) ** 0.5 / mean
          if mean > 0 else 0.0)
    return {"gaps": gaps, "spread": max(gaps) - min(gaps),
            "min": min(gaps), "max": max(gaps), "cv": cv}


def anchor_segment_table(grid, anchors, y_amp, min_spacing,
                         permanent_piers=None, tol=1e-4):
    """预计算段级可行表 ``table[i][k] -> bool``。

    对每个锚点段 ``i`` 与等分数 ``k`` 检查：
    1. ``k > 1`` 时要求段内间距 ``w / k >= min_spacing``（``k_i`` 上限
       ``max(1, floor(w / min_spacing))``）；
    2. 该段 ``k - 1`` 个等分点在 ``(x, ±y_amp)`` 处均不落禁布栅格；
    3. 与任一永久墩的欧氏距离不小于 ``min_spacing``（等于阈值判可行）。
    ``k = 1`` 表示该段不布临时墩，恒为 True。段间约束相互独立，故可
    精确分解到「段 × 等分数」粒度。
    """
    table = []
    a = abs(float(y_amp))
    ms = float(min_spacing)
    permanents = normalize_permanent_piers(permanent_piers or [])
    for lo, hi in zip(anchors, anchors[1:]):
        lo, hi = float(lo), float(hi)
        w = hi - lo
        k_max = max(1, int(math.floor(w / ms + 1e-9)))
        row = {}
        for k in range(1, k_max + 1):
            if k == 1:
                row[k] = True
                continue
            if w / k + tol < ms:
                row[k] = False
                continue
            pts = [lo + j * w / k for j in range(1, k)]
            ok = all(not grid.is_world_forbidden(x, y)
                     for x in pts for y in (-a, a))
            if ok and permanents:
                ok = all(
                    math.hypot(x - px, y - py) + tol >= ms
                    for x in pts for y in (-a, a)
                    for px, py in permanents)
            row[k] = ok
        table.append(row)
    return table


def variable_segment_positions(grid, anchors, y_amp, min_spacing,
                               permanent_piers=None, tol=1e-4, step=None):
    """非等间距模式：逐段收集两排可布置临时墩的候选 x 采样点。

    候选点必须同时满足：
    1. 位于锚点段内部、落在场地栅格可行区域内（两排 ``±y_amp`` 均不落禁区）；
    2. 与任一永久墩的欧氏距离不小于 ``min_spacing``。

    返回与锚点段等长的列表，每项为升序 x 采样点列表。采样点只用于非等分
    布置的链式搜索，不改变原有的禁布判定（墩位合法性仍以实际坐标复核）。
    """
    a = abs(float(y_amp))
    ms = float(min_spacing)
    permanents = normalize_permanent_piers(permanent_piers or [])
    gs = float(grid.grid_size)
    if step is None:
        step = min(max(gs / 5.0, 0.05), 0.2)
    step = max(float(step), 1e-6)
    out = []
    for lo, hi in zip(anchors, anchors[1:]):
        lo, hi = float(lo), float(hi)
        pts = []
        if hi - lo > 2 * tol:
            i0 = int(math.floor((lo - grid.x0) / gs))
            i1 = int(math.floor((hi - grid.x0) / gs))
            for col in range(max(0, i0), min(grid.ncols - 1, i1) + 1):
                cell_l = grid.x0 + col * gs
                start = max(cell_l, lo + tol)
                end = min(cell_l + gs, hi - tol)
                span = end - start
                if span <= 1e-12:
                    continue
                y_ok = True
                for y in (a, -a):
                    row = int(math.floor((y - grid.y0) / gs))
                    if grid.is_forbidden(col, row):
                        y_ok = False
                        break
                if not y_ok:
                    continue
                n = max(1, int(math.ceil(span / step)))
                for q in range(n):
                    x = start + (q + 0.5) * span / n
                    if permanents:
                        ok = True
                        for y in (a, -a):
                            for px, py in permanents:
                                if math.hypot(x - px, y - py) + tol < ms:
                                    ok = False
                                    break
                            if not ok:
                                break
                        if not ok:
                            continue
                    pts.append(x)
            # 补充等分点：当段宽恰好等于 k*min_spacing 时，等分布置是
            # 唯一满足最小间距的边界可行解，纯栅格采样点可能恰好错过它。
            w = hi - lo
            k_max = max(1, int(math.floor(w / ms + 1e-9)))
            for k in range(2, k_max + 1):
                for j in range(1, k):
                    x = lo + j * w / k
                    if not (lo + tol < x < hi - tol):
                        continue
                    ok = True
                    for y in (a, -a):
                        if grid.is_world_forbidden(x, y):
                            ok = False
                            break
                    if ok and permanents:
                        for y in (a, -a):
                            for px, py in permanents:
                                if math.hypot(x - px, y - py) + tol < ms:
                                    ok = False
                                    break
                            if not ok:
                                break
                    if ok:
                        pts.append(x)
            pts = sorted(set(round(v, 12) for v in pts))
        out.append(pts)
    return out


def _forward_reachable(positions, lo, low_gap, high_gap, max_steps,
                       tol=1e-9, left_bound=True):
    """链式 DP：返回前 t 个临时墩（t=1..max_steps）的可达布尔表列表。"""
    pos = positions
    n = len(pos)
    if n == 0 or max_steps <= 0:
        return []
    prev = [False] * n
    for i, p in enumerate(pos):
        if not left_bound:
            prev[i] = True
        else:
            d = p - lo
            if d > high_gap + tol:
                break
            if d >= low_gap - tol:
                prev[i] = True
    if not any(prev):
        return []
    steps = [prev]
    for _t in range(2, max_steps + 1):
        prefix = [0] * (n + 1)
        for i, flag in enumerate(prev):
            prefix[i + 1] = prefix[i] + (1 if flag else 0)
        cur = [False] * n
        any_cur = False
        for i in range(n):
            left = bisect.bisect_left(
                pos, pos[i] - high_gap - tol, 0, i)
            right = bisect.bisect_right(
                pos, pos[i] - low_gap + tol, 0, i)
            if right > left and prefix[right] - prefix[left] > 0:
                cur[i] = True
                any_cur = True
        if not any_cur:
            break
        steps.append(cur)
        prev = cur
    return steps


def _endpoint_index(last, positions, hi, low_gap, high_gap,
                    tol=1e-9, right_bound=True):
    """链式 DP 末段：找满足 ``hi - x ∈ [low_gap, high_gap]`` 的最后一个点。"""
    for i in range(len(positions) - 1, -1, -1):
        if not last[i]:
            continue
        if not right_bound:
            return i
        d = hi - positions[i]
        if low_gap - tol <= d <= high_gap + tol:
            return i
    return None


def find_gap_chain(positions, lo, hi, k, low_gap, high_gap, tol=1e-9,
                   left_bound=True, right_bound=True):
    """在升序候选点中寻找 ``m = k - 1`` 个点，使段内支撑间距均在
    ``[low_gap, high_gap]`` 内（含首末锚点到最近临时墩的缺口）。

    返回找到的 x 坐标列表（升序，长度 ``k - 1``）；不可行返回 ``None``。
    该 DP 允许任意非等分布置，而不是只检查等分点。
    """
    m = int(k) - 1
    if m <= 0:
        if not (left_bound and right_bound):
            return []
        if low_gap - tol <= hi - lo <= high_gap + tol:
            return []
        return None
    if len(positions) < m:
        return None
    steps = _forward_reachable(
        positions, lo, low_gap, high_gap, m, tol, left_bound=left_bound)
    if len(steps) < m:
        return None
    last = steps[m - 1]
    end = _endpoint_index(
        last, positions, hi, low_gap, high_gap, tol,
        right_bound=right_bound)
    if end is None:
        return None
    indices = [end]
    cur = end
    for t in range(m - 2, -1, -1):
        reachable = steps[t]
        p_cur = positions[cur]
        found = None
        for j in range(cur - 1, -1, -1):
            d = p_cur - positions[j]
            if d > high_gap + tol:
                break
            if d >= low_gap - tol and reachable[j]:
                found = j
                break
        if found is None:
            return None
        indices.append(found)
        cur = found
    indices.reverse()
    return [positions[j] for j in indices]


def variable_segment_table(grid, anchors, y_amp, min_spacing,
                           max_gap, permanent_piers=None, tol=1e-4,
                           positions=None):
    """非等间距模式的段级可行表 ``table[i][k] -> bool``。

    对每段的候选可布点做链式 DP：只要存在 ``k - 1`` 个可布点（两排均不落
    禁区且满足永久墩避让），且段内各相邻支承间距（含首末锚点到最近临时墩
    的缺口）均不超过 ``max_gap``、不小于 ``min_spacing``，即判
    ``table[i][k] = True``。``k = 1``（该段不布临时墩）保持 True，由全局
    间距比/最大跨约束在求解器中判定是否允许。
    """
    anchors = [float(a) for a in anchors]
    if positions is None:
        positions = variable_segment_positions(
            grid, anchors, y_amp, min_spacing, permanent_piers, tol=tol)
    ms = float(min_spacing)
    mg = float(max_gap)
    table = []
    n_seg = len(anchors) - 1
    for i, (lo, hi) in enumerate(zip(anchors, anchors[1:])):
        w = hi - lo
        k_max = max(1, int(math.floor(w / ms + 1e-9)))
        row = {1: True}
        pos = positions[i]
        if k_max >= 2 and len(pos) >= 1:
            max_steps = k_max - 1
            left_bound = i > 0
            right_bound = i < n_seg - 1
            steps = _forward_reachable(
                pos, lo, ms, mg, max_steps, tol=1e-9,
                left_bound=left_bound)
            for k in range(2, k_max + 1):
                t = k - 1
                if t <= len(steps):
                    row[k] = _endpoint_index(
                        steps[t - 1], pos, hi, ms, mg, tol=1e-9,
                        right_bound=right_bound) is not None
                else:
                    row[k] = False
        table.append(row)
    return table


def segment_has_alt(table):
    """逐段返回是否存在可行的 ``k >= 2``（该段能否布设临时墩）。

    ``k = 1`` 表示该段不布临时墩；只有因段宽不足、禁区或永久墩避让导致
    放不下一个临时墩时，该段才允许置空。
    """
    if not table:
        return []
    return [any(int(k) >= 2 and ok for k, ok in row.items()) for row in table]


def anchor_scan_allocations(anchors, table, n_min, n_max, d_step=0.05):
    """按「生成候选点位（分段等距×2行）」的目标间距扫描法生成段基因候选。

    与 :func:`anchor_allocations` 同源：扫描目标间距 ``d_target``，逐段取
    ``k = max(1, round(w / d_target))``，若该等分数被禁区 / 永久墩挡住则
    逐段下调到最近可行值（受段级可行表约束）。该扫描法天然不会把可布墩
    的宽段置空，且给出的段间距普遍接近，作为混合可行池的主选来源。

    返回去重后的 ``counts`` 列表（不排序）。
    """
    anchors = [float(a) for a in anchors]
    if len(anchors) < 2 or len(table) != len(anchors) - 1:
        return []
    widths = [hi - lo for lo, hi in zip(anchors, anchors[1:])]
    n_min = max(1, int(n_min))
    n_max = max(n_min, int(n_max))
    span = sum(widths)
    d_hi = span / n_min * 1.05
    # 从最小可行段间距起步：w / k_max 略大于最小间距，避免无效的大 k 试探
    d_lo = min((w / max(row) for w, row in zip(widths, table) if row),
               default=0.01)
    d = max(0.01, d_lo)
    step = max(0.01, float(d_step))
    seen = set()
    found = []
    while d <= d_hi + 1e-9:
        counts = []
        for w, row in zip(widths, table):
            k = max(1, int(round(w / d)))
            while k > 1 and not row.get(k, False):
                k -= 1
            counts.append(k)
        key = tuple(counts)
        total = sum(k - 1 for k in counts)
        if (key not in seen and n_min <= total <= n_max
                and all(table[i].get(k, False)
                        for i, k in enumerate(counts))):
            seen.add(key)
            found.append(key)
        d += step
    return found


def _stratified_truncate(cands, limit):
    """按总列数分层轮转截断，避免只保留相互近似的少数结构。"""
    groups = {}
    for c in cands:
        groups.setdefault(c["total"], []).append(c)
    keys = sorted(groups)
    picked = []
    idx = 0
    while len(picked) < limit:
        added = False
        for key in keys:
            if idx < len(groups[key]):
                picked.append(groups[key][idx])
                added = True
                if len(picked) >= limit:
                    break
        if not added:
            break
        idx += 1
    picked.sort(key=lambda c: (c["support_spread"], c["spread"],
                               c["max_gap"], c["cv"], c["total"], c["counts"]))
    return picked


def anchor_feasible_allocations(anchors, table, n_min, n_max,
                                spacing_tol=None, max_candidates=200,
                                tol=1e-4, max_vectors=50000,
                                count_filter=None):
    """混合生成全部合法 ``counts`` 向量（扫描法为主 + 全枚举补充）。

    1. 全枚举 DFS 得到满足 ``table[i][k_i]`` 且总列数
       ``Σ(k_i - 1) ∈ [n_min, n_max]`` 的全部段基因向量（保证交叉/变异
       具备局部可达性）；
    2. 用「生成候选点位」的目标间距扫描法（:func:`anchor_scan_allocations`）
       生成工程上更均匀的分配，合并去重并标记 ``scan``，作为主选来源；
    3. **宽段不空**：若某段存在可行的 ``k >= 2``，则优选池只保留该段已布
       临时墩的方案——避免"空段"因剩余支承等距而拿到最小间距极差反被排到
       最前。仅当列数范围 / 几何 / 禁区使任何方案都无法覆盖所有可布墩段时，
       才放宽并置 ``meta["wide_empty_relaxed"] = True``，在
       ``meta["empty_segments"]`` 中记录被迫置空的段；
    4. 排序优先级：全线相邻支承间距极差 → 段内间距极差 → 最大间距 →
       CV → 总列数；``spacing_tol``（临时墩间距差容许值，m）在覆盖约束之后
       过滤，故无解时只放宽容许值（``meta["tol_relaxed"] = True``），绝不以
       牺牲"每段有墩"为代价；
    5. 超出 ``max_candidates`` 时按总列数分层轮转截断，保留多样性。

    找不到满足 ``n_min`` 的向量时自动降列（``[1, n_max]``）并置
    ``meta["adjusted"] = True``。返回 ``(candidates, meta)``；candidate
    字段与 :func:`anchor_allocations` 兼容，并增加 ``support_spread`` /
    ``support_min`` / ``support_max`` / ``support_cv`` / ``empty_wide`` /
    ``scan``。
    """
    anchors = [float(a) for a in anchors]
    widths = [hi - lo for lo, hi in zip(anchors, anchors[1:])]
    n_seg = len(widths)
    n_min = max(1, int(n_min))
    n_max = max(n_min, int(n_max))
    meta = {"adjusted": False, "tol_relaxed": False,
            "wide_empty_relaxed": False, "empty_segments": [],
            "spacing_tol": None if spacing_tol is None
            else float(spacing_tol), "truncated": False,
            "scan_count": 0, "enum_only": 0}
    if n_seg == 0 or len(table) != n_seg:
        return [], meta

    options = []
    for row in table:
        opts = sorted(int(k) for k, ok in row.items() if ok)
        if not opts:
            return [], meta
        options.append(opts)

    has_alt = segment_has_alt(table)
    count_seen = 0

    def _eval(counts, scan=False):
        if count_filter is not None and not count_filter(
                tuple(int(k) for k in counts)):
            return None
        xs = anchor_candidate_xs(anchors, counts)
        stat = support_spacing_stats(xs, anchors)
        spacings = [widths[i] / counts[i] if counts[i] > 0 else 0.0
                    for i in range(n_seg)]
        active = [s for s, k in zip(spacings, counts) if k > 1]
        if not active:
            return None
        mean = sum(active) / len(active)
        cv = ((sum((s - mean) ** 2 for s in active) / len(active))
              ** 0.5 / mean) if mean > 0 else 0.0
        return {
            "d_target": mean,
            "counts": tuple(counts),
            "spacings": tuple(spacings),
            "total": sum(k - 1 for k in counts),
            "spread": max(active) - min(active),
            "max_gap": max(active),
            "cv": cv,
            "support_spread": stat["spread"],
            "support_min": stat["min"],
            "support_max": stat["max"],
            "support_cv": stat["cv"],
            "empty_wide": tuple(
                i for i in range(n_seg)
                if counts[i] <= 1 and has_alt[i]),
            "scan": bool(scan),
        }

    def _collect(low_n):
        nonlocal count_seen
        found = []

        def _dfs(i, counts, total):
            nonlocal count_seen
            if count_seen >= max_vectors:
                meta["truncated"] = True
                return
            if i == n_seg:
                if total >= low_n:
                    count_seen += 1
                    cand = _eval(counts)
                    if cand is not None:
                        found.append(cand)
                return
            for k in options[i]:
                new_total = total + (k - 1)
                if new_total > n_max:
                    continue
                counts.append(k)
                _dfs(i + 1, counts, new_total)
                counts.pop()

        _dfs(0, [], 0)
        return found

    low_n = n_min
    cands = _collect(low_n)
    if not cands:
        low_n = 1
        cands = _collect(low_n)
        meta["adjusted"] = bool(cands)
    if not cands:
        return [], meta

    # 混合：扫描法候选优先标记，全枚举补齐局部可达结构，按 counts 去重
    by_counts = {c["counts"]: c for c in cands}
    for key in anchor_scan_allocations(anchors, table, low_n, n_max):
        if key in by_counts:
            by_counts[key]["scan"] = True
        else:
            cand = _eval(list(key), scan=True)
            if cand is not None:
                by_counts[key] = cand
    all_cands = list(by_counts.values())

    # 宽段不空优先于间距差容许值
    covered = [c for c in all_cands if not c["empty_wide"]]
    if covered:
        cands = covered
    else:
        meta["wide_empty_relaxed"] = True
        meta["empty_segments"] = sorted(
            {i for c in all_cands for i in c["empty_wide"]})
        cands = all_cands

    cands.sort(key=lambda c: (c["support_spread"], c["spread"],
                              c["max_gap"], c["cv"], c["total"], c["counts"]))
    meta["min_spread"] = cands[0]["support_spread"]
    if spacing_tol is not None:
        keep = [c for c in cands
                if c["support_spread"] <= float(spacing_tol) + tol]
        if keep:
            cands = keep
        else:
            meta["tol_relaxed"] = True
    if len(cands) > max_candidates:
        cands = _stratified_truncate(cands, max_candidates)
        meta["truncated"] = True
    meta["scan_count"] = sum(1 for c in cands if c["scan"])
    meta["enum_only"] = len(cands) - meta["scan_count"]
    return cands, meta


def pool_warnings(meta):
    """将可行池自动降级标志转成面向用户的中文警示列表。

    返回非空列表表示当前结果是在「放宽约束」下生成的，调用方必须显式
    提示或要求用户确认，不得静默采用。
    """
    meta = meta or {}
    out = []
    if meta.get("adjusted"):
        out.append("有效区域不足：最少列数已自动降为可行范围内的最小值")
    if meta.get("tol_relaxed"):
        tol = meta.get("spacing_tol")
        spread = meta.get("min_spread")
        tol_text = "无可行解" if tol is None else "{:.2f} m 无可行解".format(
            float(tol))
        spread_text = ("" if spread is None else
                       "（当前最优极差 {:.2f} m）".format(float(spread)))
        out.append("相邻支承间距极差容许值 {}，已自动放宽{}".format(
            tol_text, spread_text))
    if meta.get("wide_empty_relaxed"):
        segs = meta.get("empty_segments") or []
        names = "、".join("第 {} 段".format(int(i) + 1) for i in segs) or "部分区段"
        out.append(
            "{}受段宽、禁区或永久墩避让限制无法布设临时墩，"
            "已放宽为该段不布墩".format(names))
    return out


def drop_conflicting_end_columns(xs, ys, grid, permanent_piers, min_spacing,
                                 tol=1e-4):
    """兜底策略 A：反复剔除与禁区/永久墩冲突的首列或末列，其余列保持原间距。"""
    xs = list(xs)
    permanents = normalize_permanent_piers(permanent_piers)
    changed = True
    while len(xs) > 1 and changed:
        changed = False
        for end in (0, -1):
            x = xs[end]
            bad = any(grid.is_world_forbidden(x, y) for y in ys)
            if not bad:
                bad = any(
                    math.hypot(x - px, y - py) + tol < min_spacing
                    for y in ys for px, py in permanents)
            if bad:
                xs.pop(end)
                changed = True
                break
    return xs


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
        # 由 UI 标记录入（决策 D12），随栅格约束文件保存；按双排 (x, ±y_amp)
        # 成对录入。永久墩采用外部注入，不进入 GA 编码、不计入适应度（决策 D15）。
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

    def add_permanent_pier_pair(self, x, y_amp):
        """按同一 X 成对新增双排永久墩 (x, +y_amp)、(x, -y_amp)。

        返回实际新增的墩数（0 表示该 X 列已存在，或坐标非有限数）。
        """
        x = float(x)
        y_amp = abs(float(y_amp))
        if not (math.isfinite(x) and math.isfinite(y_amp)):
            raise ValueError("永久墩坐标必须是有限数字")
        added = 0
        for y in (y_amp, -y_amp):
            if self.add_permanent_pier(x, y):
                added += 1
        return added

    def remove_permanent_pier(self, x, y):
        """删除最接近 (x, y) 的永久墩（mm 精度命中），返回是否删除成功。"""
        rx, ry = round(float(x), 3), round(float(y), 3)
        for index, (px, py) in enumerate(self.permanent_piers):
            if round(px, 3) == rx and round(py, 3) == ry:
                self.permanent_piers.pop(index)
                return True
        return False

    def remove_permanent_pier_column(self, x, tol=1e-3):
        """删除与给定 X 相同的整列永久墩（双排成对删除），返回删除个数。"""
        x = float(x)
        if not math.isfinite(x):
            return 0
        keep = []
        removed = 0
        for px, py in self.permanent_piers:
            if abs(px - x) <= max(float(tol), 1e-9):
                removed += 1
            else:
                keep.append((px, py))
        self.permanent_piers = keep
        return removed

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
            max_x_count=8, max_try=500, permanent_piers=None, out=None,
            variant_index=0, spacing_tol=None):
        """按“X 等间距点 × Y 两个相反数”组合生成临时墩坐标。

        避让策略：
        - **有永久墩（FP-B-05-02 锚点延拓）**：将永久墩按 x 聚合为固定
          锚点，锚点序列 ``[x_min] + 永久墩列 + [x_max]`` 的每一段按整数
          等分，段内点布临时墩（不含锚点）。与遗传算法共用同一套混合可行池
          （:func:`anchor_feasible_allocations`：分段等距扫描法为主 + 全枚举
          补充）：同一组内按全线相邻支承间距极差排序，每个可布墩段必有
          临时墩；重复点击可通过 ``variant_index`` 轮换全部可行结构；
        - **无永久墩（旧行为）**：在场地内按列数等间距均布，若与禁区冲突
          则剔除冲突的首列或末列。

        参数：
        - y_amp：用户输入的输出 y 幅值（m），默认 15.8，生成 ±y_amp；
        - permanent_piers：可选永久墩坐标列表（(x, y) 或 {"x","y"} 字典）；
        - out：可选 dict，回传 ``available_intervals``、``column_adjusted``、
          ``requested_min_count``、``actual_min_count``、``reason``、
          ``variant_index``、``variant_count``、``pool_hint``、``pool_meta``、
          ``tol_relaxed``、``wide_empty_relaxed``、``empty_segments``、
          ``scan`` 等诊断信息；
        - variant_index：锚点模式下第几组可行分配（0 为间距最均匀的最优解），
          UI 重复点击时据此轮换其他可行方案；
        - spacing_tol：临时墩间距差容许值（m），与遗传算法同一口径；
          None 表示不按容许值过滤，直接按极差排序输出全部可行结构。

        返回点列表 [(x, y), ...]，先按 x、再按 y 排序；
        y_amp 不满足约束、场地不横跨 y=0 或可用半宽不足时返回 []。
        """
        info = {} if out is None else out
        info.clear()
        y_amp = abs(float(y_amp))
        min_spacing = float(
            min_spacing if min_spacing is not None else self.grid_size * 4)
        min_x_count = max(2, int(min_x_count))
        max_x_count = max(min_x_count, int(max_x_count))
        max_try = max(1, int(max_try))
        permanents = normalize_permanent_piers(permanent_piers)

        # 内缩半个栅格，避免边界点落到栅格外被误判为禁区。
        margin = self.grid_size * 0.5
        x_min = self.x0 + margin
        x_max = self.x0 + self.width - margin
        y_min = self.y0 + margin
        y_max = self.y0 + self.height - margin

        # y 两值互为相反数 ±a，故场地须横跨 y=0。
        a_limit = min(-y_min, y_max)
        a_min = min_spacing / 2.0  # 保证两值间距 2a >= min_spacing
        if x_max <= x_min or a_limit < a_min - 1e-9:
            info["reason"] = "场地宽度或横向幅值不足"
            return []
        if y_amp < a_min - 1e-9 or y_amp > a_limit + 1e-9:
            info["reason"] = "Y 幅值超出场地允许范围"
            return []

        ys = [-y_amp, y_amp]
        bands = permanent_forbidden_x_bands(ys, min_spacing, permanents)
        avail = available_x_intervals(x_min, x_max, bands)
        info["available_intervals"] = avail
        if not avail:
            info["reason"] = "有效区域不足：全部 x 均落在永久墩避让范围内"
            return []

        # 方案 B：取最宽连续可用区间，尽量均布；有效宽度不足时自动降列
        seg_lo, seg_hi = max(avail, key=lambda seg: seg[1] - seg[0])
        seg_w = seg_hi - seg_lo
        n_cap = max(1, int(math.floor(seg_w / min_spacing + 1e-9)) + 1)
        feasible_counts = [
            n for n in range(min_x_count, min(max_x_count, n_cap) + 1)
            if (seg_w / max(1, n - 1)) >= min_spacing - 1e-9
        ]
        if not feasible_counts:
            feasible_counts = [max(1, min(n_cap, max_x_count))]
        if min(feasible_counts) < min_x_count:
            info["column_adjusted"] = True
            info["requested_min_count"] = min_x_count
            info["actual_min_count"] = min(feasible_counts)

        def _valid(xs):
            points = [(x, y) for x in xs for y in ys]
            if not all(not self.is_world_forbidden(px, py)
                       for px, py in points):
                return False
            if permanents and any(
                    math.hypot(px - qx, py - qy) + 1e-4 < min_spacing
                    for px, py in points for qx, qy in permanents):
                return False
            return True

        # 永久墩锚点模式：与遗传算法共用「扫描法为主 + 全枚举补充」混合可行池，
        # 保证每个可布墩段必有临时墩，并按全线相邻支承间距极差排序。
        perm_x_cols = anchor_x_columns(permanents)
        if perm_x_cols:
            anchors = anchor_bounds(x_min, x_max, perm_x_cols)
            table = anchor_segment_table(
                self, anchors, y_amp, min_spacing, permanents)
            cands, pool_meta = anchor_feasible_allocations(
                anchors, table, min_x_count, max_x_count,
                spacing_tol=spacing_tol)
            if not cands:
                info["reason"] = (
                    "有效区域不足：以永久墩为锚点等分后，"
                    "无法在列数范围内布置临时墩")
                return []
            info["anchor_xs"] = anchors
            info["pool_meta"] = pool_meta
            info["spacing_tol"] = pool_meta["spacing_tol"]
            info["tol_relaxed"] = pool_meta["tol_relaxed"]
            info["wide_empty_relaxed"] = pool_meta["wide_empty_relaxed"]
            info["empty_segments"] = pool_meta["empty_segments"]
            info["pool_warnings"] = pool_warnings(pool_meta)
            pool_tail = ("注意：约束已自动放宽，详见警示"
                         if info["pool_warnings"] else
                         "每个可布墩区段均有临时墩")
            info["pool_hint"] = (
                "可行布墩结构 {} 种（分段等距主选 {} 种 + 全枚举补充 {} 种，"
                "{}）".format(
                    len(cands), pool_meta["scan_count"],
                    pool_meta["enum_only"], pool_tail))
            adjusted = bool(pool_meta["adjusted"])
            info["column_adjusted"] = adjusted
            if adjusted:
                info["requested_min_count"] = min_x_count
                info["actual_min_count"] = min(c["total"] for c in cands)
            valid_cands = [
                (cand, anchor_candidate_xs(anchors, cand["counts"]))
                for cand in cands
            ]
            valid_cands = [(cand, xs) for cand, xs in valid_cands
                           if _valid(xs)]
            if not valid_cands:
                info["reason"] = "有效区域不足：锚点等分点位与禁区冲突"
                return []
            idx = max(0, int(variant_index)) % len(valid_cands)
            cand, xs = valid_cands[idx]
            active = [s for s, k in zip(cand["spacings"], cand["counts"])
                      if k > 1]
            info.update({
                "variant_index": idx,
                "variant_count": len(valid_cands),
                "d_target": cand["d_target"],
                "segment_counts": cand["counts"],
                "spacing_min": min(active) if active else 0.0,
                "spacing_max": max(active) if active else 0.0,
                "spacing_cv": cand["cv"],
                "spacing_spread": cand["spread"],
                "support_spread": cand["support_spread"],
                "support_min": cand["support_min"],
                "support_max": cand["support_max"],
                "total_columns": cand["total"],
                "scan": cand["scan"],
            })
            return [(x, y) for x in xs for y in ys]

        for _ in range(max_try):
            x_count = random.choice(feasible_counts)
            step = seg_w / (x_count - 1) if x_count > 1 else 0.0
            xs = ([seg_lo] if x_count == 1
                  else [seg_lo + k * step for k in range(x_count)])
            if _valid(xs):
                return [(x, y) for x in xs for y in ys]

            # 方案 A 兜底：剔除冲突的首列或末列，其余列保持原间距
            trimmed = drop_conflicting_end_columns(
                xs, ys, self, permanents, min_spacing)
            if len(trimmed) < len(xs) and _valid(trimmed):
                info["column_adjusted"] = True
                info["requested_min_count"] = min(
                    info.get("requested_min_count", min_x_count), x_count)
                info["actual_min_count"] = len(trimmed)
                return [(x, y) for x in trimmed for y in ys]

        info["reason"] = "有效区域不足：可用区间内无法避开禁区"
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
