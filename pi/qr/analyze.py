#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分析二维码照片：解码 + 估算中心坐标

相机假设（可用参数改）：
    高 230mm、俯角 30°、无横滚、水平视场 92°（对应 100° 对角）
    QR 中心离地 100mm、边长 80mm

输出：每张图的 解码内容 / 像素宽度 / 估算距离 / 中心的世界坐标(相对相机正下方)
"""
import argparse
import glob
import json
import math
import os
import sys

import cv2
import numpy as np

# 允许 `python3 qr/analyze.py` 直接跑
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qr.task import parse_qr, describe   # noqa: E402

QR_MM = 80.0


def make_hfov(width, height, diag_deg=100.0):
    """由对角视场角算水平视场角"""
    diag = math.radians(diag_deg)
    d = math.hypot(width, height)
    # tan(hfov/2) = tan(dfov/2) * width / d
    return 2 * math.atan(math.tan(diag / 2) * width / d)


class Geometry:
    def __init__(self, cam_h_mm=230.0, tilt_deg=30.0, img_w=1280, img_h=720,
                 diag_fov=100.0):
        self.cam_h = cam_h_mm
        self.tilt = math.radians(tilt_deg)
        self.W, self.H = img_w, img_h
        self.hfov = make_hfov(img_w, img_h, diag_fov)
        self.f = (img_w / 2.0) / math.tan(self.hfov / 2.0)
        self.cx, self.cy = img_w / 2.0, img_h / 2.0

        # 相机基向量（世界：x 前、y 左、z 上）
        self.Zc = np.array([math.cos(self.tilt), 0.0, -math.sin(self.tilt)])
        self.Xc = np.array([0.0, -1.0, 0.0])
        self.Yc = np.cross(self.Zc, self.Xc)
        self.pos = np.array([0.0, 0.0, self.cam_h])

    def pixel_ray(self, u, v):
        a = (u - self.cx) / self.f
        b = (v - self.cy) / self.f
        return a * self.Xc + b * self.Yc + self.Zc

    def ground_point(self, u, v, h_obj=0.0):
        """像素 → (x, y, h)，世界坐标，单位 mm"""
        d = self.pixel_ray(u, v)
        if abs(d[2]) < 1e-9:
            return None
        t = (h_obj - self.pos[2]) / d[2]
        if t <= 0:
            return None
        p = self.pos + t * d
        return float(p[0]), float(p[1]), float(h_obj)

    def distance_along_axis(self, width_px):
        """由 QR 像素宽估算距离（沿光轴，mm）"""
        if width_px <= 0:
            return float("inf")
        return QR_MM * self.f / width_px


def decode(img):
    det = cv2.QRCodeDetector()
    try:
        data, pts, _ = det.detectAndDecode(img)
        if data and pts is not None:
            return data, np.array(pts).reshape(-1, 2)
    except Exception:
        pass
    try:
        ok, datas, pts, _ = det.detectAndDecodeMulti(img)
        if ok and datas:
            for d, p in zip(datas, pts):
                if d:
                    return d, np.array(p).reshape(-1, 2)
    except Exception:
        pass
    # 只检测
    try:
        ok, pts = det.detect(img)
        if ok and pts is not None:
            return None, np.array(pts).reshape(-1, 2)
    except Exception:
        pass
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pattern", nargs="?", default="qr_samples/*.jpg")
    ap.add_argument("--cam-h", type=float, default=230.0)
    ap.add_argument("--tilt", type=float, default=30.0)
    ap.add_argument("--qr-h", type=float, default=100.0, help="QR 中心离地高度 mm")
    ap.add_argument("--out", default="qr_out")
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    files = sorted(glob.glob(args.pattern))
    print("共 %d 张\n" % len(files))

    hdr = "%-10s %-9s %-14s %8s %8s %9s %9s" % (
        "文件", "解码", "内容", "宽px", "距离mm", "X_mm", "Y_mm")
    print(hdr)
    print("-" * len(hdr))

    results = []
    for f in files:
        img = cv2.imread(f)
        if img is None:
            continue
        h, w = img.shape[:2]
        geo = Geometry(args.cam_h, args.tilt, w, h)
        data, pts = decode(img)
        name = os.path.basename(f)[:8]

        if pts is None:
            print("%-10s %-9s %-14s %8s %8s %9s %9s"
                  % (name, "✗ 没找到", "-", "-", "-", "-", "-"))
            continue

        x0, y0 = pts[:, 0].min(), pts[:, 1].min()
        x1, y1 = pts[:, 0].max(), pts[:, 1].max()
        wpx = float(x1 - x0)
        cxp, cyp = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        dist = geo.distance_along_axis(wpx)
        g = geo.ground_point(cxp, cyp, args.qr_h)
        X, Y = (g[0], g[1]) if g else (float("nan"), float("nan"))

        if data:
            parsed = parse_qr(data)
            txt = data if parsed else "%s(格式?)" % data
            tag = "✓ 成功"
        else:
            parsed = None
            txt = "检测到但解不出"
            tag = "△ 未解"

        print("%-10s %-9s %-14s %8.0f %8.0f %9.0f %9.0f"
              % (name, tag, txt, wpx, dist, X, Y))

        # 标注图
        vis = img.copy()
        p = pts.astype(np.int32).reshape(-1, 1, 2)
        cv2.polylines(vis, [p], True, (0, 255, 0) if data else (0, 255, 255), 3)
        cv2.circle(vis, (int(cxp), int(cyp)), 5, (0, 0, 255), -1)
        cv2.putText(vis, "%s  %.0fpx  %.0fmm" % (data or "?", wpx, dist),
                    (int(x0), max(int(y0) - 12, 20)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (0, 255, 0) if data else (0, 255, 255), 2)
        cv2.imwrite(os.path.join(args.out, os.path.basename(f)), vis)

        results.append({
            "file": os.path.basename(f), "data": data,
            "parsed": list(parsed) if parsed else None,
            "width_px": round(wpx, 1), "dist_mm": round(dist, 1),
            "center_px": [round(cxp, 1), round(cyp, 1)],
            "world_mm": [round(X, 1), round(Y, 1)],
            "img_wh": [w, h],
        })

    ok = [r for r in results if r["data"]]
    print("\n解码成功 %d / %d 张" % (len(ok), len(files)))
    if ok:
        print("串口 TASK 参数示例: %s" % ",".join(ok[0]["parsed"] or []))
        print("任务含义: %s" % (describe(ok[0]["data"]) or "-"))

    with open(os.path.join(args.out, "results.json"), "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=2)
    print("结果已写入 %s/results.json" % args.out)


if __name__ == "__main__":
    main()
