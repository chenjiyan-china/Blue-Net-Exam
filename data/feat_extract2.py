#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""特征提取 v2：增加「是否在白色平台内」判定，用于剔除背景杂物

输出: features2.csv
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
OUT = os.path.join(WS, "car", "data", "features2.csv")
SCALE = 2


def cv(h, s, v):
    return (h * 255.0 / 180.0, s, v)


RANGES = {
    "red":    [(cv(0, 120, 70), cv(10, 255, 255)),
               (cv(170, 120, 70), cv(180, 255, 255))],
    "green":  [(cv(40, 80, 50), cv(85, 255, 255))],
    "blue":   [(cv(95, 100, 50), cv(130, 255, 255))],
    "yellow": [(cv(20, 100, 100), cv(35, 255, 255))],
    "black":  [(cv(0, 0, 0), cv(180, 70, 60))],
}


def largest_component(mask, max_pixels=None):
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
        if max_pixels and len(best) >= max_pixels:
            break
    return best


def platform_bbox(hsv):
    """白色平台的包围盒（用最大白色连通域）"""
    H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    white = (S < 70) & (V > 140)
    comp = largest_component(white)
    if len(comp) < 500:
        return None
    ys = [p[0] for p in comp]
    xs = [p[1] for p in comp]
    return min(xs), min(ys), max(xs), max(ys)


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

    rows = {}
    for y, x in comp:
        lo, hi = rows.get(y, (x, x))
        rows[y] = (min(lo, x), max(hi, x))

    def wid_at(f):
        yy = int(y0 + f * (h - 1))
        return (rows[yy][1] - rows[yy][0] + 1) if yy in rows else 0

    w20, w50, w80 = wid_at(0.2), wid_at(0.5), wid_at(0.8)
    if w20 == 0 or w80 == 0:
        return None

    cy, cx = ys.mean(), xs.mean()
    myy = ((ys - cy) ** 2).mean()
    mxx = ((xs - cx) ** 2).mean()
    mxy = ((ys - cy) * (xs - cx)).mean()
    tr = mxx + myy
    det = mxx * myy - mxy * mxy
    disc = max(tr * tr / 4 - det, 0)
    l1, l2 = tr / 2 + math.sqrt(disc), tr / 2 - math.sqrt(disc)
    ell = area / (math.pi * 2 * math.sqrt(l1) * 2 * math.sqrt(l2)) \
        if l1 > 0 and l2 > 0 else 0.0

    vv = v_channel[y0:y1 + 1, x0:x1 + 1].astype(np.float32)
    gy, gx = np.gradient(vv)
    g = np.sqrt(gx ** 2 + gy ** 2)
    sub = np.zeros_like(vv, dtype=bool)
    sub[ys - y0, xs - x0] = True
    edge = float(g[sub].mean()) / (float(vv[sub].mean()) + 1e-6)

    return dict(cx=float(cx), cy=float(cy), asp=w / h, fill=area / (w * h),
                bulge=w50 / ((w20 + w80) / 2), taper=w20 / w80,
                ell=ell, edge=edge, area=area)


def process(path, label):
    im = Image.open(path).convert("RGB")
    if SCALE > 1:
        im = im.resize((im.width // SCALE, im.height // SCALE), Image.BILINEAR)
    hsv = np.array(im.convert("HSV"))
    V = hsv[:, :, 2]
    plat = platform_bbox(hsv)

    out = []
    for color, rs in RANGES.items():
        H, S = hsv[:, :, 0].astype(np.int32), hsv[:, :, 1].astype(np.int32)
        m = np.zeros(H.shape, dtype=bool)
        for (h1, s1, v1), (h2, s2, v2) in rs:
            m |= (H >= h1) & (H <= h2) & (S >= s1) & (S <= s2) & (V >= v1) & (V <= v2)
        if m.sum() < 100:
            continue
        comp = largest_component(m, max_pixels=0)
        f = features(comp, V)
        if not f:
            continue
        if plat:
            x0, y0, x1, y1 = plat
            inside = (x0 <= f["cx"] <= x1) and (y0 <= f["cy"] <= y1)
        else:
            inside = False
        f.update(label=label, color=color, file=os.path.basename(path),
                 in_plat=int(inside))
        out.append(f)
    return out


def main():
    rows = []
    for p in sorted(glob.glob(os.path.join(BALL_DIR, "*.jpg"))):
        rows += process(p, "ball")
    for p in sorted(glob.glob(os.path.join(CONE_DIR, "*.jpg"))):
        rows += process(p, "frustum")
    with open(OUT, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["label", "color", "file", "in_plat",
                                           "cx", "cy", "asp", "fill", "bulge",
                                           "taper", "ell", "edge", "area"])
        w.writeheader()
        w.writerows(rows)
    n_in = sum(r["in_plat"] for r in rows)
    print("样本 %d，其中在平台内 %d" % (len(rows), n_in))


if __name__ == "__main__":
    main()
