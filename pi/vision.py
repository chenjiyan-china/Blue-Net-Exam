#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视觉总入口：一帧图像 → 场景里有什么

把几个识别模块捏在一起，给 pi_main 一个统一接口。

为什么要有两路检测
------------------
单靠一种方法总会在某种场景失效，所以跑两路、互补：

① v2「先找球再定色」（ball_color.detect_balls_v2）
   先按"饱和度 + 亮度"找色块，再在色块内部投票定颜色。
   优点：抗反光；缺点：背景本身就是彩色（木桌、黄地面）时，
   整幅画面会连成一块，什么都找不到。

② v3「逐色掩膜 + 门槛」（detect_scene_v3.detect_frame）
   每种颜色单独做掩膜，再用面积/圆度/填充率/锥度过滤。
   优点：背景再花也能挑出目标；缺点：慢一点，也怕两个目标粘一起。

策略（见 detect_scene 的实现）：
  · want="ball"    → 先跑 ①，找不到再用 ② 兜底
  · want="frustum" → 先跑 ②（能认深蓝/浅蓝/黄/黑），不够再用 ① 补
  · 两路合并时按中心距离去重，同一个东西只留一个

每一项的格式都是统一的 dict：
    {"color", "kind", "shape", "cx", "cy", "r", "w", "h",
     "area", "conf", "hsv"}

    color : 颜色名（red/green/blue/yellow/lightblue/darkblue/black）
    kind  : "ball" 球 / "frustum" 圆台
    shape : 串口里用的代号 "B" / "F"
    cx,cy : 框中心（像素）
    r     : 外接圆半径（给距离/大小判断用）
    w,h   : 外接矩形（画框用）
    conf  : 置信度（形状打分的分数，越大越像）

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
    from colors import COLOR_WORD as _LETTER2WORD
except Exception:                                   # 独立使用时也要能用
    _LETTER2WORD = {"R": "red", "G": "green", "B": "blue", "Y": "yellow",
                    "L": "lightblue", "D": "darkblue", "K": "black"}

# 形状代号：和串口协议里 shape 字段一致
SHAPE_CODE = {"ball": "B", "frustum": "F"}


def _from_v2(frame, min_area, sat_min, val_min):
    """第一路：先按饱和度找球，再在球内定色（抗反光，但怕"彩色背景"）"""
    ret = detect_balls_v2(frame, min_area, sat_min=sat_min,
                          val_min=val_min, with_shapes=True)
    # 防御：万一某条返回路径没按约定给三元组，也不要让整帧崩掉
    if isinstance(ret, tuple) and len(ret) == 3:
        dets, mask, cnts = ret
    else:
        dets, mask, cnts = (ret or []), None, []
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


def filter_want(items, want):
    """按任务类型挑目标

    ⚠ 关键教训（2026-11-30 现场）：绿色小球的 taper 会剧烈抖动
      （同一颗球实测 0.94 / 0.99 / 1.05 / 1.17 / 1.30+ 都出现过），
      靠 taper 判"球/圆台"会把球判成 frustum、甚至 other，然后被过滤掉，
      表现就是"球明明在画面正中，却偶尔识别不到"。

    所以：
      want="ball"    -> **不再看形状**，颜色对得上的候选全当球
                        （站位 3 只找球，形状信息不可靠，宁可宽松）
      want="frustum" -> 仍按 taper 判（转盘上同时有球和圆台，必须区分）
    """
    if want == "ball":
        keep = []
        for it in items:
            it = dict(it)
            it["kind"], it["shape"] = "ball", "B"
            keep.append(it)
        return keep

    keep = []
    for it in items:
        if it["kind"] == want:
            keep.append(it)
            continue
        taper = it.get("taper")
        if taper is None:
            continue
        # 正规圆台 taper 在 0.6~0.95（底大口小）或 1.10~1.60（倒着放）
        # >1.6 是细长畸形块（多半是阴影/边缘），两边都不收
        if want == "frustum" and (taper <= 0.95 or 1.10 <= taper <= 1.60):
            it = dict(it)
            it["kind"], it["shape"] = "frustum", "F"
            keep.append(it)
    return keep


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
        items = filter_want(items, want)

    bucket = None
    if with_bucket:
        cands = detect_bucket(frame)
        if cands:
            # 桶是"立在地上、在车前"的东西：优先选**画面下半部、靠近中间**的，
            # 别被右上角的阴影/黑线抢走（实测直接取 cands[0] 会选到角落的阴影）
            H, W = frame.shape[0], frame.shape[1]
            low = [c for c in cands if c["cy"] > H * 0.35]
            pool = low or cands

            def score(c):
                near_center = 1.0 - abs(c["cx"] - W / 2.0) / (W / 2.0)
                lower = min(max((c["cy"] / float(H) - 0.35) / 0.65, 0.0), 1.0)
                size = min(c["area"] / 20000.0, 1.0)
                return 0.5 * near_center + 0.3 * lower + 0.2 * size

            d = max(pool, key=score)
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
