#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地分析二维码照片（不依赖 OpenCV）

只做两件事：
  1. 找出画面里二维码的外接旋转框 → 中心像素、边长像素
  2. 按相机模型反算它的世界坐标（相对相机正下方）

相机假设：高 230mm、俯角 30°、对角视场 100°、QR 边长 80mm、
          QR 中心离地 100mm（画面里能看出纸是竖着的）
"""
import glob
import math
import os
import sys
from collections import deque

import numpy as np
from PIL import Image

QR_MM = 80.0
CAM_H = 230.0
TILT = math.radians(30.0)
DIAG_FOV = 100.0
QR_H = 100.0


def hfov_from_diag(w, h, diag_deg):
    d = math.hypot(w, h)
    return 2 * math.atan(math.tan(math.radians(diag_deg) / 2) * w / d)


def components(mask):
    """返回 [ (ys, xs) ] 每个连通域"""
    h, w = mask.shape
    seen = np.zeros_like(mask, bool)
    out = []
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
        out.append(comp)
    return out


def obb(xs, ys):
    """旋转外接框：返回 (cx, cy, w, h, angle_deg)"""
    cx, cy = xs.mean(), ys.mean()
    dx, dy = xs - cx, ys - cy
    mxx, myy, mxy = (dx * dx).mean(), (dy * dy).mean(), (dx * dy).mean()
    theta = 0.5 * math.atan2(2 * mxy, mxx - myy)
    c, s = math.cos(theta), math.sin(theta)
    p = c * dx + s * dy
    q = -s * dx + c * dy
    w = p.max() - p.min()
    h = q.max() - q.min()
    # 用框的中心（比质心稳）
    pc = (p.max() + p.min()) / 2
    qc = (q.max() + q.min()) / 2
    ccx = cx + c * pc - s * qc
    ccy = cy + s * pc + c * qc
    return float(ccx), float(ccy), float(w), float(h), math.degrees(theta)


def dilate8(m, it=1):
    """8 邻域膨胀，把二维码的离散模块连成一块"""
    for _ in range(it):
        m = (m | np.roll(m, 1, 0) | np.roll(m, -1, 0)
             | np.roll(m, 1, 1) | np.roll(m, -1, 1)
             | np.roll(np.roll(m, 1, 0), 1, 1) | np.roll(np.roll(m, 1, 0), -1, 1)
             | np.roll(np.roll(m, -1, 0), 1, 1) | np.roll(np.roll(m, -1, 0), -1, 1))
    return m


def analyze(path):
    im = Image.open(path).convert("L")
    W, H = im.size
    a = np.array(im)

    # 二维码是纯黑，纸是白；固定阈值更稳
    mask = a < 95
    dmask = dilate8(mask, 2)

    best = None
    for comp in components(dmask):
        if len(comp) < 3000:
            continue
        ys = np.array([p[0] for p in comp])
        xs = np.array([p[1] for p in comp])
        bw = xs.max() - xs.min() + 1
        bh = ys.max() - ys.min() + 1
        ar = bw / bh
        if not (0.55 <= ar <= 1.80):
            continue
        if bw * bh < 8000:
            continue
        score = bw * bh
        if best is None or score > best[0]:
            best = (score, xs, ys, bw, bh)

    if best is None:
        return None

    _, xs, ys, bw, bh = best
    cx, cy, w, h, ang = obb(xs.astype(float), ys.astype(float))
    # 去掉膨胀带来的 4px + 原图暗块边缘
    w = max(w - 6, 1)
    h = max(h - 6, 1)
    fill = len(xs) / float(bw * bh)

    # ---- 相机几何 ----
    hf = hfov_from_diag(W, H, DIAG_FOV)
    f = (W / 2.0) / math.tan(hf / 2.0)
    u0, v0 = W / 2.0, H / 2.0
    Zc = np.array([math.cos(TILT), 0.0, -math.sin(TILT)])
    Xc = np.array([0.0, -1.0, 0.0])
    Yc = np.cross(Zc, Xc)
    P0 = np.array([0.0, 0.0, CAM_H])

    aa = (cx - u0) / f
    bb = (cy - v0) / f
    d = aa * Xc + bb * Yc + Zc
    t = (QR_H - P0[2]) / d[2]
    P = P0 + t * d

    dist_axis = QR_MM * f / w       # 由像素宽估算的沿光轴距离
    dist_direct = float(np.linalg.norm(P - P0))

    return dict(size=(W, H), cx=cx, cy=cy, w=w, h=h, ang=ang,
                fill=fill, f=f, hfov=math.degrees(hf),
                X=float(P[0]), Y=float(P[1]), Z=float(P[2]),
                dist_axis=dist_axis, dist_direct=dist_direct)


def main():
    pat = sys.argv[1] if len(sys.argv) > 1 else r"C:\Users\13336\Pictures\QR码\*.jpg"
    files = sorted(glob.glob(pat))
    print("相机假设: 高 %.0fmm, 俯角 %.0f°, 对角视场 %.0f°, QR %.0fmm@离地%.0fmm"
          % (CAM_H, math.degrees(TILT), DIAG_FOV, QR_MM, QR_H))
    print()
    hdr = "%-10s %6s %8s %8s %7s %7s %7s %8s" % (
        "文件", "宽px", "u", "v", "X_mm", "Y_mm", "距离mm", "倾角°")
    print(hdr)
    print("-" * len(hdr))

    rows = []
    for f in files:
        r = analyze(f)
        name = os.path.basename(f)[:8]
        if r is None:
            print("%-10s 没找到二维码" % name)
            continue
        print("%-10s %6.0f %8.0f %8.0f %7.0f %7.0f %7.0f %8.1f"
              % (name, r["w"], r["cx"], r["cy"],
                 r["X"], r["Y"], r["dist_direct"], r["ang"]))
        rows.append((name, r))

    if rows:
        xs = [r["X"] for _, r in rows]
        ds = [r["dist_direct"] for _, r in rows]
        print("\nX 范围: %.0f ~ %.0f mm   距离范围: %.0f ~ %.0f mm"
              % (min(xs), max(xs), min(ds), max(ds)))
        print("画面宽度 %.0fpx 时 f=%.0fpx, 水平视场 %.1f°"
              % (rows[0][1]["size"][0], rows[0][1]["f"], rows[0][1]["hfov"]))


if __name__ == "__main__":
    main()
