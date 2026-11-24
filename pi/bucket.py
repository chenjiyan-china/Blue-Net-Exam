#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""排爆桶识别（黑色圆筒）

实物：外径 62.5mm、内径 53.8mm、高 50.1mm，纯黑圆筒，立在浅色地面上。

思路
----
黑色靠"暗 + 不彩"判定（V 低、S 低），不靠色相 —— 色相在暗部毫无意义。
然后按"像不像一个立着的圆筒"筛：

    面积    别太小（远处噪点）也别太大（整片阴影）
    圆度    4πA/P²；正视是圆、斜视是椭圆，取 0.45 的门槛
    长宽比  圆筒侧视接近 1:1，太扁太细都不是
    填充率  轮廓内像素占外接框的比例，空洞太多说明是导线/支架

返回按"可信度"排序，取第一个即可。

用法
----
    python3 bucket.py 图片.jpg          # 单张测试，打印结果
    python3 bucket.py 图片.jpg --save out.jpg
    from bucket import detect_bucket
    cands = detect_bucket(frame)       # [(cx, cy, r, area, conf)]
"""
import argparse
import math

import cv2
import numpy as np

# 实物尺寸（mm），给"尺寸合理性"用
BUCKET_OD = 62.5
BUCKET_ID = 53.8
BUCKET_H = 50.1

# 黑色判定
DARK_V_MAX = 75      # 亮度上限
DARK_S_MAX = 90      # 饱和度上限（黑色不该有明显色彩）
# 形态学
OPEN_K = 5
CLOSE_K = 9

# 合理性闸门
MIN_AREA_PX = 700          # 小于这个不可能是桶（除非极远）
MAX_AREA_FRAC = 0.30       # 占全图超过 30% 的一律当阴影
CIRC_MIN = 0.45
ASP_MIN, ASP_MAX = 0.45, 2.20
FILL_MIN = 0.45


def dark_mask(hsv):
    """暗且不彩 → 黑色物体"""
    v = hsv[:, :, 2]
    s = hsv[:, :, 1]
    m = ((v <= DARK_V_MAX) & (s <= DARK_S_MAX)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN,
                         cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                   (OPEN_K, OPEN_K)))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE,
                         cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                   (CLOSE_K, CLOSE_K)))
    return m


def _score(area, circ, asp, fill, frame_area):
    """0~100 的可信度：越像"立着的圆筒"越高"""
    s = 0.0
    s += 40.0 * min(circ, 1.0)                     # 越圆越像
    s += 25.0 * min(fill / 0.85, 1.0)              # 填充饱满
    s += 20.0 * (1.0 - abs(asp - 1.0))             # 接近正方形/圆
    frac = area / float(frame_area)
    if 0.004 <= frac <= 0.12:                      # 合理的"占比"
        s += 15.0
    return max(0.0, min(100.0, s))


def detect_bucket(frame, v_max=None, s_max=None, debug=False):
    """返回 [(cx, cy, r, area, conf)]，按可信度从高到低"""
    if frame is None:
        return []
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    if v_max is not None or s_max is not None:
        v = hsv[:, :, 2]
        s = hsv[:, :, 1]
        m = ((v <= (v_max or DARK_V_MAX))
             & (s <= (s_max or DARK_S_MAX))).astype(np.uint8) * 255
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN,
                             cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                       (OPEN_K, OPEN_K)))
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE,
                             cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                       (CLOSE_K, CLOSE_K)))
    else:
        m = dark_mask(hsv)

    H, W = frame.shape[:2]
    frame_area = float(H * W)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL,
                               cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        area = cv2.contourArea(c)
        if area < MIN_AREA_PX or area > frame_area * MAX_AREA_FRAC:
            continue
        per = cv2.arcLength(c, True)
        if per <= 1:
            continue
        circ = 4 * math.pi * area / (per * per)
        if circ < CIRC_MIN:
            continue
        x, y, w, h = cv2.boundingRect(c)
        if h == 0:
            continue
        asp = w / float(h)
        if not (ASP_MIN <= asp <= ASP_MAX):
            continue
        fill = area / float(w * h)
        if fill < FILL_MIN:
            continue

        (cx, cy), r = cv2.minEnclosingCircle(c)
        conf = _score(area, circ, asp, fill, frame_area)
        if debug:
            print("  候选 (%3d,%3d) r=%2d area=%5d circ=%.2f asp=%.2f "
                  "fill=%.2f -> conf=%.0f"
                  % (cx, cy, r, area, circ, asp, fill, conf))
        out.append((int(cx), int(cy), int(r), int(area), conf))

    out.sort(key=lambda t: -t[4])
    return out


def annotate(frame, cands, top_only=True):
    vis = frame.copy()
    for i, (cx, cy, r, area, conf) in enumerate(cands):
        if top_only and i > 0:
            break
        cv2.circle(vis, (cx, cy), r, (0, 255, 255), 3)
        cv2.circle(vis, (cx, cy), 2, (0, 255, 255), -1)
        cv2.putText(vis, "BUCKET %d" % conf, (max(cx - 40, 4), max(cy - r - 8, 18)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    return vis


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--save", default=None)
    ap.add_argument("--v-max", type=int, default=None)
    ap.add_argument("--s-max", type=int, default=None)
    args = ap.parse_args()

    img = cv2.imread(args.image)
    if img is None:
        print("读不了图片:", args.image)
        return 1
    cands = detect_bucket(img, args.v_max, args.s_max, debug=True)
    print()
    if not cands:
        print("没找到像排爆桶的东西")
        return 1
    for i, (cx, cy, r, area, conf) in enumerate(cands):
        print("%d. 中心=(%3d,%3d) r=%2d 面积=%5d 可信度=%d"
              % (i + 1, cx, cy, r, area, conf))
    if args.save:
        cv2.imwrite(args.save, annotate(img, cands))
        print("标注图:", args.save)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
