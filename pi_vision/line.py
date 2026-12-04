"""line.py —— 黑线循迹

场上赛道 300mm 宽、两侧有 10~15mm 黑胶线，对比度远高于"浅灰赛道 vs 米黄地"，
所以循迹只认黑线。

输出：
    e      中线横向偏差（mm，右为正）
    theta  航向误差（度）
    q      质量 0~100（用于主控降速/丢线保护）
"""

import cv2
import numpy as np


def _dark_mask(frame):
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    v = hsv[..., 2]
    s = hsv[..., 1]
    # 黑线：暗 + 低饱和（排除深色但饱和的物料）
    mask = ((v < 90) & (s < 120)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 15), np.uint8))
    return mask


def _peaks(profile, min_ratio=0.35):
    """在一维投影上找两条黑线的峰位"""
    if profile.max() <= 0:
        return []
    thr = profile.max() * min_ratio
    idx = np.where(profile >= thr)[0]
    if len(idx) == 0:
        return []
    groups, cur = [], [idx[0]]
    for i in idx[1:]:
        if i - cur[-1] <= 6:
            cur.append(i)
        else:
            groups.append(cur)
            cur = [i]
    groups.append(cur)
    return [int(np.mean(g)) for g in groups if len(g) >= 3]


def track(frame, cfg):
    """返回 dict(e, theta, q, center, width_px) """
    H, W = frame.shape[:2]
    y0 = int(H * (1 - cfg["LINE"]["roi_bottom"]))
    roi = frame[y0:, :]
    mask = _dark_mask(roi)

    # 上/下两条带，用来算航向
    def band_center(frac0, frac1):
        h = mask.shape[0]
        band = mask[int(h * frac0):int(h * frac1), :]
        if band.size == 0:
            return None
        prof = band.sum(axis=0).astype(np.float32)
        prof = np.convolve(prof, np.ones(9) / 9.0, mode="same")
        p = _peaks(prof)
        if len(p) >= 2:
            return (p[0] + p[-1]) / 2.0, abs(p[-1] - p[0]), 100.0
        if len(p) == 1:
            half = cfg["LINE"]["expected_half_width_px"]
            p0 = p[0] + half if p[0] < W / 2 else p[0] - half
            return p[0], None, 45.0
        return None

    low = band_center(0.55, 1.0)
    up = band_center(0.0, 0.45)
    if low is None:
        return dict(e=0.0, theta=0.0, q=0.0, center=None, width_px=None)

    center, width_px, q = low
    cx = W / 2.0

    # 有两条线时，用车道宽反推像素当量，比标定更抗透视
    if width_px and width_px > 10:
        mm_per_px = cfg["LINE"]["track_width_mm"] / width_px
    else:
        mm_per_px = cfg["LINE"]["mm_per_px_default"]

    e = (center - cx) * mm_per_px

    theta = 0.0
    if up is not None and up[0] is not None:
        dy_mm = (H - y0) * 0.55 * mm_per_px     # 两条带的纵向间距
        theta = np.degrees(np.arctan2((low[0] - up[0]) * mm_per_px, max(1.0, dy_mm)))

    return dict(e=float(e), theta=float(theta), q=float(q),
                center=float(center), width_px=width_px)
