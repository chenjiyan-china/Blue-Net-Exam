#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数值验证：高度补偿到底能修回多少误差（纯 numpy，不需要相机）

构造一个虚拟相机（高 250mm、俯角 30°），
把地面点投影成像素，标定出单应矩阵，
再投影不同高度的物体，比较「直接用地面积分」和「加高度补偿」的误差。

运行: python test_vision.py
"""
import math
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "pi"))

from vision_to_arm import (VisionToArm, fit_homography,  # noqa: E402
                           BALL_H, TARGET_H, ZONE_H)

# ---------------- 虚拟相机 ----------------
CAM_H = 250.0          # 离地高度 mm
TILT = math.radians(30)
F = 700.0              # 焦距（像素）
CX, CY = 640.0, 360.0  # 主点

# 相机基向量（世界系：x 前、y 左、z 上）
Z_C = np.array([math.cos(TILT), 0.0, -math.sin(TILT)])   # 光轴
X_C = np.array([0.0, -1.0, 0.0])                          # 图像向右
Y_C = np.cross(Z_C, X_C)                                  # 图像向下
CAM_POS = np.array([0.0, 0.0, CAM_H])


def project(P):
    """世界点 → 像素；点在相机后方返回 None"""
    d = np.array(P, dtype=float) - CAM_POS
    zc = float(d @ Z_C)
    if zc <= 1.0:
        return None
    u = F * float(d @ X_C) / zc + CX
    v = F * float(d @ Y_C) / zc + CY
    return u, v


def main():
    print("=" * 66)
    print(" 虚拟相机: 高 %.0fmm, 俯角 %.0f°, f=%.0fpx, 1280x720"
          % (CAM_H, math.degrees(TILT), F))
    print("=" * 66)

    # ---- 1. 用地面点标定 ----
    floor_world = []
    for x in (180, 300, 420, 540):
        for y in (-120, 0, 120):
            floor_world.append((x, y, 0.0))

    img_pts, wld_pts = [], []
    for x, y, z in floor_world:
        p = project((x, y, z))
        if p is None:
            continue
        if not (0 <= p[0] < 1280 and 0 <= p[1] < 720):
            continue
        img_pts.append(list(p))
        wld_pts.append([x, y])

    print("\n参与标定的地面点: %d 个" % len(img_pts))
    H = fit_homography(img_pts, wld_pts)
    v2a = VisionToArm(H, CAM_H, (0.0, 0.0))   # 相机在 (0,0) 正上方

    # 标定残差
    err = []
    for (u, v), (x, y) in zip(img_pts, wld_pts):
        fx, fy = v2a.pixel_to_floor(u, v)
        err.append(math.hypot(fx - x, fy - y))
    print("单应矩阵重投影误差: 平均 %.2f mm, 最大 %.2f mm"
          % (np.mean(err), np.max(err)))

    # ---- 2. 不同高度物体的定位误差 ----
    print("\n" + "-" * 66)
    print(" %-22s %-24s %-24s" % ("真实位置(mm)", "直接用地面积分", "加高度补偿"))
    print("-" * 66)

    cases = [
        ("排爆球  h=%.1f" % BALL_H, 300, 0, BALL_H),
        ("排爆球  h=%.1f" % BALL_H, 260, 60, BALL_H),
        ("转盘目标 h=%.0f" % TARGET_H, 320, -80, TARGET_H),
        ("安置区  h=0", 350, 0, ZONE_H),
    ]

    max_naive, max_fix = 0.0, 0.0
    for name, x, y, h in cases:
        p = project((x, y, h))
        if p is None:
            print("  %-20s 投影失败（超出视野）" % name)
            continue
        u, v = p
        nx, ny = v2a.pixel_to_floor(u, v)
        fx, fy, fz = v2a.pixel_to_object(u, v, h)

        e_naive = math.hypot(nx - x, ny - y)
        e_fix = math.hypot(fx - x, fy - y)
        max_naive = max(max_naive, e_naive)
        max_fix = max(max_fix, e_fix)

        print(" %-20s → (%6.1f,%6.1f) 误差 %5.1f | (%6.1f,%6.1f) 误差 %4.2f"
              % (name, nx, ny, e_naive, fx, fy, e_fix))

    print("-" * 66)
    print(" 最大误差: 不补偿 %.1f mm  →  补偿后 %.2f mm" % (max_naive, max_fix))
    print("=" * 66)

    # ---- 3. 参数敏感度 ----
    print("\n参数敏感度（球 h=%.1f, 真实位置 x=300）:" % BALL_H)
    p = project((300, 0, BALL_H))
    u, v = p
    for dx in (-20, -10, 0, 10, 20):
        v2 = VisionToArm(H, CAM_H, (dx, 0.0))
        fx, fy, _ = v2.pixel_to_object(u, v, BALL_H)
        print("   C 偏 %+3dmm → 算出 x=%.1f (误差 %+.1f mm)"
              % (dx, fx, fx - 300))
    for dh in (-5, 0, 5):
        fx, fy, _ = v2a.pixel_to_object(u, v, BALL_H + dh)
        print("   高度估偏 %+dmm → 算出 x=%.1f (误差 %+.1f mm)"
              % (dh, fx, fx - 300))


if __name__ == "__main__":
    main()
