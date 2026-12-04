"""turntable.py —— 转盘三点自标定

  转盘面上 3 个物料、120° 均在 Ø200 圆上，构成一个**边长 173.21mm 的正三角形**。
  用这个已知三角形去拟合图像里的 3 个点：
      像素当量 mm/px（= 尺度）
     盘心位置
    每个物料的真实位置
  于是不需要知道盘面高度（50~100mm 不确定），也不需要地面单应。
"""

import math
from collections import deque

import cv2
import numpy as np

SIDE_MM = 100.0 * math.sqrt(3.0)      # Ø200 圆上 120° 三点的弦长 = R·√3 ≈ 173.21mm
DISC_D_MM = 300.0

# 正三角形的规范模板（单位 mm，质心放在原点）
_MODEL = np.array([[0.0, 0.0],
                   [SIDE_MM, 0.0],
                   [SIDE_MM / 2.0, SIDE_MM * math.sqrt(3) / 2.0]])
_MODEL = _MODEL - _MODEL.mean(axis=0)


def _to_complex(pts):
    return np.array([complex(float(x), float(y)) for x, y in pts])


def _fit_similarity(model_pts, img_pts):
    """复平面最小二乘：p = c*m + t，c 同时给出尺度与旋转

    返回 (c, t, rms)，rms 单位是像素。
    """
    m = _to_complex(model_pts)
    p = _to_complex(img_pts)
    mc, pc = m - m.mean(), p - p.mean()
    denom = np.sum(np.abs(mc) ** 2)
    if denom < 1e-9:
        return None, None, 1e9
    c = np.sum(pc * np.conj(mc)) / denom
    t = p.mean() - c * m.mean()
    pred = c * mc + p.mean()
    rms = float(np.sqrt(np.mean(np.abs(p - pred) ** 2)))
    return c, t, rms


def fit_equilateral(img_pts):
    """3 个图像点 → 与正三角形做相似变换拟合

    返回 dict(ok, scale_mm_per_px, center_px, angle_deg, rms_px, order)
    对 3 个点的 6 种对应关系全部试一遍，取残差最小的。
    """
    pts = np.asarray(img_pts, dtype=float).reshape(3, 2)
    # 图像坐标 y 向下，转成 y 向上更符合直觉
    p_up = np.column_stack([pts[:, 0], -pts[:, 1]])
    best = None
    for order in ((0, 1, 2), (1, 2, 0), (2, 0, 1),
                  (0, 2, 1), (2, 1, 0), (1, 0, 2)):
        c, t, rms = _fit_similarity(_MODEL, p_up[list(order)])
        if c is None:
            continue
        if best is None or rms < best[3]:
            best = (c, t, order, rms)

    c, t, order, rms = best
    scale = abs(c)
    if scale < 1e-9:
        return dict(ok=False, rms_px=rms)
    mm_per_px = 1.0 / scale
    center_model = complex(0, 0)
    center_img = c * center_model + t
    angle = math.degrees(math.atan2(c.imag, c.real))
    # 侧边长度一致性检查：三条边应该接近 173.21mm
    sides = []
    for i in range(3):
        a, b = pts[i], pts[(i + 1) % 3]
        sides.append(math.hypot(*(a - b)) * mm_per_px)
    return dict(ok=True, mm_per_px=mm_per_px,
                center_px=(float(center_img.real), float(-center_img.imag)),
                angle_deg=angle, rms_px=rms, order=order,
                sides_mm=sides,
                residual_mm=rms * mm_per_px)


def find_disc(frame, cfg):
    """兜底：Hough 找 Ø300 白盘，返回 (center, radius_px, mm_per_px)"""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (7, 7), 0)
    circles = cv2.HoughCircles(gray, cv2.HOUGH_GRADIENT, dp=1.2, minDist=200,
                               param1=100, param2=40,
                               minRadius=int(frame.shape[1] * 0.08),
                               maxRadius=int(frame.shape[1] * 0.45))
    if circles is None:
        return None
    x, y, r = max(circles[0], key=lambda c: c[2])
    return (float(x), float(y)), float(r), DISC_D_MM / (2 * r)


class TurntableTracker:
    """跨帧跟踪：估计转速、判断停转、预测停止相位"""

    def __init__(self, window=6):
        self.hist = deque(maxlen=window)     # (t, angle)
        self.last = None

    def reset(self):
        self.hist.clear()
        self.last = None

    def update(self, t, fit):
        if not fit or not fit.get("ok"):
            return None
        ang = fit["angle_deg"]
        # 解卷绕，避免 ±180 跳变
        if self.hist:
            prev = self.hist[-1][1]
            while ang - prev > 180:
                ang -= 360
            while ang - prev < -180:
                ang += 360
        self.hist.append((t, ang))
        if len(self.hist) >= 2:
            (t0, a0), (t1, a1) = self.hist[0], self.hist[-1]
            dt = max(1e-3, t1 - t0)
            omega = (a1 - a0) / dt              # 度/秒
        else:
            omega = 0.0
        stopped = abs(omega) < 6.0              # <6°/s 视为停转
        self.last = dict(omega=omega, stopped=stopped, angle=ang,
                         fit=fit)
        return self.last

    def predict_angle(self, dt):
        if not self.last:
            return None
        return self.last["angle"] + self.last["omega"] * dt

def plane_to_robot(u, v, mm_per_px, optics, img_w, img_h):
    """转盘平面上的点可得车体系 (dx, dy, dist)

    相机下俯 alpha，图像 y 向下。已知该平面处的像素当量 mm_per_px，
    则沿光轴的距离 Z = mm_per_px * f，图像纵向偏移 Y = (v-cy)*mm_per_px。
    在世界系里：
        forward = Z*cos(a) - Y*sin(a)
        lateral = (u-cx)*mm_per_px
    """
    f = optics["fx"] * (img_w / float(optics["ref_width"]))
    cx0 = optics["cx"] if optics["cx"] is not None else img_w / 2.0
    cy0 = optics["cy"] if optics["cy"] is not None else img_h / 2.0
    a = math.radians(optics["tilt_deg"])
    Z = mm_per_px * f
    Y = (v - cy0) * mm_per_px
    forward = Z * math.cos(a) - Y * math.sin(a)
    lateral = (u - cx0) * mm_per_px - optics["lateral_mm"]
    dist = mm_per_px * math.sqrt(f * f + (u - cx0) ** 2 + (v - cy0) ** 2)
    return lateral, forward, dist
