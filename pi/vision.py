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
from detect_scene_v3 import classify, detect_frame, features

# 二维码里的颜色字母 → ball_color 的颜色名
try:
    from qr.task import COLOR_WORD as _LETTER2WORD
except Exception:                                   # 独立使用时也要能用
    _LETTER2WORD = {"R": "red", "G": "green", "B": "blue", "Y": "yellow",
                    "L": "lightblue", "D": "darkblue", "K": "black"}

# 形状代号：和串口协议里 shape 字段一致
SHAPE_CODE = {"ball": "B", "frustum": "F"}


def _from_v2(frame, min_area, sat_min, val_min):
    """第一路：先按饱和度找球，再在球内定色（抗反光，但怕"彩色背景"）"""
    dets, mask, cnts = detect_balls_v2(frame, min_area, sat_min=sat_min,
                                       val_min=val_min, with_shapes=True)
    items = []
    for det, c in zip(dets, cnts):
        color, x, y, r, area, hsv_mean = det
        f = features(mask, c)
        if f is not None:
            kind, score = classify(f)
            w, h = int(f["w"]), int(f["h"])
        else:
            kind, score = "ball", 1
            w = h = int(r) * 2
        items.append({"color": color, "kind": kind,
                      "shape": SHAPE_CODE.get(kind, "?"),
                      "cx": int(x), "cy": int(y), "r": int(r),
                      "w": w, "h": h,
                      "area": int(area), "conf": int(score),
                      "hsv": hsv_mean})
    return items


def _from_v3(frame, palette=None):
    """第二路：逐色掩膜 + 闸门（背景本身颜色很重时更靠得住）

    want="all"：这里两路要互补，球也要，所以不能只取圆台
    """
    from detect_scene_v3 import to_items
    return to_items(detect_frame(frame, want="all", palette=palette), frame)


# 颜色的参考色相（用于"按任务色板校正"）
HUE_REF = {"red": 0, "yellow": 25, "green": 60, "blue": 110,
           "lightblue": 105, "darkblue": 118}


def _snap_palette(items, palette):
    """把颜色"就近吸附"到任务给的颜色集合里

    现场光线偏暖时黄色可能落到 H≈6，和红色撞车 —— 但只要知道本局只有
    {浅蓝, 深蓝, 黄} 三种颜色，就能把 H≈6 判成黄而不是红。
    """
    if not palette:
        return items
    pal = [p for p in palette if p in HUE_REF]
    if not pal:
        return items
    out = []
    for it in items:
        c = it["color"]
        if c in palette or c not in HUE_REF or not it.get("hsv"):
            out.append(it)
            continue
        h = it["hsv"][0]
        best, bd = None, 999
        for p in pal:
            ref = HUE_REF[p]
            d = min(abs(h - ref), 180 - abs(h - ref))
            if d < bd:
                best, bd = p, d
        if best and bd <= 28:
            it = dict(it)
            it["color"] = best
            it["snapped_from"] = c
        out.append(it)
    return out


def _drop_ignore(items, height, bottom_frac=None):
    """丢掉画面最下面的目标（机械臂夹爪常年在那儿）"""
    from detect_scene_v3 import IGNORE_BOTTOM_FRAC
    lim = height * (IGNORE_BOTTOM_FRAC if bottom_frac is None else bottom_frac)
    return [it for it in items if it["cy"] < lim]


def _merge(primary, extra):
    """合并两路结果：primary 优先，extra 里"没被盖住"的补进来"""
    out = list(primary)
    for e in extra:
        covered = False
        for p in out:
            d = ((e["cx"] - p["cx"]) ** 2 + (e["cy"] - p["cy"]) ** 2) ** 0.5
            if d < max(p["r"], 20) * 0.8:
                covered = True
                break
        if not covered:
            out.append(e)
    out.sort(key=lambda t: t["cx"])
    return out


def detect_scene(frame, min_area=300, with_bucket=False, sat_min=55,
                 val_min=50, palette=None, want=None):
    """一帧 → {"items": [...], "bucket": {...}|None}

    palette : 本局允许的颜色集合（如 ["darkblue","lightblue","yellow"]），
              用来把"黄/红撞色"这类歧义按任务色板纠正
    want    : "frustum" 只留圆台 / "ball" 只留球 / None 全都要

    with_bucket 默认关：排爆桶在**另一个任务点**，抓球的时候画面里根本没有，
    每帧跑一遍只会白花时间、还可能把暗角误判成桶。
    """
    if frame is None:
        return {"items": [], "bucket": None}

    if want == "frustum":
        # 圆台任务：先走逐色掩膜（能认深蓝/浅蓝/黄/黑），不够再补 v2
        items = _from_v3(frame, palette)
        if len(items) < 2:
            items = _merge(items, _from_v2(frame, min_area, sat_min, val_min))
    else:
        # 小球任务：先走"先找球再定色"（只有红绿蓝），不够再用 v3 兜底
        items = _from_v2(frame, min_area, sat_min, val_min)
        if len(items) < 2:
            items = _merge(items, _from_v3(frame, palette))

    H = frame.shape[0]
    items = _drop_ignore(items, H)
    items = _snap_palette(items, palette)
    if want:
        items = [it for it in items if it["kind"] == want]

    bucket = None
    if with_bucket:
        cands = detect_bucket(frame)
        if cands:
            d = cands[0]
            bucket = {"cx": d["cx"], "cy": d["cy"], "r": d["r"],
                      "w": d["w"], "h": d["h"], "area": d["area"],
                      "conf": int(d["conf"])}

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
