#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 numpy + PIL 提取球/圆台几何特征（不需要 OpenCV）

输出 CSV：label,color,asp,fill,bulge,taper,ell,edge,area
用法: python feat_extract.py
"""
import csv
import glob
import math
import os
from collections import deque

import numpy as np
from PIL import Image

WS = r"C:\Users\13336\Documents\deepseek-harness\default-workspace"
BALL_DIR = os.path.join(WS, "pi_images")
CONE_DIR = r"C:\Users\13336\Pictures\圆台"
OUT = os.path.join(WS, "car", "data", "features.csv")

SCALE = 2                      # 降到 1/2 分辨率，速度 x4

# HSV 阈值（PIL 的 HSV 与 OpenCV 不同：H 0-255, S/V 0-255）
def hsv_ranges():
    def cv(h, s, v):
        return (h * 255.0 / 180.0, s, v)
    r = {
        "red":    [(cv(0, 120, 70), cv(10, 255, 255)),
                   (cv(170, 120, 70), cv(180, 255, 255))],
        "green":  [(cv(40, 80, 50), cv(85, 255, 255))],
        "blue":   [(cv(95, 100, 50), cv(130, 255, 255))],
        "yellow": [(cv(20, 100, 100), cv(35, 255, 255))],
        "black":  [(cv(0, 0, 0), cv(180, 70, 60))],
    }
    return r


RANGES = hsv_ranges()


def largest_component(mask):
    """返回最大连通域的像素坐标列表，找不到返回 []"""
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    best = []
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys, xs):
        if seen[y0, x0]:
            continue
        q = deque([(y0, x0)])
        seen[y0, x0] = True
        comp = []
        while q:
            y, x = q.pop()
            comp.append((y, x))
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny, nx = y + dy, x + dx
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    q.append((ny, nx))
        if len(comp) > len(best):
            best = comp
        if len(best) > 0.5 * len(ys):
            break
    return best


def features(comp, v_channel):
    if len(comp) < 50:
        return None
    ys = np.array([p[0] for p in comp])
    xs = np.array([p[1] for p in comp])
    y0, y1 = ys.min(), ys.max()
    x0, x1 = xs.min(), xs.max()
    w, h = x1 - x0 + 1, y1 - y0 + 1
    area = len(comp)
    if w < 5 or h < 5:
        return None

    # 宽度轮廓
    rows = {}
    for y, x in comp:
        lo, hi = rows.get(y, (x, x))
        rows[y] = (min(lo, x), max(hi, x))
    def wid_at(f):
        y = int(y0 + f * (h - 1))
        if y in rows:
            return rows[y][1] - rows[y][0] + 1
        return 0
    w20, w50, w80 = wid_at(0.2), wid_at(0.5), wid_at(0.8)
    if w20 == 0 or w80 == 0:
        return None

    # 二阶矩 -> 等效椭圆
    cy, cx = ys.mean(), xs.mean()
    myy = ((ys - cy) ** 2).mean()
    mxx = ((xs - cx) ** 2).mean()
    mxy = ((ys - cy) * (xs - cx)).mean()
    tr = mxx + myy
    det = mxx * myy - mxy * mxy
    disc = max(tr * tr / 4 - det, 0)
    l1 = tr / 2 + math.sqrt(disc)
    l2 = tr / 2 - math.sqrt(disc)
    if l1 <= 0 or l2 <= 0:
        ell = 0.0
    else:
        a = 2 * math.sqrt(l1)
        b = 2 * math.sqrt(l2)
        ell = area / (math.pi * a * b)

    # 内部边缘强度（顶面边界会让梯度变大）
    vv = v_channel[y0:y1 + 1, x0:x1 + 1].astype(np.float32)
    gy, gx = np.gradient(vv)
    g = np.sqrt(gx ** 2 + gy ** 2)
    sub = np.zeros_like(vv, dtype=bool)
    sub[ys - y0, xs - x0] = True
    edge = float(g[sub].mean()) / (float(vv[sub].mean()) + 1e-6)

    return dict(asp=w / h, fill=area / (w * h),
                bulge=w50 / ((w20 + w80) / 2), taper=w20 / w80,
                ell=ell, edge=edge, area=area)


def process(path, label):
    im = Image.open(path).convert("RGB")
    if SCALE > 1:
        im = im.resize((im.width // SCALE, im.height // SCALE), Image.BILINEAR)
    arr = np.array(im)
    hsv = np.array(im.convert("HSV"))
    H = hsv[:, :, 0].astype(np.int32)
    S = hsv[:, :, 1].astype(np.int32)
    V = hsv[:, :, 2]

    out = []
    for color, rs in RANGES.items():
        m = np.zeros(H.shape, dtype=bool)
        for (h1, s1, v1), (h2, s2, v2) in rs:
            m |= (H >= h1) & (H <= h2) & (S >= s1) & (S <= s2) & (V >= v1) & (V <= v2)
        if m.sum() < 100:
            continue
        comp = largest_component(m)
        f = features(comp, V)
        if f:
            f.update(label=label, color=color, file=os.path.basename(path))
            out.append(f)
    return out


def main():
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    rows = []
    for p in sorted(glob.glob(os.path.join(BALL_DIR, "*.jpg"))):
        rows += process(p, "ball")
    for p in sorted(glob.glob(os.path.join(CONE_DIR, "*.jpg"))):
        rows += process(p, "frustum")
    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["label", "color", "file", "asp",
                                           "fill", "bulge", "taper", "ell",
                                           "edge", "area"])
        w.writeheader()
        w.writerows(rows)
    print("样本数: %d  -> %s" % (len(rows), OUT))
    for lab in ("ball", "frustum"):
        n = sum(1 for r in rows if r["label"] == lab)
        print("  %-8s %d" % (lab, n))


if __name__ == "__main__":
    main()
