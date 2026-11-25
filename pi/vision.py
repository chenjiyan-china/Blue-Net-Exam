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


def _from_v3(frame):
    """第二路：逐色掩膜 + 闸门（背景本身颜色很重时更靠得住）"""
    import cv2
    hsv_img = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    items = []
    for d in detect_frame(frame):
        w, h = int(d["w"]), int(d["h"])
        cx, cy = int(d["cx"]), int(d["cy"])
        x0, y0 = max(cx - w // 2, 0), max(cy - h // 2, 0)
        roi = hsv_img[y0:y0 + h, x0:x0 + w]
        if roi.size:
            m = roi.reshape(-1, 3).mean(axis=0)
            hsv_mean = (int(m[0]), int(m[1]), int(m[2]))
        else:
            hsv_mean = (0, 0, 0)
        items.append({"color": d["color"], "kind": d["kind"],
                      "shape": SHAPE_CODE.get(d["kind"], "?"),
                      "cx": cx, "cy": cy,
                      "r": int(max(w, h) / 2),
                      "w": w, "h": h, "area": int(d["area"]),
                      "conf": int(d.get("score", 1)),
                      "hsv": hsv_mean})
    return items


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
                 val_min=50):
    """一帧 → {"items": [...], "bucket": {...}|None}

    with_bucket 默认关：排爆桶在**另一个任务点**，抓球的时候画面里根本没有，
    每帧跑一遍只会白花时间、还可能把暗角误判成桶。
    需要时（专门的桶任务）显式传 with_bucket=True。

    两路识别取长补短：
      ① 先按"饱和+够亮"找球（对反光稳）—— 背景是白/灰时最准
      ② 如果 ① 找得少（<2 个），再跑一遍"逐色掩膜+闸门"兜底
         —— 背景是木桌/黄地面时，① 会把整幅连成一块，② 反而能挑出来
    """
    if frame is None:
        return {"items": [], "bucket": None}

    items = _from_v2(frame, min_area, sat_min, val_min)
    if len(items) < 2:
        items = _merge(items, _from_v3(frame))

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
