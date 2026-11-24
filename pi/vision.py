#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视觉总入口：一帧图像 → 场景里有什么

把三个模块捏在一起，给 pi_main 一个统一接口：

    找彩色物体   ball_color.detect_balls_v2   （先找球再定色，抗反光）
    判球/圆台    detect_scene_v3.classify     （bulge+fill+aspect 打分）
    找排爆桶     bucket.detect_bucket         （黑色圆柱）

用法
----
    from vision import detect_scene, pick_target

    scene = detect_scene(frame)
    # {
    #   "items": [{"color":"red","kind":"ball","shape":"B","cx":320,"cy":240,
    #              "r":30,"area":2800,"conf":3}],
    #   "bucket": {"cx":410,"cy":300,"r":38,"conf":82} 或 None
    # }

    t = pick_target(scene, "B")          # 按二维码里的字母 B 找蓝球
    if t:
        print(t["cx"], t["cy"], t["kind"])
"""
import cv2

from ball_color import detect_balls_v2
from bucket import detect_bucket
from detect_scene_v3 import classify, features

# 二维码里的颜色字母 → ball_color 的颜色名
try:
    from qr.task import COLOR_WORD as _LETTER2WORD
except Exception:                                   # 独立使用时也要能用
    _LETTER2WORD = {"R": "red", "G": "green", "B": "blue", "Y": "yellow",
                    "L": "lightblue", "D": "darkblue", "K": "black"}

# 形状代号：和串口协议里 shape 字段一致
SHAPE_CODE = {"ball": "B", "frustum": "F"}


def detect_scene(frame, min_area=300, with_bucket=True, sat_min=55,
                 val_min=50):
    """一帧 → {"items": [...], "bucket": {...}|None}"""
    if frame is None:
        return {"items": [], "bucket": None}

    dets, mask, cnts = detect_balls_v2(frame, min_area, sat_min=sat_min,
                                       val_min=val_min, with_shapes=True)

    items = []
    for det, c in zip(dets, cnts):
        color, x, y, r, area, hsv_mean = det
        f = features(mask, c)
        if f is not None:
            kind, score = classify(f)
        else:
            kind, score = "ball", 1          # 极端情况下退回球
        items.append({"color": color, "kind": kind,
                      "shape": SHAPE_CODE.get(kind, "?"),
                      "cx": int(x), "cy": int(y), "r": int(r),
                      "area": int(area), "conf": int(score),
                      "hsv": hsv_mean})

    bucket = None
    if with_bucket:
        cands = detect_bucket(frame)
        if cands:
            cx, cy, r, area, conf = cands[0]
            bucket = {"cx": cx, "cy": cy, "r": r, "area": area,
                      "conf": int(conf)}

    return {"items": items, "bucket": bucket}


def pick_target(scene, want, want_kind=None):
    """按目标挑一个物体

    want      : 颜色字母（R/G/B/Y/L/D/K）或颜色名（red/blue...）
    want_kind : "ball" / "frustum" / None（不限）
    返回最合适的一个 item，没有就 None

    优先级：形状匹配 > 面积大（离得近、看得清）> 可信度高
    """
    if not scene or not scene.get("items"):
        return None
    word = _LETTER2WORD.get(want, want)

    cands = [it for it in scene["items"] if it["color"] == word]
    if not cands:
        return None
    if want_kind:
        same = [it for it in cands if it["kind"] == want_kind]
        if same:
            cands = same
    cands.sort(key=lambda it: (-it["area"], -it["conf"]))
    return cands[0]


def annotate(frame, scene, target=None):
    """画出来看（调试/预览用）"""
    vis = frame.copy()
    for it in scene.get("items", []):
        col = (0, 255, 0)
        cv2.circle(vis, (it["cx"], it["cy"]), it["r"], col, 2)
        cv2.putText(vis, "%s/%s" % (it["color"], it["shape"]),
                    (max(it["cx"] - 30, 2), max(it["cy"] - it["r"] - 6, 16)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, col, 2)
    b = scene.get("bucket")
    if b:
        cv2.circle(vis, (b["cx"], b["cy"]), b["r"], (0, 255, 255), 3)
        cv2.putText(vis, "BUCKET %d" % b["conf"],
                    (max(b["cx"] - 40, 2), max(b["cy"] - b["r"] - 6, 16)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2)
    if target:
        cv2.drawMarker(vis, (target["cx"], target["cy"]), (0, 0, 255),
                       cv2.MARKER_CROSS, 24, 2)
    return vis


if __name__ == "__main__":
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--save", default=None)
    ap.add_argument("--want", default=None, help="只挑这个颜色（如 B）")
    args = ap.parse_args()

    img = cv2.imread(args.image)
    if img is None:
        print("读不了图片:", args.image)
        raise SystemExit(1)

    scene = detect_scene(img)
    print(json.dumps(scene, ensure_ascii=False, indent=2, default=str))
    if args.want:
        t = pick_target(scene, args.want)
        print("\n目标:", t)
    if args.save:
        cv2.imwrite(args.save, annotate(img, scene,
                                        pick_target(scene, args.want)
                                        if args.want else None))
        print("标注图:", args.save)
