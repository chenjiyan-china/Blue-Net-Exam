#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""球 / 圆台 分类器 v3

相比 v2 的改动（都由 132 张实测数据驱动）：
  1. 新增「合理性闸门」：fill / aspect / area，先剔除背景杂物再分类
  2. 黑色单独限制 aspect（电缆是细长条，asp>1.7）
  3. 平台 ROI 可选（比赛场地是白色圆盘时强烈建议开）
  4. 分类规则保持 v2 的最优形式（bulge+fill+aspect >= 2）

用法:
    python detect_scene_v3.py images/
    python detect_scene_v3.py images/ --platform
    python detect_scene_v3.py images/ --truth frustum
"""
import argparse
import glob
import os

import cv2
import numpy as np

COLORS = {
    "red":    {"draw": (0, 0, 255), "ranges": [((0, 120, 70), (10, 255, 255)),
                                              ((170, 120, 70), (180, 255, 255))]},
    "green":  {"draw": (0, 255, 0), "ranges": [((40, 80, 50), (85, 255, 255))]},
    "blue":   {"draw": (255, 0, 0), "ranges": [((95, 100, 50), (130, 255, 255))]},
    "yellow": {"draw": (0, 255, 255), "ranges": [((20, 100, 100), (35, 255, 255))]},
    "black":  {"draw": (160, 160, 160), "ranges": [((0, 0, 0), (180, 70, 60))]},
}

# ---- 合理性闸门（先筛"像不像一个物体"，再判"是什么"）----
GATE_FILL_MIN = 0.45      # 填充率太低 = 碎块/电缆
GATE_ASP_MIN = 0.35
GATE_ASP_MAX = 2.50
GATE_AREA_FRAC_MIN = 0.006    # 占全图比例；比赛现场需按实际距离重调
GATE_AREA_FRAC_MAX = 0.35
BLACK_ASP_MAX = 1.70      # 黑色额外限制：电缆又细又长


def build_mask(hsv, ranges):
    m = None
    for lo, hi in ranges:
        t = cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
        m = t if m is None else cv2.bitwise_or(m, t)
    k = np.ones((5, 5), np.uint8)
    return cv2.morphologyEx(cv2.morphologyEx(m, cv2.MORPH_OPEN, k),
                            cv2.MORPH_CLOSE, k)


def find_platform(hsv):
    """白色平台 ROI；找不到返回 None"""
    white = cv2.inRange(hsv, np.array((0, 0, 140), np.uint8),
                        np.array((180, 70, 255), np.uint8))
    k = np.ones((11, 11), np.uint8)
    white = cv2.morphologyEx(white, cv2.MORPH_CLOSE, k)
    white = cv2.morphologyEx(white, cv2.MORPH_OPEN, k)
    cnts, _ = cv2.findContours(white, cv2.RETR_EXTERNAL,
                               cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(c) < 0.05 * hsv.shape[0] * hsv.shape[1]:
        return None
    m = np.zeros(hsv.shape[:2], np.uint8)
    cv2.drawContours(m, [c], -1, 255, -1)
    return m


def row_width(blob, y, x0, x1):
    r = blob[y, x0:x1 + 1]
    c = np.where(r > 0)[0]
    return int(c.max() - c.min() + 1) if len(c) else 0


def features(mask, c):
    x, y, w, h = cv2.boundingRect(c)
    area = cv2.contourArea(c)
    hull = cv2.convexHull(c)
    ha = cv2.contourArea(hull)
    blob = np.zeros(mask.shape, np.uint8)
    cv2.drawContours(blob, [c], -1, 255, -1)
    ys = [min(max(int(y + f * h), y), y + h - 1) for f in (0.2, 0.5, 0.8)]
    w20, w50, w80 = [row_width(blob, t, x, x + w - 1) for t in ys]
    if w20 == 0 or w80 == 0 or w * h == 0:
        return None
    return dict(x=x, y=y, w=w, h=h, cx=int(x + w / 2), cy=int(y + h / 2),
                area=area, asp=w / h, fill=area / (w * h),
                bulge=w50 / ((w20 + w80) / 2),
                solidity=area / ha if ha > 0 else 0, contour=c)


def plausible(d, img_area, color):
    if d["fill"] < GATE_FILL_MIN:
        return False, "fill"
    if not (GATE_ASP_MIN <= d["asp"] <= GATE_ASP_MAX):
        return False, "asp"
    if d["area"] < img_area * GATE_AREA_FRAC_MIN:
        return False, "small"
    if d["area"] > img_area * GATE_AREA_FRAC_MAX:
        return False, "big"
    if color == "black" and d["asp"] > BLACK_ASP_MAX:
        return False, "black-asp"
    return True, ""


def classify(d):
    score = 0
    score += 1 if d["bulge"] >= 1.12 else 0
    score += 1 if d["fill"] >= 0.70 else 0
    score += 1 if d["asp"] >= 0.95 else 0
    return ("ball" if score >= 2 else "frustum"), score


def detect_frame(img, use_platform=False):
    """一帧 BGR → [dict(color, kind, cx, cy, w, h, area, ...)]

    这是本模块的"可复用入口"：不做读写文件，方便被 pi_main / vision.py 调用。
    """
    if img is None:
        return []
    H, W = img.shape[:2]
    img_area = H * W
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    plat = find_platform(hsv) if use_platform else None
    found = []

    for name, cfg in COLORS.items():
        m = build_mask(hsv, cfg["ranges"])
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            continue
        c = max(cnts, key=cv2.contourArea)
        d = features(m, c)
        if d is None:
            continue
        if plat is not None and plat[min(d["cy"], H - 1), min(d["cx"], W - 1)] == 0:
            continue
        ok, why = plausible(d, img_area, name)
        if not ok:
            continue
        kind, score = classify(d)
        d.update(color=name, kind=kind, score=score)
        found.append(d)
    return found


def process(path, outdir, use_platform):
    img = cv2.imread(path)
    if img is None:
        return []
    found = detect_frame(img, use_platform)
    vis = img.copy()

    for d in found:
        cfg = COLORS.get(d["color"], {"draw": (0, 255, 0)})
        if d["kind"] == "ball":
            cv2.circle(vis, (d["cx"], d["cy"]), int(max(d["w"], d["h"]) / 2),
                       cfg["draw"], 3)
        else:
            cv2.rectangle(vis, (d["x"], d["y"]),
                          (d["x"] + d["w"], d["y"] + d["h"]), cfg["draw"], 3)
        cv2.putText(vis, "%s:%s" % (d["color"], d["kind"]),
                    (d["x"], max(d["y"] - 8, 20)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.62, cfg["draw"], 2)

    cv2.imwrite(os.path.join(outdir, os.path.basename(path)), vis)
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("target")
    ap.add_argument("--out", default="out_v3")
    ap.add_argument("--platform", action="store_true")
    ap.add_argument("--truth", default=None)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    files = sorted(glob.glob(os.path.join(args.target, "*.jpg")))
    tot = cor = 0
    for f in files:
        found = process(f, args.out, args.platform)
        s = "  ".join("%s=%s" % (d["color"], d["kind"]) for d in found)
        print("%-18s %s" % (os.path.basename(f)[-17:], s))
        if args.truth:
            for d in found:
                tot += 1
                cor += (d["kind"] == args.truth)
    if args.truth and tot:
        print("\naccuracy: %d/%d = %.1f%%" % (cor, tot, 100.0 * cor / tot))


if __name__ == "__main__":
    main()
