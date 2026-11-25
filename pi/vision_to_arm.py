#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""像素坐标 → 机械臂基座坐标（含高度补偿）

背景
----
相机固定在车体上（eye-to-hand），一次标定全程有效。
但物体会挡视线：直接用"地面单应矩阵"算一个 10cm 高的球，会算远 20cm。
所以必须做高度补偿：

    p_floor = H · (u,v,1)                 # 先算到地面
    k       = (H_cam - h_obj) / H_cam
    p_obj   = C + (p_floor - C) · k       # 再按高度拉回来

    C = 相机正下方的地面点

坐标系（必须和电控统一）
------------------------
    x：车头向前为正（mm）
    y：车体左侧为正（mm）
    z：向上为正（mm），原点在地面

用法
----
    from vision_to_arm import VisionToArm, BALL_H, TARGET_H, ZONE_H

    v2a = VisionToArm.load("calib.json")
    x, y, z = v2a.pixel_to_object(u, v, BALL_H)
"""
import json
import time

import numpy as np

# ---------------- 目标高度（mm）----------------
TUBE_MM = 15.0              # 管子高度（现场实测 15.0mm）
BALL_D_MM = 39.8            # 排爆球直径
BALL_H = TUBE_MM + BALL_D_MM / 2.0      # 球心高度 ≈ 34.9

TARGET_H = 80.0 + 60.0 / 2.0            # 转盘 80mm + 目标 6cm 的一半 = 110
ZONE_H = 0.0                            # 安置区圆圈在地面

# 排爆桶（黑色圆筒）—— 注意：**桶不是抓取目标，是把球放进去的容器**
BUCKET_OD = 62.5
BUCKET_ID = 53.8
BUCKET_H = 50.1
BUCKET_RIM = BUCKET_H                # 桶口高度 ≈ 50.1mm
Z_DROP = BUCKET_RIM + 15.0           # 放球高度 ≈ 65mm（比桶口高一点，别磕到边）
BUCKET_TRACK_DIST = 215.0            # 桶中心到轨道中心 21.5cm（场地参数）

# 安置区：白板上三个黑环，环里的小球颜色决定区号（1 红 / 2 蓝 / 3 黑）
Z_ZONE = 10.0                        # 圆台放到板面上方 10mm（板基本贴地）
Z_CLEAR = 12.0                       # 拱小球的高度（球心高度，比板面略高）


class VisionToArm:
    def __init__(self, H, cam_height_mm=250.0, cam_ground_xy=(0.0, 0.0),
                 meta=None):
        self.H = np.array(H, dtype=np.float64).reshape(3, 3)
        self.H_inv = np.linalg.inv(self.H)
        self.cam_h = float(cam_height_mm)
        self.cx, self.cy = float(cam_ground_xy[0]), float(cam_ground_xy[1])
        self.meta = meta or {}

    # ---------------- 核心 ----------------
    def pixel_to_floor(self, u, v):
        """像素 → 地面坐标（mm），未做高度补偿"""
        p = self.H @ np.array([u, v, 1.0], dtype=np.float64)
        if abs(p[2]) < 1e-9:
            return float("nan"), float("nan")
        return float(p[0] / p[2]), float(p[1] / p[2])

    def pixel_to_object(self, u, v, h_obj):
        """像素 + 物体高度 → 机械臂基座坐标 (x, y, z)，mm"""
        x0, y0 = self.pixel_to_floor(u, v)
        k = (self.cam_h - float(h_obj)) / self.cam_h
        x = self.cx + (x0 - self.cx) * k
        y = self.cy + (y0 - self.cy) * k
        return x, y, float(h_obj)

    def grab(self, u, v, kind):
        """按目标类型取坐标：kind = 'ball' / 'target' / 'zone'"""
        h = {"ball": BALL_H, "target": TARGET_H, "zone": ZONE_H}[kind]
        return self.pixel_to_object(u, v, h)

    def serial_fields(self, x, y, z):
        """转成串口 GRAB 的三个参数"""
        return ["%.1f" % x, "%.1f" % y, "%.1f" % z]

    # ---------------- 存取 ----------------
    def save(self, path):
        data = {
            "H": self.H.tolist(),
            "cam_height_mm": self.cam_h,
            "cam_ground_xy": [self.cx, self.cy],
            "meta": self.meta,
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return path

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return cls(d["H"], d["cam_height_mm"], d["cam_ground_xy"], d.get("meta"))

    def __repr__(self):
        return ("VisionToArm(cam_h=%.1fmm, C=(%.1f, %.1f), "
                "H=[[%.4f,%.4f,%.1f],...])"
                % (self.cam_h, self.cx, self.cy,
                   self.H[0][0], self.H[0][1], self.H[0][2]))


def fit_homography(image_pts, world_pts):
    """从点对算单应矩阵（直接用 OpenCV，缺失时用内置 DLT）"""
    img = np.array(image_pts, dtype=np.float64).reshape(-1, 2)
    wld = np.array(world_pts, dtype=np.float64).reshape(-1, 2)
    if len(img) < 4:
        raise ValueError("至少要 4 个点")

    try:
        import cv2
        H, _ = cv2.findHomography(img, wld, 0)
        if H is not None:
            return H
    except Exception:
        pass

    # ---- 内置 DLT（不需要 OpenCV）----
    A = []
    for (u, v), (x, y) in zip(img, wld):
        A.append([-u, -v, -1, 0, 0, 0, u * x, v * x, x])
        A.append([0, 0, 0, -u, -v, -1, u * y, v * y, y])
    A = np.array(A)
    _, _, Vt = np.linalg.svd(A)
    return Vt[-1].reshape(3, 3)


def reprojection_error(H, image_pts, world_pts):
    """每个点的重投影误差（mm）"""
    H = np.array(H, dtype=np.float64).reshape(3, 3)
    errs = []
    for (u, v), (x, y) in zip(image_pts, world_pts):
        p = H @ np.array([u, v, 1.0])
        px, py = p[0] / p[2], p[1] / p[2]
        errs.append(((px - x) ** 2 + (py - y) ** 2) ** 0.5)
    return errs


if __name__ == "__main__":
    # 自检：用一组已知点验证单应 + 高度补偿
    img = [[320, 300], [640, 300], [640, 420], [320, 420]]
    wld = [[300, -100], [300, 100], [500, 100], [500, -100]]
    H = fit_homography(img, wld)
    errs = reprojection_error(H, img, wld)
    print("单应矩阵:\n", np.round(H, 6))
    print("重投影误差(mm):", [round(e, 3) for e in errs])
