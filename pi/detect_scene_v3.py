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
    # 色相区间互不重叠（一个像素只归属一种颜色），避免"黄红都算"
    # 现场光线偏暖时黄色会掉到 H≈6，所以黄的起点压到 5，红只留 0~5 和 162~180
    "red":    {"draw": (0, 0, 255), "ranges": [((0, 110, 60), (5, 255, 255)),
                                              ((162, 110, 60), (180, 255, 255))]},
    "yellow": {"draw": (0, 255, 255), "ranges": [((5, 175, 60), (35, 255, 255))]},
    "green":  {"draw": (0, 255, 0), "ranges": [((35, 80, 50), (88, 255, 255))]},
    "blue":   {"draw": (255, 0, 0), "ranges": [((88, 100, 50), (132, 255, 255))]},
    "black":  {"draw": (160, 160, 160), "ranges": [((0, 0, 0), (180, 255, 60))]},
}

# 浅蓝 / 深蓝怎么分
#
# ⚠ 2026-12-04 现场实测（两个圆台同时出现在画面里，转盘停稳）：
#     深蓝：H≈117  S≈255  V≈155
#     浅蓝：H≈105  S≈215  V≈170
#   -> **V 几乎分不开（155 vs 170）**，而 H 有明显间隔（105 vs 117）。
#   所以主判据用 H，V 只在拿不到 H 时兜底。
#
#   现场要微调：
#       export CAR_BLUE_SPLIT_H=111     # H <= 它 -> 浅蓝；> 它 -> 深蓝
#       export CAR_BLUE_SPLIT_V=185     # 兜底（只在没算出 H 时用）
BLUE_SPLIT_H = int(os.environ.get("CAR_BLUE_SPLIT_H", "111"))
BLUE_SPLIT_V = int(os.environ.get("CAR_BLUE_SPLIT_V", "185"))
BLUE_LIGHT = "lightblue"
BLUE_DARK = "darkblue"

# ---- 合理性闸门（先筛"像不像一个物体"，再判"是什么"）----
GATE_FILL_MIN = 0.45      # 填充率太低 = 碎块/电缆
GATE_ASP_MIN = 0.35
GATE_ASP_MAX = 2.50
GATE_AREA_FRAC_MIN = 0.006    # 占全图比例；比赛现场需按实际距离重调
GATE_AREA_FRAC_MAX = 0.18     # 再大就是桌面/墙面，不是目标
BLACK_ASP_MAX = 1.70      # 黑色额外限制：电缆又细又长

# 锥度闸门：w20/w80（上宽/下宽）。圆台明显收口，球接近 1.0
TAPER_FRUSTUM_MAX = 0.90      # ≤ 这个值 = 上窄下宽 -> 圆台
TAPER_FRUSTUM_MIN = 1.11      # ≥ 这个值 = 上宽下窄 -> 也是圆台（倒着放）
TAPER_HARD_MIN = 0.50         # 超出这个范围就是畸形块（多半是桌面/阴影）
TAPER_HARD_MAX = 2.00

# 怎么调（按现象查表）
# -------------------
#   现象                              改哪个
#   --------------------------------  ------------------------------------
#   目标老是漏                        GATE_AREA_FRAC_MIN 调小 /
#                                     GATE_FILL_MIN 调小
#   桌面/墙被当成目标                  GATE_AREA_FRAC_MAX 调小
#   碎块、电缆被当成目标               GATE_FILL_MIN 调大
#   圆柱（球）被当成圆台               TAPER_FRUSTUM_MAX/​MIN 往 1.0 收
#   圆台被当成球                       TAPER_FRUSTUM_MAX 调大（更严）
#   夹爪被当成目标                     IGNORE_BOTTOM_FRAC 调小（忽略更多）
#
# 锥度 = w20 / w80（目标上 20% 处宽度 ÷ 下 80% 处宽度）
#   圆台（底大口小） 0.6~0.9      球 0.95~1.05      倒着放的圆台 > 1.1

# 画面最下面这条带子不算目标（机械臂夹爪常年在这里）
IGNORE_BOTTOM_FRAC = 0.90


def build_mask(hsv, ranges):
    """把若干 HSV 区间合成一张二值掩膜，并且先开运算去噪、再闭运算补洞。
    
    参数
    ----
    hsv    : cv2.cvtColor(frame, COLOR_BGR2HSV) 的结果
    ranges : [((H,S,V)下限, (H,S,V)上限), ...]，多个区间会取并集
    
    返回
    ----
    0/255 的单通道掩膜（和 hsv 同尺寸）"""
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
    """量某一行的白色像素宽度（用来算锥度）。
    
    参数
    ----
    blob : 单目标的二值掩膜（前景 255）
    y    : 要量的那一行
    x0,x1: 只在这个横向范围内找
    
    返回
    ----
    这一行最左到最右的像素数；整行都是 0 则返回 0"""
    r = blob[y, x0:x1 + 1]
    c = np.where(r > 0)[0]
    return int(c.max() - c.min() + 1) if len(c) else 0


def features(mask, c):
    """把一条轮廓换算成"形状特征"，后面判球/圆台就靠它。
    
    返回的 dict 字段
    ----------------
    x,y,w,h   外接矩形（左上角 + 宽高）
    cx,cy     矩形中心（像素）
    area      轮廓面积
    asp       长宽比 w/h
    fill      填充率 area/(w*h)：实心约 0.7~0.8，空心/碎片更低
    w20/w50/w80  目标高度 20%/50%/80% 处的宽度
    bulge     中间鼓不鼓 = w50 / ((w20+w80)/2)，球 >1.1
    taper     锥度 = w20/w80；圆台明显偏离 1，球接近 1
    solidity  面积/凸包面积，越接近 1 越"实心"
    
    返回 None 表示这条轮廓量不出有效的 w20/w80（太小或全空）。"""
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
                w20=w20, w50=w50, w80=w80,
                taper=w20 / w80 if w80 else 1.0,
                solidity=area / ha if ha > 0 else 0, contour=c)


def plausible(d, img_area, color):
    """第一道闸门：这东西"像不像一个物体"（还不管它是什么颜色）。
    
    挡掉的典型东西：碎块、电缆、整片桌面、超出画面的斑点。
    返回 (是否通过, 不通过的原因字符串)。"""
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
    """判球 / 圆台 —— 主要看"锥度"

    实测（现场三个圆台，640x480）：
        深蓝 w20/w80=0.85  浅蓝 0.69  黄 0.74
        球接近 1.00
    所以锥度一旦明显偏离 1，就是圆台；只有"上下差不多宽 + 填得满 + 够圆"才算球。
    """
    taper = d.get("taper", 1.0)
    if taper < TAPER_HARD_MIN or taper > TAPER_HARD_MAX:
        return "other", 0          # 畸形块：桌面/阴影/多目标粘连
    if taper <= TAPER_FRUSTUM_MAX or taper >= TAPER_FRUSTUM_MIN:
        return "frustum", 3
    if d["fill"] >= 0.72 and 0.85 <= d["asp"] <= 1.18 and d["bulge"] >= 1.05:
        return "ball", 3
    return "frustum", 1


def _hue_of(it):
    """取一个检测结果的色相：原始 d 里叫 hue，转成 item 后叫 hsv[0]"""
    h = it.get("hue")
    if h is not None:
        return h
    hsv = it.get("hsv")
    return hsv[0] if hsv else None


def blue_split(hsv, d):
    """浅蓝 / 深蓝怎么分：**先看色相 H，拿不到再看亮度 V**

    为什么改成 H：现场两个圆台同时出现时，深蓝 H≈117 / 浅蓝 H≈105，
    而两者的 V 只差 15（155 vs 170），V 分不开、还随曝光漂。

    返回 (颜色名, 用于判定的数值)
    """
    # 自己从轮廓里算 —— 不在 d 上取，避免"hue 还没填"时退化成看 V
    h = None
    try:
        m = np.zeros(hsv.shape[:2], np.uint8)
        cv2.drawContours(m, [d["contour"]], -1, 255, -1)
        h = int(cv2.mean(hsv[:, :, 0], mask=m)[0])
    except Exception:
        h = d.get("hue")
    if h:
        # H 越偏青（小）越浅：浅蓝 105 / 深蓝 117
        return (BLUE_LIGHT if h <= BLUE_SPLIT_H else BLUE_DARK), int(h)
    m = np.zeros(hsv.shape[:2], np.uint8)
    cv2.drawContours(m, [d["contour"]], -1, 255, -1)
    v = cv2.mean(hsv[:, :, 2], mask=m)[0]
    return (BLUE_LIGHT if v >= BLUE_SPLIT_V else BLUE_DARK), int(v)


def assign_blues(items, palette):
    """浅蓝 / 深蓝 怎么分

    亮度受自动曝光影响很大（同一个深蓝圆台，实测 V 从 90 到 158 都出现过），
    所以有**色板**时优先按色板来：
        本局只有深蓝  -> 所有蓝都算深蓝
        本局只有浅蓝  -> 所有蓝都算浅蓝
        两种都有      -> 按亮度相对高低分（中间值做界）
        没给色板      -> 用固定阈值 BLUE_SPLIT_V
    """
    blues = [it for it in items if it["color"] in ("blue", BLUE_DARK, BLUE_LIGHT)]
    if not blues:
        return items
    has_d = bool(palette) and BLUE_DARK in palette
    has_l = bool(palette) and BLUE_LIGHT in palette

    if has_d and not has_l:
        for it in blues:
            it["color"] = BLUE_DARK
        return items
    if has_l and not has_d:
        for it in blues:
            it["color"] = BLUE_LIGHT
        return items

    if has_d and has_l and len(blues) >= 1:
        # 两个蓝都在场：按 H 分（浅蓝更偏青），**不用相对 V**：
        # 现场实测两者 V 只差 15，还会随曝光一起漂
        for it in blues:
            h = _hue_of(it)
            it["color"] = (BLUE_LIGHT if h and h <= BLUE_SPLIT_H
                           else BLUE_DARK)
        return items

    # 没给色板（或色板里没有蓝）：同样按 H 分，V 只在拿不到 H 时兜底
    for it in blues:
        h = _hue_of(it)
        it["color"] = (BLUE_LIGHT if h and h <= BLUE_SPLIT_H else BLUE_DARK)
    return items


# 颜色的参考色相（色板吸附用）
HUE_REF = {"red": 0, "yellow": 25, "green": 60, "blue": 110,
           "lightblue": 105, "darkblue": 118}


def snap_colors(items, palette):
    """把色板里没有的颜色，就近吸附到有的颜色上

    典型场景：现场光偏暖，黄色圆台的 H 落到 6（红的范围），
    色板里只有黄没有红 -> 判成黄，框就不会标红。
    """
    if not palette:
        return items
    pal = [p for p in palette if p in HUE_REF]
    if not pal:
        return items
    for it in items:
        c = it["color"]
        if c in palette or c not in HUE_REF:
            continue
        h = it.get("hue", 0)
        best, bd = None, 999
        for p in pal:
            ref = HUE_REF[p]
            dist = min(abs(h - ref), 180 - abs(h - ref))
            if dist < bd:
                best, bd = p, dist
        if best and bd <= 28:
            it["snapped_from"] = c
            it["color"] = best
    return items


def _dedupe(items):
    """跨颜色去重：一个目标可能同时进两个掩膜（比如蓝圆台的暗面进了黑掩膜）"""
    items = sorted(items, key=lambda t: -t["area"])
    keep = []
    for d in items:
        dup = False
        for k in keep:
            dist = ((d["cx"] - k["cx"]) ** 2 + (d["cy"] - k["cy"]) ** 2) ** 0.5
            if dist < 0.45 * max(d["w"], d["h"], k["w"], k["h"]):
                dup = True
                break
        if not dup:
            keep.append(d)
    keep.sort(key=lambda t: t["cx"])
    return keep


def detect_frame(img, use_platform=False, want="frustum", ignore_bottom=None,
                 palette=None):
    """一帧 BGR → [dict(color, kind, cx, cy, w, h, area, ...)]

    want = "frustum"（默认，只认圆台）/ "all"（球和圆台都认）
    ignore_bottom：画面底部忽略比例，默认 IGNORE_BOTTOM_FRAC（挡掉机械臂夹爪）
    palette：本局允许的颜色。现场光偏暖时"黄"会落到 H≈5（红的范围），
             给了色板就把红+黄合成一个"暖色"掩膜，盒子才框得全
    """
    if img is None:
        return []
    H, W = img.shape[:2]
    img_area = H * W
    y_lim = H * (IGNORE_BOTTOM_FRAC if ignore_bottom is None else ignore_bottom)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    plat = find_platform(hsv) if use_platform else None
    found = []

    colors = COLORS
    if palette and "yellow" in palette and "red" not in palette:
        colors = dict(COLORS)
        colors["yellow"] = {
            "draw": COLORS["yellow"]["draw"],
            "ranges": COLORS["yellow"]["ranges"] + COLORS["red"]["ranges"],
        }
        colors.pop("red", None)     # 已经并进黄色，别再单独出一份

    for name, cfg in colors.items():
        m = build_mask(hsv, cfg["ranges"])
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            continue
        # 同一颜色可能有多个目标（比如两个蓝色圆台）——不能只取最大的那个
        cands = []
        for c in cnts:
            d = features(m, c)
            if d is None:
                continue
            if d["cy"] >= y_lim:            # 夹爪区域
                continue
            if plat is not None and plat[min(d["cy"], H - 1),
                                        min(d["cx"], W - 1)] == 0:
                continue
            ok, _why = plausible(d, img_area, name)
            if not ok:
                continue
            kind, score = classify(d)
            if want == "frustum" and kind != "frustum":
                continue
            d.update(kind=kind, score=score)
            cands.append(d)

        # 面积大的优先，重叠的只留一个（同一目标被拆成几块时去重）
        cands.sort(key=lambda t: -t["area"])
        keep = []
        for d in cands:
            dup = False
            for k in keep:
                dist = ((d["cx"] - k["cx"]) ** 2 + (d["cy"] - k["cy"]) ** 2) ** 0.5
                if dist < 0.5 * max(d["w"], d["h"], k["w"], k["h"]):
                    dup = True
                    break
            if not dup:
                keep.append(d)

        for d in keep:
            # 记一下区域内的亮度均值：浅蓝/深蓝要靠它分
            blob = np.zeros(m.shape, np.uint8)
            cv2.drawContours(blob, [d["contour"]], -1, 255, -1)
            d["v"] = int(cv2.mean(hsv[:, :, 2], mask=blob)[0])
            d["s"] = int(cv2.mean(hsv[:, :, 1], mask=blob)[0])
            d["hue"] = int(cv2.mean(hsv[:, :, 0], mask=blob)[0])
            d["color"] = name
            found.append(d)

    # 跨颜色去重（蓝圆台的暗面可能也进了黑掩膜）
    found = _dedupe(found)
    # 浅蓝/深蓝按色板（或亮度）定
    found = assign_blues(found, palette)
    # 按色板把"不该出现的颜色"吸附到该出现的上（黄/红撞色）
    found = snap_colors(found, palette)
    # 同一颜色里远小于最大块的当碎片丢掉（线缆/木块）
    by_color = {}
    for d in found:
        by_color.setdefault(d["color"], []).append(d)
    kept = []
    for _name, group in by_color.items():
        big = max(g["area"] for g in group)
        for d in group:
            if len(group) == 1 or d["area"] >= 0.25 * big:
                kept.append(d)
    found = kept
    found.sort(key=lambda t: t["cx"])
    return found


def process(path, outdir, use_platform):
    """文件模式：读一张图 → 识别圆台 → 把标注图写到 outdir。
    
    返回识别到的列表（每项是 detect_frame 的 dict）。"""
    img = cv2.imread(path)
    if img is None:
        return []
    found = detect_frame(img, use_platform, want="frustum")
    vis = img.copy()

    for d in found:
        cfg = COLORS.get(d["color"], {"draw": (0, 255, 0)})
        cv2.rectangle(vis, (d["x"], d["y"]),
                      (d["x"] + d["w"], d["y"] + d["h"]), cfg["draw"], 3)
        cv2.putText(vis, "%s:taper %.2f" % (d["color"], d["taper"]),
                    (d["x"], max(d["y"] - 8, 20)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, cfg["draw"], 2)

    cv2.imwrite(os.path.join(outdir, os.path.basename(path)), vis)
    return found


# ================================================================ 实时
DRAW = {
    "frustum": (255, 255, 0),     # 圆台：青框
}
COLOR_DRAW = {
    "red": (0, 0, 255),
    "yellow": (0, 255, 255),
    "green": (0, 255, 0),
    "lightblue": (255, 200, 0),
    "darkblue": (255, 0, 0),
    "black": (200, 200, 200),
}


def draw_scene(frame, scene):
    """只画圆台：每个圆台画框 + 颜色 + 锥度"""
    vis = frame.copy()
    for it in scene.get("items", []):
        if it.get("kind") != "frustum":
            continue
        col = COLOR_DRAW.get(it["color"], DRAW["frustum"])
        w = it.get("w") or it["r"] * 2
        h = it.get("h") or it["r"] * 2
        x0 = int(it["cx"] - w / 2)
        y0 = int(it["cy"] - h / 2)
        cv2.rectangle(vis, (x0, y0), (x0 + w, y0 + h), col, 2)
        label = "%s" % it["color"]
        if it.get("taper") is not None:
            label += " t%.2f" % it["taper"]
        cv2.putText(vis, label, (max(x0, 2), max(y0 - 6, 16)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, col, 2)
    return vis


def to_items(found, frame=None):
    """把 detect_frame 的结果转成 vision 那套统一格式（带 r/taper/HSV）"""
    hsv_img = None
    if frame is not None:
        hsv_img = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    out = []
    for d in found:
        w, h = int(d["w"]), int(d["h"])
        cx, cy = int(d["cx"]), int(d["cy"])
        hsv_mean = (0, 0, 0)
        if hsv_img is not None:
            x0, y0 = max(cx - w // 2, 0), max(cy - h // 2, 0)
            roi = hsv_img[y0:y0 + h, x0:x0 + w]
            if roi.size:
                m = roi.reshape(-1, 3).mean(axis=0)
                hsv_mean = (int(m[0]), int(m[1]), int(m[2]))
        out.append({"color": d["color"], "kind": d["kind"], "shape": "F",
                    "cx": cx, "cy": cy,
                    "r": int(max(w, h) / 2),
                    "w": w, "h": h, "area": int(d["area"]),
                    "conf": int(d.get("score", 1)),
                    "taper": round(float(d.get("taper", 1.0)), 3),
                    "hsv": hsv_mean})
    return out


def run_live(args):
    """实时识别：摄像头 → 只框圆台"""
    import threading
    import time
    from http.server import ThreadingHTTPServer

    from ball_color import Handler, STATE          # 复用同一个 MJPEG 服务
    import camera_conf as cc
    from camera_conf import PROFILES, apply_profile, flip_frame, warn_if_size
    from vision import detect_scene

    dev = args.src or cc.device_for("color")
    if dev is None:
        print(cc.role_hint("color"))
        return 1

    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("打不开相机:", dev)
        print("先跑 python3 cam_kill.py --role color")
        return 1
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    aw, ah = warn_if_size(cap, args.width, args.height, dev=dev, who="颜色")
    print("相机 %s  %dx%d" % (dev, aw, ah))

    apply_profile(dev, PROFILES["color"], verbose=False)
    for _ in range(40):
        cap.read()

    if args.serve:
        threading.Thread(
            target=lambda: ThreadingHTTPServer(("0.0.0.0", args.port),
                                               Handler).serve_forever(),
            daemon=True).start()
        print("实时画面: http://<树莓派IP>:%d" % args.port)
    print("实时识别中（Ctrl+C 退出）\n")

    from stabilizer import Stabilizer
    stab = Stabilizer(min_hits=2, hold=5, alpha=0.45) if not args.no_smooth else None
    if stab:
        print("已开启稳定器：连续 2 帧才显示、丢 5 帧内保持、位置做平滑")

    palette = None
    if args.colors:
        try:
            from colors import COLOR_WORD
        except Exception:
            COLOR_WORD = {}
        palette = [COLOR_WORD.get(c.strip().upper()[:1], c.strip())
                   for c in args.colors.replace(" ", ",").split(",") if c.strip()]
        print("色板：%s" % palette)
    print()

    t0 = time.time()
    n = 0
    last_report = t0
    last_scene = {"items": [], "bucket": None}
    last_vis = None
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.01)
                continue
            frame = flip_frame(frame, args.flip)
            items = to_items(detect_frame(frame, want="frustum",
                                          palette=palette), frame)
            if palette:
                from vision import _snap_palette
                items = _snap_palette(items, palette)
            if stab is not None:
                items = stab.update(items)
            scene = {"items": items}
            vis = draw_scene(frame, scene)
            last_vis = vis
            n += 1
            last_scene = scene

            if args.serve:
                ok2, buf = cv2.imencode(".jpg", vis,
                                        [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok2:
                    STATE["jpg"] = buf.tobytes()
                    STATE["seq"] += 1

            now = time.time()
            if now - last_report >= 1.0:
                print("%5.1f fps  圆台 %d  %s"
                      % (n / max(now - t0, 1e-6), len(items),
                         "  ".join("%s(%d,%d)" % (it["color"], it["cx"], it["cy"])
                                   for it in items) or "-"), flush=True)
                last_report = now

            if args.duration and now - t0 >= args.duration:
                break
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()

    print("\n=== 最后一帧 ===")
    if not last_scene["items"]:
        print("  没有圆台")
    for it in last_scene["items"]:
        print("  %-9s (%3d,%3d) %dx%d taper=%.2f conf=%d"
              % (it["color"], it["cx"], it["cy"], it.get("w", 0),
                 it.get("h", 0), it.get("taper", 1.0), it["conf"]))
    if args.save and last_vis is not None:
        cv2.imwrite(args.save, last_vis)
        print("标注图:", args.save)
    return 0


def main():
    """命令行入口。
    
        python detect_scene_v3.py 图片目录/            # 文件模式（只认圆台）
        python detect_scene_v3.py --live --serve         # 实时模式
        python detect_scene_v3.py --live --colors D,L,Y  # 实时 + 色板"""
    ap = argparse.ArgumentParser(description="球/圆台识别（文件模式 或 实时模式）")
    ap.add_argument("target", nargs="?", default=None, help="图片目录（文件模式）")
    ap.add_argument("--out", default="out_v3")
    ap.add_argument("--platform", action="store_true")
    ap.add_argument("--truth", default=None)
    # 实时模式
    ap.add_argument("--live", action="store_true", help="实时识别（摄像头）")
    ap.add_argument("--serve", action="store_true", help="实时模式下开网页画面")
    ap.add_argument("--src", default=None, help="相机设备（默认 color 角色）")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--port", type=int, default=8093)
    ap.add_argument("--duration", type=float, default=0, help="实时模式跑多久（0=一直）")
    ap.add_argument("--save", default=None, help="实时模式退出时存一张标注图")
    ap.add_argument("--flip", choices=["none", "h", "v", "hv"], default=None,
                    help="画面翻转（相机倒装用 v；不填按 cameras.json）")
    ap.add_argument("--no-smooth", action="store_true",
                    help="关掉稳定器（默认开会去抖/保持/平滑）")
    ap.add_argument("--colors", default=None,
                    help="本局有哪几种颜色，逗号分隔（如 D,L,Y）；"
                         "用来纠正'黄被认成红'这类撞色")
    args = ap.parse_args()

    if args.live:
        return run_live(args)

    if not args.target:
        ap.error("文件模式需要图片目录；实时模式请加 --live")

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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
