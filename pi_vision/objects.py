"""objects.py —— 颜色分类 + 目标定位 + 单目测距

核心思路（很重要）：
  不追求"精确的绝对坐标"，只输出三样东西：
    dx  —— 目标相对画面中心的横向偏移（mm，右为正）
    dy  —— 目标在车体前方的距离（mm）
    dist—— 目标到相机的斜距（mm）
  机械臂用 dx/dy 做闭环逼近，不需要知道自己的关节角。

测距公式（已知尺寸法）：
    dist = D_real_mm * f_px / 目标像素宽度
  Ø40 球 / Ø50 锥台底座 / 80mm 二维码 都能用，误差 ±3~5mm。
"""

import json
import math

import cv2
import numpy as np


# ---------------------------------------------------------------- 标定数据
def load_palette(path):
    """colors.json: {"red": {"a": 160.2, "b": 178.5, "radius": 24, "L": 129, "L_tol": 60}, ...}"""
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    out = {}
    for name, v in raw.items():
        if name.startswith("_"):
            continue
        out[name] = dict(a=float(v["a"]), b=float(v["b"]),
                         radius=float(v.get("radius", 24.0)),
                         L=float(v.get("L", 128)), L_tol=float(v.get("L_tol", 255)))
    return out


def white_balance(bgr, gains):
    """gains=(b,g,r)，现场用白纸标定的通道增益"""
    b, g, r = cv2.split(bgr.astype(np.float32))
    b *= gains[0]
    g *= gains[1]
    r *= gains[2]
    return cv2.merge([b, g, r]).clip(0, 255).astype(np.uint8)


# ---------------------------------------------------------------- 颜色分类
def classify_patch(lab_patch, palette, mask=None):
    """对一小块区域判色。mask 给定时只统计掩膜内像素。返回 (name, conf)"""
    if lab_patch.size == 0:
        return None, 0
    if mask is not None and mask.size:
        Lm, am, bm = cv2.mean(lab_patch, mask=cv2.resize(
            mask, (lab_patch.shape[1], lab_patch.shape[0])))[:3]
    else:
        Lm, am, bm = [float(v) for v in cv2.mean(lab_patch)[:3]]
    a, b = float(am), float(bm)
    best, best_r = None, 1e9
    for name, c in palette.items():
        d = math.hypot(a - c["a"], b - c["b"])
        if d < best_r:
            best, best_r = name, d
    if best is None:
        return None, 0
    r = palette[best]["radius"]
    if best_r > r:
        return None, 0
    conf = 100.0 * (1.0 - best_r / r)
    return best, max(0.0, min(100.0, conf))


def _mask_by_color(lab, c, radius):
    """在 a/b 平面上做圆域掩膜，比 HSV 阈值抗亮度变化；
    L 只做粗筛（±L_tol），避免浅蓝/深蓝这类同色相不同亮度的串色"""
    a = lab[..., 1].astype(np.int16)
    b = lab[..., 2].astype(np.int16)
    L = lab[..., 0].astype(np.int16)
    da = a - int(c["a"])
    db = b - int(c["b"])
    d2 = da * da + db * db
    m = (d2 <= int(radius * radius)).astype(np.uint8)
    if "L" in c:
        m &= (np.abs(L - int(c["L"])) <= int(c.get("L_tol", 255))).astype(np.uint8)
    m *= 255
    k = np.ones((3, 3), np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, k, iterations=1)
    return cv2.morphologyEx(m, cv2.MORPH_CLOSE, k, iterations=2)


# ---------------------------------------------------------------- 定位与测距
def locate(cx_px, cy_px, w_px, D_mm, z_mm, optics, img_w, img_h):
    """像素 → (dx, dy, dist)"""
    f = optics["fx"] * (img_w / float(optics["ref_width"]))
    cx0 = optics["cx"] if optics["cx"] is not None else img_w / 2.0
    cy0 = optics["cy"] if optics["cy"] is not None else img_h / 2.0

    dist = D_mm * f / max(1.0, w_px)              # 斜距
    dx = (cx_px - cx0) * dist / f                 # 横向偏移 mm
    h = optics["height_mm"]
    vert = max(0.0, h - z_mm)
    ground = math.sqrt(max(0.0, dist * dist - vert * vert))   # 水平距离
    dy = math.sqrt(max(0.0, ground * ground - dx * dx))       # 前方距离
    return dx - optics["lateral_mm"], dy, dist


def detect_colored(frame_small, palette, classes, optics, cfg):
    """对每个类别找色块，返回候选列表（按面积从大到小）"""
    lab = cv2.cvtColor(frame_small, cv2.COLOR_BGR2Lab)
    H, W = frame_small.shape[:2]
    det = cfg["DETECT"]
    found = []

    for cid, meta in classes.items():
        c = palette.get(meta["name"])
        if c is None:
            continue
        radius = cfg["COLOR"]["radius_black"] if meta["name"] == "black" else c["radius"]
        mask = _mask_by_color(lab, c, radius)
        cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in cnts:
            area = cv2.contourArea(cnt)
            if area < det["min_area_px"] or area > det["max_area_px"]:
                continue
            x, y, w, h = cv2.boundingRect(cnt)
            fill = area / float(max(1, w * h))
            if fill < det["min_fill"]:
                continue
            ar = w / float(max(1, h))
            if ar < 0.35 or ar > 2.8:          # 细长条（黑线/接缝）直接丢掉
                continue
            M = cv2.moments(cnt)
            if M["m00"] <= 0:
                continue
            cx = M["m10"] / M["m00"]
            cy = M["m01"] / M["m00"]
            # 只用轮廓内部求色，避免外接框四角把背景色平均进来
            cmask = np.zeros((h, w), np.uint8)
            cv2.drawContours(cmask, [cnt - [x, y]], -1, 255, -1)
            patch = lab[y:y + h, x:x + w]
            _name, conf_color = classify_patch(patch, palette, mask=cmask)
            conf = min(conf_color, 100.0 * fill)
            dx, dy, dist = locate(cx, cy, w, meta["D_mm"], meta["z_mm"], optics, W, H)
            found.append(dict(id=cid, name=meta["name"], cx=cx, cy=cy,
                              w=w, h=h, area=area, conf=conf,
                              dx=dx, dy=dy, dist=dist, box=(x, y, w, h)))

    found.sort(key=lambda d: -d["area"])
    if len(found) > 1:
        # 同位置同色只留一个
        keep = [found[0]]
        for f in found[1:]:
            if all(abs(f["cx"] - k["cx"]) > 0.5 * k["w"] or
                   abs(f["cy"] - k["cy"]) > 0.5 * k["h"] for k in keep):
                keep.append(f)
        found = keep
    return found


# ---------------------------------------------------------------- 黑球（安置区）
def detect_black_ball(frame_small, optics, cfg):
    """黑球与黑圈同色，靠 Hough 圆 + 顶部高光判定"""
    gray = cv2.cvtColor(frame_small, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    circles = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, dp=1.2, minDist=30,
                               param1=80, param2=26,
                               minRadius=12, maxRadius=80)
    if circles is None:
        return []
    out = []
    for x, y, r in np.round(circles[0]).astype(int):
        roi = gray[max(0, y - r):y + r, max(0, x - r):x + r]
        if roi.size == 0:
            continue
        # 球面上亮下暗，标准差比平面圆环大
        if roi.std() < 18:
            continue
        dx, dy, dist = locate(x, y, 2 * r, 40.0, 40.0, optics,
                              frame_small.shape[1], frame_small.shape[0])
        out.append(dict(id=0, name="zoneball", cx=x, cy=y, w=2 * r, h=2 * r,
                        conf=min(100.0, roi.std()), dx=dx, dy=dy, dist=dist))
    return out
