"""objects.py 补充：地面距离换算 + 黑区检测（坡道/终点用）

row_to_ground：给一个像素行 v，返回它在水平地面上的距离（mm）。
  原理：相机光轴下俯 α，像素行 v 对应的射线俯角 φ = α + atan((v-cy)/f)，
        地面距离 = h / tan(φ)。不需要单应矩阵，只要知道 h 和 α。
"""

import math

import cv2
import numpy as np


def _fpx(optics, img_w):
    return optics["fx"] * (img_w / float(optics["ref_width"]))


def row_to_ground(v, optics, img_w, img_h):
    f = _fpx(optics, img_w)
    cy = optics["cy"] if optics["cy"] is not None else img_h / 2.0
    alpha = math.radians(optics["tilt_deg"])
    phi = alpha + math.atan((v - cy) / f)
    if phi <= math.radians(2.0):        # 接近或高于地平线
        return 99999.0
    return optics["height_mm"] / math.tan(phi)


def find_dark_blob(frame, v_max=70, min_area=800):
    """找画面里最大的暗区（坡道是黑色）。返回 dict 或 None"""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = (hsv[..., 2] < v_max).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    area = cv2.contourArea(c)
    if area < min_area:
        return None
    x, y, w, h = cv2.boundingRect(c)
    H, W = frame.shape[:2]
    return dict(box=(x, y, w, h), area=area, ratio=area / float(W * H),
                top=y, center=(x + w / 2.0, y + h / 2.0), w=w, h=h)


def ground_point(u, v, optics, img_w, img_h):
    """贴地特征（圆环、坡道口）的像素点 → (dx, forward, slant)，单位 mm

    用完整针孔射线求交，不做任何近似：
        射线方向 dir = (u-cx, v-cy, f)
        forward_dir = f·cosα − (v-cy)·sinα
        down_dir    = (v-cy)·cosα + f·sinα
        t = h / down_dir
    这样斜着看的点也不会算歪（之前用 sqrt(D²-dx²) 在偏轴处会出负数）。
    """
    f = _fpx(optics, img_w)
    cx0 = optics["cx"] if optics["cx"] is not None else img_w / 2.0
    cy0 = optics["cy"] if optics["cy"] is not None else img_h / 2.0
    a = math.radians(optics["tilt_deg"])
    vy = v - cy0
    down = vy * math.cos(a) + f * math.sin(a)
    if down <= 1e-6:                       # 视线在地平线或以上
        return 0.0, 99999.0, 99999.0
    t = optics["height_mm"] / down
    forward = t * (f * math.cos(a) - vy * math.sin(a))
    dx = t * (u - cx0) - optics["lateral_mm"]
    slant = t * math.sqrt((u - cx0) ** 2 + vy ** 2 + f * f)
    return dx, forward, slant


def color_ratio(frame_small, palette, name, radius=26.0):
    """某一类颜色占画面的比例（终点区用）"""
    c = palette.get(name)
    if c is None:
        return 0.0
    lab = cv2.cvtColor(frame_small, cv2.COLOR_BGR2Lab)
    a = lab[..., 1].astype(np.int16) - int(c["a"])
    b = lab[..., 2].astype(np.int16) - int(c["b"])
    m = (a * a + b * b) <= int(radius * radius)
    return float(m.mean())
