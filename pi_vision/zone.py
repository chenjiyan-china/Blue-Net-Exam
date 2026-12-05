"""安置区：找三个环，看圈里有没有球、什么颜色。

白板上一排三个黑环，球什么颜色就是第几区（1 红 2 蓝 3 黑）。
"""

import math

import cv2
import numpy as np

# 从左到右固定顺序，也是颜色认不出时的兜底
ORDER = ("red", "blue", "black")
NAME_TO_ID = {"red": 1, "blue": 2, "black": 3}


def find_rings(frame, cfg):
    """霍夫找圆，返回 [(cx, cy, r)]，按 x 排。

    远的时候环才十几像素，近了上百，所以先按常用范围找，
    不够三个再放宽一点重试。
    """
    z = cfg["ZONE"]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)     # 不模糊会检出一堆假圆

    tries = (
        (z["min_radius_px"], z["max_radius_px"], z["hough_p2"]),
        (max(6, z["min_radius_px"] // 2),
         int(z["max_radius_px"] * 1.8),
         max(12, z["hough_p2"] - 10)),
    )

    found = []
    for rmin, rmax, p2 in tries:
        circles = cv2.HoughCircles(
            gray, cv2.HOUGH_GRADIENT,
            dp=1.2,
            minDist=z["min_dist_px"],
            param1=z["hough_p1"],
            param2=p2,                            # 越小越敏感
            minRadius=int(rmin),
            maxRadius=int(rmax),
        )
        if circles is None:
            continue
        found = [(float(x), float(y), float(r)) for x, y, r in np.round(circles[0]).astype(float)]
        if len(found) >= 3:
            break

    found.sort(key=lambda p: p[0])
    return found


def _drop_duplicates(pts):
    """同一个环常被霍夫检成两个圆（内沿一个、外沿一个），间距会明显偏小。

    三个以上才比较间距；间距不到中位数 45% 的，跟前一个算同一个，留半径大的。
    """
    if len(pts) < 3:
        return pts

    gaps = [pts[i + 1][0] - pts[i][0] for i in range(len(pts) - 1)]
    med = sorted(gaps)[len(gaps) // 2]

    out = [pts[0]]
    for i, g in enumerate(gaps):
        if g < 0.45 * med:
            if pts[i + 1][2] > out[-1][2]:
                out[-1] = pts[i + 1]
            continue
        out.append(pts[i + 1])
    return out


def pick_row(rings, tol=20):
    """从候选里挑同一排的三个。

    容差用的是 max(tol, 0.8×半径中位数)，因为斜着拍三个环本来就不一样高，
    写死固定像素值会全被筛掉。
    """
    if len(rings) < 3:
        return []

    # 斜视时环心高度差跟环的大小成正比，用半径当尺度比用固定像素稳
    med_r = float(np.median([r[2] for r in rings]))
    tol = max(tol, 0.8 * med_r)

    best = []
    for i in range(len(rings)):
        row = [rings[i]]
        for j in range(len(rings)):
            if i == j:
                continue
            if abs(rings[j][1] - rings[i][1]) <= tol and \
                    0.55 < rings[j][2] / max(1e-6, rings[i][2]) < 1.8:
                row.append(rings[j])

        row.sort(key=lambda p: p[0])

        # 一个环有时会被检成两个圆心（内沿、外沿），挨太近的算同一个
        keep = [row[0]]
        for p in row[1:]:
            if p[0] - keep[-1][0] > 0.5 * rings[i][2]:
                keep.append(p)

        keep = _drop_duplicates(keep)
        if len(keep) > len(best):
            best = keep

    return best[:3] if len(best) >= 2 else []


def interior_lab(frame, cx, cy, r, ratio=0.45):
    """圈里的平均 Lab。ratio 0.45 是为了采样圆落在球里面（球半径约是环的 0.58）。"""
    h, w = frame.shape[:2]
    rr = max(3, int(r * ratio))
    x0, x1 = max(0, int(cx) - rr), min(w, int(cx) + rr)
    y0, y1 = max(0, int(cy) - rr), min(h, int(cy) + rr)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None

    roi = frame[y0:y1, x0:x1]
    lab = cv2.cvtColor(roi, cv2.COLOR_BGR2Lab)

    # 只用圆内的像素，矩形四角是环外的背景
    mask = np.zeros(roi.shape[:2], np.uint8)
    cv2.circle(mask, (mask.shape[1] // 2, mask.shape[0] // 2), rr - 1, 255, -1)

    L, a, b = cv2.mean(lab, mask=mask)[:3]
    return float(L), float(a), float(b)


def board_lab(frame, cx, cy, r):
    """圈外那一圈的平均 Lab，当“板子本来的颜色”用。

    以前判空圈写死亮度阈值，换灯光就废了，改成跟圈外比就稳很多。
    """
    h, w = frame.shape[:2]
    R = int(r * 1.45)
    x0, x1 = max(0, int(cx) - R), min(w, int(cx) + R)
    y0, y1 = max(0, int(cy) - R), min(h, int(cy) + R)
    roi = frame[y0:y1, x0:x1]
    if roi.size == 0:
        return None

    lab = cv2.cvtColor(roi, cv2.COLOR_BGR2Lab)
    mask = np.zeros(roi.shape[:2], np.uint8)
    cv2.circle(mask, (int(cx) - x0, int(cy) - y0), R - 1, 255, -1)
    cv2.circle(mask, (int(cx) - x0, int(cy) - y0), int(r * 1.15), 0, -1)

    L, a, b = cv2.mean(lab, mask=mask)[:3]
    return float(L), float(a), float(b)


def ball_in_ring(frame, cx, cy, r, cfg):
    """看圈里有没有球、什么颜色。

    空圈就跟圈外比；黑球很暗又没彩色；红蓝球看离哪个参考点近。
    红蓝这里踩过坑：只看 a 的正负不行，偏亮的蓝 a 也会大于 128。
    """
    z = cfg["ZONE"]
    lab = interior_lab(frame, cx, cy, r)
    if lab is None:
        return False, None, 0.0

    L, a, b = lab
    chroma = math.hypot(a - 128, b - 128)     # 离灰轴多远，越大越鲜艳

    # 跟板子比：亮度接近、又没有明显彩色，就是空圈
    board = board_lab(frame, cx, cy, r)
    if board is not None:
        bL = board[0]
        if abs(L - bL) < z["empty_tol"] and chroma < z["empty_chroma"]:
            diff = abs(L - bL)
            return False, None, 100.0 * (1.0 - diff / max(1e-6, z["empty_tol"]))

    if L < z["black_L"] and chroma < z["black_chroma"]:
        return True, "black", 100.0 - L

    # 红蓝：跟两个参考点比谁近。只看 a 的正负不行——偏亮的蓝 a 也会大于 128
    ra, rb = z["red_ab"]
    ba, bb = z["blue_ab"]
    d_red = math.hypot(a - ra, b - rb)
    d_blue = math.hypot(a - ba, b - bb)
    name = "red" if d_red < d_blue else "blue"
    closer, farther = min(d_red, d_blue), max(d_red, d_blue)
    conf = 100.0 * (1.0 - closer / max(1e-6, farther))
    return True, name, max(0.0, min(100.0, conf))


def detect(frame, cfg):
    """找整块安置区，返回 {"ok", "zones", "reason"}。

    id 只看球色，认不出就是 0。空圈没颜色，不能按顺序瞎猜。
    """
    rings = find_rings(frame, cfg)
    row = pick_row(rings, cfg["ZONE"].get("row_tol_px", 20))

    if len(row) < 2:
        return {"ok": False, "partial": False, "zones": [],
                "reason": f"只找到 {len(row)} 个圆环"}

    partial = len(row) < 3

    zones = []
    for cx, cy, r in row:
        has_ball, color, conf = ball_in_ring(frame, cx, cy, r, cfg)
        zones.append({
            "id": NAME_TO_ID.get(color, 0) if has_ball else 0,
            "name": color if has_ball else None,
            "cx": cx, "cy": cy, "r": r,
            "has_ball": has_ball,
            "conf": conf,
        })

    # 只看到两个时，用间距算出第三个可能在哪。
    # 左右各算一个：只有两个环，分不清缺的是左边还是右边，两个都给出来。
    est = None
    if partial and len(row) == 2:
        (x1, y1, r1), (x2, y2, r2) = row
        d = x2 - x1
        est = {"left": x1 - d, "right": x2 + d,
               "y": (y1 + y2) / 2.0, "r": (r1 + r2) / 2.0}

    unknown = sum(1 for z in zones if z["id"] == 0)
    if partial:
        reason = f"只看到 {len(zones)} 个环（视野不全）"
        if unknown:
            reason += f"，其中 {unknown} 个没认出颜色"
    elif unknown:
        reason = f"{unknown} 个区没认出颜色"
    else:
        reason = "ok"
    if est is not None:
        reason += "，第 3 个在视野外（x=%.0f 或 %.0f）" % (est["left"], est["right"])
    return {"ok": not partial, "partial": partial,
            "zones": zones, "estimated": est, "reason": reason}


def _on_board(L, shape, cx, cy, r, min_l=90):
    """球一定摆在亮板上：看球外面一圈的平均亮度，太暗说明是背景里的东西。"""
    h, w = shape[:2]
    x0, x1 = max(0, int(cx - r * 1.8)), min(w, int(cx + r * 1.8))
    y0, y1 = max(0, int(cy - r * 1.8)), min(h, int(cy + r * 1.8))
    if x1 - x0 < 5 or y1 - y0 < 5:
        return False

    roi = L[y0:y1, x0:x1]
    mask = np.zeros(roi.shape, np.uint8)
    cxy = (int(cx) - x0, int(cy) - y0)
    cv2.circle(mask, cxy, int(r * 1.7), 255, -1)
    cv2.circle(mask, cxy, int(r * 1.15), 0, -1)
    if mask.sum() == 0:
        return False
    return float(cv2.mean(roi, mask=mask)[0]) > min_l


def _shape_score(contour, r):
    """形状分：这个轮廓有多像一个球（0~1，越大越像）。

    三个指标一起看，因为单看一个都会被坑：
        填充率  面积 / 外接圆面积      球≈1，有缺口会掉
        圆度    4πA / P²              球≈1，边缘毛糙会掉
        长宽比  最小外接矩形的长短边    球≈1，细长的不是球

    圆台从侧面看是梯形（长宽比大、圆度低），从顶上看是圆，
    所以光靠形状分不出"顶视的圆台"，还得配合位置和大小。
    """
    area = cv2.contourArea(contour)
    peri = cv2.arcLength(contour, True)

    fill = area / (np.pi * r * r + 1e-6)                    # 填充率
    circ = 4.0 * np.pi * area / (peri * peri + 1e-6)        # 圆度
    circ = min(circ, 1.0)

    (_c, (w, h), _a) = cv2.minAreaRect(contour)
    long_side, short_side = max(w, h), max(min(w, h), 1e-6)
    aspect = long_side / short_side

    # 长宽比超过 1.25 明显不是球，按比例扣分
    if aspect <= 1.25:
        aspect_score = 1.0
    else:
        aspect_score = max(0.0, 1.0 - (aspect - 1.25) * 0.5)

    return float(min(fill, 1.0) * circ ** 0.5 * aspect_score)


def _interior_mean(frame, cx, cy, r, frac=0.35):
    """取圆心周围一小块的平均 Lab（只算圆内的像素）。

    frac=0.35 是相对于外接圆半径的比例：太小会被噪声带偏，
    太大又会吃到边缘（环的内壁）。
    """
    h, w = frame.shape[:2]
    rr = max(int(round(r * frac)), 2)
    x0, x1 = max(int(cx) - rr, 0), min(int(cx) + rr + 1, w)
    y0, y1 = max(int(cy) - rr, 0), min(int(cy) + rr + 1, h)
    if x1 <= x0 or y1 <= y0:
        return None

    lab = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2Lab)
    hh, ww = lab.shape[:2]
    yy, xx = np.ogrid[:hh, :ww]
    mask = (xx - (cx - x0)) ** 2 + (yy - (cy - y0)) ** 2 <= rr * rr
    if not mask.any():
        return None
    L = float(lab[:, :, 0][mask].mean())
    a = float(lab[:, :, 1][mask].mean()) - 128
    b = float(lab[:, :, 2][mask].mean()) - 128
    return L, a, b


def _interior_is(frame, color, cx, cy, r):
    """圆心那块像不像这个颜色。用来把"环"和"实心球"分开。"""
    m = _interior_mean(frame, cx, cy, r)
    if m is None:
        return True                      # 取不到就不拦，交给别的条件
    L, a, b = m
    chroma = (a * a + b * b) ** 0.5

    if color == "black":
        # 黑球中心必须是暗的、且没有颜色；
        # 套在蓝球外面的黑环，中心是蓝色的 —— 一测就露馅
        return L < 55 and chroma < 35
    if color == "red":
        return a > 10 and b > 5
    if color == "blue":
        return b < -10 and a > 0
    return True


def _ball_candidates(frame, color, cfg, exclude_rect=None, min_shape=0.0):
    """把画面里所有像"这个颜色的球"的块都找出来。

    返回 [(area, cx, cy, r, shape), ...]，按面积从大到小。
    shape 是形状分（0~1），越大越像球；min_shape 太小的直接丢掉。
    """
    z = cfg["ZONE"]
    lab = cv2.cvtColor(frame, cv2.COLOR_BGR2Lab)
    L = lab[:, :, 0].astype(np.float32)
    a = lab[:, :, 1].astype(np.float32) - 128
    b = lab[:, :, 2].astype(np.float32) - 128
    chroma = np.sqrt(a * a + b * b)

    # 阈值是实测的：蓝球 b≈-63、红球 b≈+43、黑球 L≈1
    if color == "red":
        mask = (a > 30) & (b > 15)
    elif color == "blue":
        mask = (b < -30) & (a > 10)
    elif color == "black":
        mask = (L < 40) & (chroma < 20)
    else:
        return []

    m = (mask.astype(np.uint8)) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))

    # 用 CCOMP 拿层级：有子轮廓的是空心环（环的内圈），黑球不能是这种
    cnts, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for idx, c in enumerate(cnts):
        area = cv2.contourArea(c)
        if area < 600:
            continue
        (cx, cy), r = cv2.minEnclosingCircle(c)
        if not (10 <= r <= 130):
            continue

        fill = area / (np.pi * r * r + 1e-6)
        if fill < 0.45:                                # 不够圆，连候选都不算
            continue

        if color == "black":
            # 黑球必须实心：环是空心的，填充率掉得厉害（实测环≈0.3）
            if fill < 0.55:
                continue
            # 有子轮廓 = 中间是空的 = 环，不是球
            if hier is not None and hier[0][idx][2] != -1:
                continue

        if not _on_board(L, frame.shape, cx, cy, r):
            continue
        if exclude_rect is not None:
            h, w = frame.shape[:2]
            x0, y0, x1, y1 = exclude_rect
            if x0 * w <= cx <= x1 * w and y0 * h <= cy <= y1 * h:
                continue

        shape = _shape_score(c, r)
        if shape < min_shape:
            continue

        # 中心那块是不是这个颜色 —— 黑环的中心是蓝球，会被这一条挡掉
        if not _interior_is(frame, color, cx, cy, r):
            continue

        out.append((area, cx, cy, r, shape))

    out.sort(key=lambda t: t[0], reverse=True)
    return out


def find_ball(frame, color, cfg, exclude_rect=None, prefer_bottom=False,
              prefer="nearest", min_shape=0.0):
    """在画面里找指定颜色的球，返回 (cx, cy, r) 或 None。

    参数 exclude_rect: 归一化矩形 (x0,y0,x1,y1)，中心落在里面的不要
    参数 prefer_bottom: 老参数，等价于 prefer="bottom"
    参数 prefer: 多个同色块时怎么挑
        nearest  半径最大 —— 离相机最近的那个（默认，安置区就是要最近的）
        bottom   画面最下方 —— 机械臂夹着同色东西时，桌上那个在下方
        area     面积最大 —— 兜底
    参数 min_shape: 形状分下限，太不像球的直接不要
    """
    if prefer_bottom:
        prefer = "bottom"

    cands = _ball_candidates(frame, color, cfg, exclude_rect, min_shape)
    if not cands:
        return None

    if prefer == "nearest":
        pick = max(cands, key=lambda t: t[3])          # r 最大 = 最近
    elif prefer == "bottom":
        pick = max(cands, key=lambda t: t[2])          # cy 最大 = 最下方
    else:
        pick = cands[0]                               # 已按面积排好
    return pick[1], pick[2], pick[3]


_PALETTE = None
RESCUE_COLORS = ("red", "yellow", "green", "lightblue", "darkblue", "black")


def _palette(cfg):
    """读 calib/colors.json 的六个救援色锚点，只读一次。"""
    global _PALETTE
    if _PALETTE is not None:
        return _PALETTE
    try:
        import json
        from . import config
        with open(config.CALIB_DIR / "colors.json", encoding="utf-8") as f:
            data = json.load(f)
        _PALETTE = {k: (v["a"], v["b"]) for k, v in data.items()
                    if k in RESCUE_COLORS}
    except Exception:
        _PALETTE = {"red": (201, 180), "blue": (114, 85), "black": (128, 128)}
    return _PALETTE


SLOT_BOUNDS = (220, 420)     # 640 宽画面切成三段，边界可调


def find_slot(frame, cfg, color, bounds=None):
    """找目标球，顺便换算成"第几档"（1/2/3），给开环机械臂用。

    三个环都在画面里时按 x 排序算档位，最稳；
    视野不全时只能按绝对像素分档，依赖停车位置准不准。
    basis 说明这次是哪一种：
        sorted   —— 三个都看到，按排序算的，可信
        absolute —— 只看到目标，按像素边界估的，要小心
    """
    hit = find_target(frame, cfg, color)
    if hit is None:
        return None

    b = bounds or SLOT_BOUNDS
    res = detect(frame, cfg)

    if res["ok"]:
        xs = sorted(z["cx"] for z in res["zones"])
        idx = min(range(len(xs)), key=lambda i: abs(xs[i] - hit["cx"])) + 1
        basis = "sorted"
    else:
        idx = 1 if hit["cx"] < b[0] else (2 if hit["cx"] < b[1] else 3)
        basis = "absolute"

    return {"index": idx, "color": color, "conf": hit["conf"],
            "cx": hit["cx"], "cy": hit["cy"], "r": hit["r"],
            "src": hit["src"], "basis": basis}


BLUE_FAMILY = ("blue", "lightblue", "darkblue")


def _same_family(a, b):
    """两个颜色是不是"看着差不多"。

    蓝 / 浅蓝 / 深蓝在 Lab 里挨得近，按蓝球的阈值找蓝，深蓝的东西
    也会被判进来。所以这三个当成一家，撞了也走"取下方"的逻辑。
    """
    if a == b:
        return True
    return a in BLUE_FAMILY and b in BLUE_FAMILY


BALL_COLORS = ("red", "blue", "black")

# 形状分门槛按颜色分：黑球和黑环粘在一起，圆度天然低
SHAPE_MIN = {"red": 0.55, "blue": 0.55, "black": 0.25}


def _shape_min(color, default=None):
    if default is not None:
        return default
    return SHAPE_MIN.get(color, 0.45)



def _all_balls(frame, cfg, exclude_rect=None, min_shape=None, min_r=0):
    """画面里所有颜色的小球（红/蓝/黑），每个带颜色名。

    安置区的三只球颜色互不相同，所以"颜色"本身就能当身份用。
    返回 [{"color","area","cx","cy","r","shape"}, ...]
    """
    out = []
    for c in BALL_COLORS:
        need = _shape_min(c, min_shape)
        for area, cx, cy, r, shape in _ball_candidates(frame, c, cfg, exclude_rect):
            if shape < need or r < min_r:
                continue
            m = _interior_mean(frame, cx, cy, r) or (0.0, 0.0, 0.0)
            L, aa, bb = m
            out.append({"color": c, "area": area, "cx": cx, "cy": cy,
                        "r": r, "shape": shape,
                        "L": L, "a": aa, "b": bb,
                        "chroma": (aa * aa + bb * bb) ** 0.5})

    # 黑块如果落在别的球（红/蓝）的圆盘里，它其实是那个球的黑环/暗边
    others = [b for b in out if b["color"] != "black"]
    kept = []
    for b in out:
        if b["color"] == "black" and others:
            inside = any((b["cx"] - o["cx"]) ** 2 + (b["cy"] - o["cy"]) ** 2
                         <= (o["r"] * 1.15) ** 2 for o in others)
            if inside:
                continue
        kept.append(b)
    return kept


def judge_here(frame, cfg, color, min_r=25, center_ratio=0.92,
               carry_color=None, exclude_rect=None, min_shape=None,
               prefer="nearest", top_ratio=0.30):
    """停在某个球前面时：眼前这个球，是不是目标色的？

    以前问的是"画面里有没有目标色的球"，结果踩了坑：
    车停在蓝色球前时，下一个位置的黑色球在画面边缘露了一点，
    就被判成 YES，蓝色球被跳过。

    现在改成"先认眼前这个是啥，再看颜色对不对"：
        ① 红/蓝/黑三种球都找出来
        ② 形状分不够的丢掉（不是球的东西，比如机械臂零件）
        ③ 夹爪里夹着的那个（carry 颜色 + 在画面上方）也去掉
        ④ 取半径最大的那个 —— 半径大 = 离相机近 = 眼前这个
        ⑤ 它的颜色等于目标色才算 YES

    参数 min_r:        球半径下限（像素）
    参数 center_ratio: 目标允许偏离画面中心的比例
    参数 carry_color:  手里拿着的颜色（二维码第二位 B）
    参数 exclude_rect: 归一化矩形，中心落在里面的直接不要
    参数 min_shape:    形状分下限
    参数 prefer:       nearest=取最近的；bottom=取画面最下方
    参数 top_ratio:    "画面上方"的界线（占画面高度比例）

    返回 (是/否, 说明)
    """
    balls = _all_balls(frame, cfg, exclude_rect, min_shape, min_r=0)
    if not balls:
        return False, {"reason": "画面里没看到球", "color": None}

    h = frame.shape[0]

    # 去掉夹爪里夹着的那个：和 carry 同色、又待在画面上方
    if carry_color:
        kept = [b for b in balls
                if not (_same_family(b["color"], carry_color)
                        and b["cy"] < h * top_ratio)]
        if kept:                      # 全被去掉就别去掉（说明只有手里那个）
            balls = kept

    # 取离相机最近的那个
    if prefer == "bottom":
        front = max(balls, key=lambda b: b["cy"])
    else:
        front = max(balls, key=lambda b: b["r"])

    cx, cy, r = front["cx"], front["cy"], front["r"]
    shape = front["shape"]
    seen = front["color"]

    if r < min_r:
        return False, {"reason": "最近的球太小（r=%.0f，%s）" % (r, seen),
                       "color": seen, "cx": cx, "cy": cy, "r": r,
                       "shape": round(shape, 2), "want": color}

    w = frame.shape[1]
    off = abs(cx - w / 2.0) / (w / 2.0)
    if off > center_ratio:
        return False, {"reason": "%s 球偏得太多（%.0f%%）" % (seen, off * 100),
                       "color": seen, "cx": cx, "cy": cy, "r": r,
                       "shape": round(shape, 2), "want": color, "off": off}

    if not _same_family(seen, color):
        return False, {"reason": "眼前是 %s 球，不是 %s" % (seen, color),
                       "color": seen, "cx": cx, "cy": cy, "r": r,
                       "shape": round(shape, 2), "want": color, "off": off}

    return True, {"reason": "眼前是 %s 球（r=%.0f 形状分 %.2f L=%.0f a=%.0f b=%.0f 彩度=%.0f）"
                            % (seen, r, shape, front["L"], front["a"],
                               front["b"], front["chroma"]),
                  "color": seen, "cx": cx, "cy": cy, "r": r,
                  "shape": round(shape, 2), "want": color, "off": off,
                  "L": front["L"], "a": front["a"], "b": front["b"],
                  "chroma": front["chroma"], "n_balls": len(balls)}


def check_placed(frame, cx, cy, r, expected, cfg):
    """看这个环里是不是已经放好了 expected 颜色的球。

    三种结果：
        还没放   —— 环里空着（跟板子一个颜色）
        放对了   —— 环里有球，颜色等于 expected
        放错了   —— 环里有球，但颜色不对
    """
    import math

    z = cfg["ZONE"]
    lab = interior_lab(frame, cx, cy, r)
    if lab is None:
        return {"placed": False, "color": None, "conf": 0.0,
                "reason": "取不到环里的颜色"}

    L, a, b = lab
    board = board_lab(frame, cx, cy, r)
    if board is not None and abs(L - board[0]) < z["empty_tol"]:
        return {"placed": False, "color": None, "conf": 0.0,
                "reason": "环里还是空的"}

    pal = _palette(cfg)
    dists = {name: math.hypot(a - ab[0], b - ab[1]) for name, ab in pal.items()}
    order = sorted(dists.items(), key=lambda kv: kv[1])
    name, d1 = order[0]
    d2 = order[1][1] if len(order) > 1 else d1 + 50
    conf = 100.0 * max(0.0, 1.0 - d1 / max(1e-6, d2))

    ok = (name == expected) and conf > 25.0
    if not ok and conf <= 25.0:
        return {"placed": False, "color": name, "conf": conf,
                "reason": "环里有东西但认不准（%s）" % name}

    return {"placed": ok, "color": name, "conf": conf,
            "reason": "放对了" if ok else "放的是 %s，不是 %s" % (name, expected)}


class Stabilizer:
    """多帧稳定：同一个结果连续 need 帧才认，认了之后保持 hold_s 秒。

    霍夫和取色每帧都是独立算的，两帧差一点就会闪。
    这里把"连续 N 帧一致"当成一个事件，中间的小抖动不影响显示。
    """

    def __init__(self, need=5, hold_s=5.0):
        self.need = need
        self.hold_s = hold_s
        self.key = None
        self.hits = 0
        self.stable = None
        self.stamp = 0.0

    @staticmethod
    def _quality(res):
        """认得出来的区越多，这个结果越可信。"""
        return sum(1 for z in res["zones"] if z["id"])

    @staticmethod
    def _key(res):
        return (res.get("partial"),
                tuple(sorted(z["id"] for z in res["zones"])))

    def feed(self, res, now=None):
        if now is None:
            import time as _t
            now = _t.time()

        k = self._key(res)
        if k == self.key:
            self.hits += 1
        else:
            self.key, self.hits = k, 1

        need = self.need
        # 新结果比手上这个差（认得出来的区更少），要连续更久才换
        if self.stable is not None and self._quality(res) < self._quality(self.stable):
            need = self.need * 2

        if self.hits >= need:
            self.stable = res
            self.stamp = now
            return res

        if self.stable is not None and (now - self.stamp) < self.hold_s:
            return self.stable
        return res


def detect_stop(frame, cfg, cfg_key="ZONE"):
    """单个停车点：取离画面中心最近的那个环，判断它的球色。

    车停在哪一个环前面就认哪一个，不需要三个环同时进画面。
    返回 None 或 {id, name, cx, cy, r, has_ball, conf}。
    """
    z = cfg[cfg_key]
    rings = find_rings(frame, cfg)
    row = pick_row(rings, z.get("row_tol_px", 20))
    if not row:
        return None

    mid = frame.shape[1] / 2.0
    cx, cy, r = min(row, key=lambda p: abs(p[0] - mid))

    has_ball, color, conf = ball_in_ring(frame, cx, cy, r, cfg)
    return {
        "id": NAME_TO_ID.get(color, 0) if has_ball else 0,
        "name": color if has_ball else None,
        "cx": cx, "cy": cy, "r": r,
        "has_ball": has_ball,
        "conf": conf,
    }


def find_target(frame, cfg, color):
    """找指定颜色的球，返回 {cx, cy, r, conf, src} 或 None。

    先按环找（三个环都在画面时最准），找不到再按色块找
    （视野不全、球在边缘时用这个）。src 说明是哪种方式找到的。
    """
    res = detect(frame, cfg)
    for z in res["zones"]:
        if z["has_ball"] and z["name"] == color:
            return {"cx": z["cx"], "cy": z["cy"], "r": z["r"],
                    "conf": z["conf"], "src": "ring"}

    hit = find_ball(frame, color, cfg)
    if hit is not None:
        return {"cx": hit[0], "cy": hit[1], "r": hit[2],
                "conf": 60.0, "src": "blob"}
    return None


def pick(result, zone_id):
    """按区号取区，没有返回 None。zone_id 就是二维码第三位。"""
    for z in result.get("zones", []):
        if z["id"] == zone_id:
            return z
    return None


def pick_by_index(result, index):
    """按从左到右的位置取区（0/1/2）。

    球移走之后那个圈就没有颜色了，重识别时只能按位置找回来。
    """
    zones = result.get("zones", [])
    if 0 <= index < len(zones):
        return zones[index]
    return None


# 旧名字，tools/show_steps.py 还在用
_pick_row = pick_row
_interior_lab = interior_lab



