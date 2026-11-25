#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安置区识别：找三个圆环，判断每圈里有没有球、是哪个颜色

场地上的样子：一块白板，一排三个黑环，环里各放一个小球。
球是什么颜色，这个环就是第几区（规则：1 红、2 蓝、3 黑）。

用法
----
    python3 zone_detect.py --image ~/projects/qr_zone/shots/zone1.jpg
    python3 zone_detect.py --duration 10            # 接相机跑 10 秒
    python3 zone_detect.py --image a.jpg --save /tmp/zone.jpg

代码里用
--------
    from zone_detect import detect_zones, pick_zone, describe

    zres = detect_zones(frame)          # {"ok":bool, "zones":[...], "reason":str}
    z    = pick_zone(zres, 3)           # 第 3 区，没找到返回 None
    print(describe(z))                  # "3 区(黑) 圈内无球"

    # 给串口用的字段：(颜色代号, x, y, 置信度, 分数)
    fields = to_result_fields(z)

参数
----
--image PATH   分析单张图片
--duration N   接相机跑 N 秒后退出
--save PATH    把标注图存到哪
--width/--height  相机分辨率，默认 1280x720
--device       相机设备，默认 /dev/video2（任务相机）

注意
----
空圈没有球，就没有颜色，这时 id 记 0 —— 不能按位置瞎猜。
移球之后重新识别时，用 pick_by_index() 按位置找回来。
"""
import argparse
import math
import os
import time

import cv2
import numpy as np

# ---------------- 颜色代号（和 qr/task.py 的 COLOR_WORD 对齐）----------------
NAME_TO_ID = {"red": 1, "blue": 2, "black": 3}
ID_TO_WORD = {1: "R", 2: "B", 3: "K"}      # 串口里用的单字母代号
ID_TO_CN = {1: "红", 2: "蓝", 3: "黑", 0: "未知"}

# ---------------- 参数 ----------------
CFG = {
    "min_radius": 12,      # 640 宽下的环半径下限
    "max_radius": 52,      # 上限。车离板远近不同，超出会自动放宽重试
    "min_dist": 60,        # 两个圆心最小间距
    "hough_p1": 90,        # Canny 高阈值
    "hough_p2": 30,        # 投票门槛，越小越敏感
    "row_tol": 20,         # 三个环 y 偏差的下限，实际按半径放大
    "empty_tol": 28,       # 圈内亮度跟圈外板子差多少以内算空圈
    "empty_chroma": 22,    # 圈内彩度低于此值算空圈
    "black_L": 80,         # 亮度低于此值且彩度低 → 黑球
    "black_chroma": 25,
    "red_ab": (201, 180),  # 红球的 a/b 参考点（OpenCV Lab 8bit）
    "blue_ab": (114, 85),  # 蓝球的 a/b 参考点
    "process_width": 640,  # 检测在这个宽度上做
}


# ---------------------------------------------------------------- 圆环定位
def find_rings(frame, cfg=None):
    """用霍夫找圆环

    参数 frame: BGR 图
    返回 [(cx, cy, r), ...]，按 x 从左到右排好

    先按常用半径找；不够三个，再放宽半径、降低灵敏度重试一次
    （车停远了环只有十几像素，停近了上百像素）。
    """
    c = cfg or CFG
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)     # 不模糊会检出一堆假圆

    tries = (
        (c["min_radius"], c["max_radius"], c["hough_p2"]),
        (max(6, c["min_radius"] // 2),
         int(c["max_radius"] * 1.8),
         max(12, c["hough_p2"] - 10)),
    )

    found = []
    for rmin, rmax, p2 in tries:
        circles = cv2.HoughCircles(
            gray, cv2.HOUGH_GRADIENT, dp=1.2,
            minDist=c["min_dist"], param1=c["hough_p1"], param2=p2,
            minRadius=int(rmin), maxRadius=int(rmax))
        if circles is None:
            continue
        found = [(float(x), float(y), float(r))
                 for x, y, r in np.round(circles[0]).astype(float)]
        if len(found) >= 3:
            break

    found.sort(key=lambda p: p[0])
    return found


def pick_row(rings, tol=None, cfg=None):
    """从一堆候选圆里挑出属于同一排的三个

    参数 rings: find_rings 的结果
    返回 最多三个 (cx, cy, r)；凑不齐三个返回 []

    霍夫会把二维码定位角、反光斑都当成圆，所以要按“一样高、差不多大”筛。
    """
    c = cfg or CFG
    if len(rings) < 3:
        return []

    med_r = float(np.median([r[2] for r in rings]))
    tol = max(tol if tol is not None else c["row_tol"], 0.8 * med_r)

    best = []
    for i in range(len(rings)):
        row = [rings[i]]
        for j in range(len(rings)):
            if i == j:
                continue
            if abs(rings[j][1] - rings[i][1]) <= tol and \
                    0.55 < rings[j][2] / max(1e-6, rings[i][2]) < 1.8:
                row.append(rings[j])

        row.sort(key=lambda p: p[0])

        # 一个环有时会被检成两个圆心（内沿、外沿），挨太近的算同一个
        keep = [row[0]]
        for p in row[1:]:
            if p[0] - keep[-1][0] > 0.5 * rings[i][2]:
                keep.append(p)

        if len(keep) > len(best):
            best = keep

    return best[:3] if len(best) >= 3 else []


# ---------------------------------------------------------------- 圈内判读
def interior_lab(frame, cx, cy, r, ratio=0.45):
    """取圆环内部的平均 Lab（不含环本身）

    参数 ratio: 采样半径占环半径的比例
                球半径约是环的 0.58，取 0.45 能保证采样圆落在球里面
    返回 (L, a, b)；区域太小返回 None
    """
    h, w = frame.shape[:2]
    rr = max(3, int(r * ratio))
    x0, x1 = max(0, int(cx) - rr), min(w, int(cx) + rr)
    y0, y1 = max(0, int(cy) - rr), min(h, int(cy) + rr)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None

    roi = frame[y0:y1, x0:x1]
    lab = cv2.cvtColor(roi, cv2.COLOR_BGR2Lab)

    mask = np.zeros(roi.shape[:2], np.uint8)
    cv2.circle(mask, (mask.shape[1] // 2, mask.shape[0] // 2), rr - 1, 255, -1)

    L, a, b = cv2.mean(lab, mask=mask)[:3]
    return float(L), float(a), float(b)


def board_lab(frame, cx, cy, r):
    """取环外一圈的平均 Lab，当作“板子本来是什么颜色”

    判空圈时拿圈内跟它比，比写死一个亮度阈值稳：
    换灯光、换场地，板子自己也会变，但“圈里和圈外一样”这个关系不变。
    """
    h, w = frame.shape[:2]
    R = int(r * 1.45)
    x0, x1 = max(0, int(cx) - R), min(w, int(cx) + R)
    y0, y1 = max(0, int(cy) - R), min(h, int(cy) + R)
    roi = frame[y0:y1, x0:x1]
    if roi.size == 0:
        return None

    lab = cv2.cvtColor(roi, cv2.COLOR_BGR2Lab)
    mask = np.zeros(roi.shape[:2], np.uint8)
    cv2.circle(mask, (int(cx) - x0, int(cy) - y0), R - 1, 255, -1)
    cv2.circle(mask, (int(cx) - x0, int(cy) - y0), int(r * 1.15), 0, -1)

    L, a, b = cv2.mean(lab, mask=mask)[:3]
    return float(L), float(a), float(b)


def ball_in_ring(frame, cx, cy, r, cfg=None):
    """判断圈里有没有球、什么颜色

    返回 (有没有球, 颜色名或 None, 置信度 0-100)

    空圈：圈内颜色跟圈外的板子差不多；
    黑球：很暗且无彩色；
    红蓝：看它离红、蓝两个参考点谁更近（只看 a 的正负不行，
          偏亮的蓝 a 也会大于 128，我们实测踩过这个坑）。
    """
    c = cfg or CFG
    lab = interior_lab(frame, cx, cy, r)
    if lab is None:
        return False, None, 0.0

    L, a, b = lab
    chroma = math.hypot(a - 128, b - 128)

    board = board_lab(frame, cx, cy, r)
    if board is not None:
        bL = board[0]
        if abs(L - bL) < c["empty_tol"] and chroma < c["empty_chroma"]:
            diff = abs(L - bL)
            return False, None, 100.0 * (1.0 - diff / max(1e-6, c["empty_tol"]))

    if L < c["black_L"] and chroma < c["black_chroma"]:
        return True, "black", 100.0 - L

    ra, rb = c["red_ab"]
    ba, bb = c["blue_ab"]
    d_red = math.hypot(a - ra, b - rb)
    d_blue = math.hypot(a - ba, b - bb)
    name = "red" if d_red < d_blue else "blue"
    closer, farther = min(d_red, d_blue), max(d_red, d_blue)
    conf = 100.0 * (1.0 - closer / max(1e-6, farther))
    return True, name, max(0.0, min(100.0, conf))


# ---------------------------------------------------------------- 对外接口
def detect_zones(frame, cfg=None):
    """找整块安置区

    参数 frame: BGR 图（任意分辨率，内部缩到 process_width）
    返回 dict:
        ok     是否凑齐三个环
        zones  [{"id", "name", "cx", "cy", "r", "has_ball", "conf"}, ...]
        reason 说明文字

    id 只由球色决定：1 红 / 2 蓝 / 3 黑，认不出是 0。
    """
    c = cfg or CFG
    small, k = _to_width(frame, c["process_width"])
    rings = find_rings(small, c)
    row = pick_row(rings, None, c)

    if len(row) < 3:
        return {"ok": False, "zones": [], "reason": "只找到 %d 个圆环" % len(row)}

    zones = []
    for cx, cy, r in row:
        has_ball, color, conf = ball_in_ring(small, cx, cy, r, c)
        zones.append({
            "id": NAME_TO_ID.get(color, 0) if has_ball else 0,
            "name": color if has_ball else None,
            "cx": cx / k, "cy": cy / k, "r": r / k,      # 换回原图坐标
            "has_ball": has_ball,
            "conf": conf,
        })

    unknown = sum(1 for z in zones if z["id"] == 0)
    return {"ok": True, "zones": zones,
            "reason": "%d 个区没认出颜色" % unknown if unknown else "ok"}


def pick_zone(zres, zone_id):
    """按区号取一个区，没找到返回 None"""
    for z in zres.get("zones", []):
        if z["id"] == int(zone_id):
            return z
    return None


def pick_by_index(zres, index):
    """按从左到右的位置取区（0/1/2）

    球被移走之后那个圈就没有颜色了，重识别时只能按位置找回来。
    """
    zones = zres.get("zones", [])
    return zones[index] if 0 <= index < len(zones) else None


def describe(z):
    """一句话描述一个区，给日志用"""
    if not z:
        return "没找到"
    return "%d 区(%s) 圈内%s" % (z["id"], ID_TO_CN.get(z["id"], "未知"),
                                "有球" if z["has_ball"] else "无球")


def to_result_fields(z, color_override=None):
    """转成串口 RSP 用的五元组：(颜色代号, x_px, y_px, 置信度, 分数)

    颜色代号 1 红 / 2 蓝 / 3 黑，和 qr/task.py 的 ZONE 对齐。
    """
    if not z:
        return None
    color = color_override if color_override is not None else ID_TO_WORD.get(z["id"], "?")
    score = 100 if z["has_ball"] else 0
    return (color, z["cx"], z["cy"], z["conf"], score)


def annotate(frame, zres, target=None):
    """把结果画到图上，返回新图"""
    vis = frame.copy()
    for z in zres.get("zones", []):
        hit = target is not None and z["id"] == target["id"]
        color = (0, 220, 0) if hit else (150, 150, 150)
        cv2.circle(vis, (int(z["cx"]), int(z["cy"])), int(z["r"]), color, 2)
        cv2.putText(vis, "%s:%s" % (z["id"] if z["id"] else "-",
                                    z["name"] or "?"),
                    (int(z["cx"]) - 30, int(z["cy"] - z["r"] - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
    return vis


def _to_width(img, width):
    """缩到指定宽度，返回 (图, 缩放系数)"""
    h, w = img.shape[:2]
    if w == width:
        return img, 1.0
    k = width / float(w)
    return cv2.resize(img, (width, int(h * k)), interpolation=cv2.INTER_AREA), k


# ---------------------------------------------------------------- 命令行
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", help="分析单张图片")
    ap.add_argument("--duration", type=float, default=0, help="接相机跑 N 秒")
    ap.add_argument("--save", help="标注图存到哪")
    ap.add_argument("--device", default="/dev/video2")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    args = ap.parse_args()

    if args.image:
        img = cv2.imread(args.image)
        if img is None:
            print("读不到", args.image)
            return
        zres = detect_zones(img)
        print(_format(zres))
        if args.save:
            cv2.imwrite(args.save, annotate(img, zres))
            print("标注图:", args.save)
        return

    cap = cv2.VideoCapture(args.device, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    if not cap.isOpened():
        print("打不开相机", args.device)
        return

    t0 = time.time()
    last = 0.0
    while True:
        ok, frame = cap.read()
        if not ok:
            continue
        now = time.time()
        if now - last > 1.0:
            last = now
            zres = detect_zones(frame)
            print("[%s] %s" % (time.strftime("%H:%M:%S"), _format(zres)))
            if args.save:
                cv2.imwrite(args.save, annotate(frame, zres))
        if args.duration and now - t0 > args.duration:
            break
    cap.release()


def _format(zres):
    if not zres["zones"]:
        return "安置区：未找到 — %s" % zres["reason"]
    lines = ["安置区：%s — %s" % ("正常" if zres["ok"] else "异常", zres["reason"])]
    for z in zres["zones"]:
        lines.append("  %d %-5s (%5.0f,%5.0f) r=%2.0f 球=%s conf=%.0f" % (
            z["id"] or 0, z["name"] or "?", z["cx"], z["cy"], z["r"],
            "有" if z["has_ball"] else "无", z["conf"]))
    return "\n".join(lines)


if __name__ == "__main__":
    main()
