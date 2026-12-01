#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""球识别诊断：一次看很多帧，判断"为什么这颗球有时候认不到"

用途
----
现场出现"球明明在画面里，但日志一会儿 YES 一会儿 NO"时跑它。
它会把**硬件之外的所有环节**都摊开给你看：

    · detect_scene(want="ball") 到底返回了什么（颜色/位置/面积）
    · 两路检测各自看到了什么：v2（先找球再定色）、v3（逐色掩膜）
    · 画面里"目标颜色"的像素有多少、HSV 中位数是多少
    · 顺手存几张图，方便回看

用法
----
    python3 diag_ball.py                 # 默认 8 帧，找绿色
    python3 diag_ball.py --color red --frames 15
    python3 diag_ball.py --save /tmp/shots     # 存图
    python3 diag_ball.py --dev /dev/video2

看懂输出
--------
    frame 3: [('green', 250, 267, 7853, 0.94)]
             greenish=18885  H_med=42 S_med=70 V_med=139
             v2=1 [('red', 593, 436)]   v3=1 [('green', 'ball', 250, 267)]

    · items      最终结果（括号里：颜色, cx, cy, 面积, taper）
    · greenish   目标颜色的像素数 —— 接近 0 说明画面里真的没有这个颜色
    · v2 / v3    两路检测各自的结果 —— 都空说明被闸门挡了
    · taper      锥度；球会乱抖（0.9~3.5 都见过），球任务已不看它
"""
import argparse
import os
import statistics
import sys
import time

import cv2
import numpy as np

import ball_color as bc
import camera_conf as cc
import vision

# 每个颜色的近似 HSV 范围（只看"像不像这个颜色"，不用于最终判定）
HUE_SPAN = {
    "red": [(0, 35), (160, 180)],
    "green": [(35, 90)],
    "blue": [(90, 135)],
    "yellow": [(20, 35)],
}


def color_pixels(hsv, color):
    spans = HUE_SPAN.get(color)
    if not spans:
        return None, None
    total = 0
    ys_all = []
    xs_all = []
    for lo, hi in spans:
        m = cv2.inRange(hsv, np.array((lo, 40, 30), np.uint8),
                        np.array((hi, 255, 255), np.uint8))
        n = int((m > 0).sum())
        if n:
            ys, xs = np.where(m > 0)
            ys_all.append(ys)
            xs_all.append(xs)
        total += n
    if not total:
        return 0, None
    ys = np.concatenate(ys_all)
    xs = np.concatenate(xs_all)
    px = hsv[ys, xs]
    return total, (int(np.median(px[:, 0])), int(np.median(px[:, 1])),
                   int(np.median(px[:, 2])))


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--color", default="green",
                    choices=["red", "green", "blue", "yellow"],
                    help="要诊断的目标颜色（默认 green）")
    ap.add_argument("--frames", type=int, default=8, help="抓多少帧（默认 8）")
    ap.add_argument("--dev", default=None, help="相机设备（默认 color 角色）")
    ap.add_argument("--save", default=None, help="把抓到的帧存到这个目录")
    ap.add_argument("--profile", default="color", help="相机档位（默认 color）")
    args = ap.parse_args()

    dev = args.dev or cc.device_for("color")
    if dev is None:
        print("没有颜色相机：先跑 cam_devices.py --map")
        return 1
    print("相机 %s，目标颜色 %s，抓 %d 帧" % (dev, args.color, args.frames))

    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("打不开:", dev)
        return 1
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    try:
        cc.apply_profile(dev, cc.PROFILES.get(args.profile, cc.PROFILES["color"]),
                         verbose=False)
    except Exception:
        pass
    for _ in range(20):
        cap.read()

    if args.save:
        os.makedirs(args.save, exist_ok=True)

    hits = 0
    hues = []
    for i in range(args.frames):
        ok, frame = cap.read()
        if not ok:
            print("frame %d: 读帧失败" % i)
            continue
        frame = cc.flip_frame(frame)

        sc = vision.detect_scene(frame, want="ball")
        items = [(it["color"], it["cx"], it["cy"], it["area"],
                  round(it.get("taper") or 0, 2)) for it in sc["items"]]
        hit = any(it[0] == args.color for it in items)
        hits += 1 if hit else 0
        print("frame %d: %s" % (i, items))

        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        n_px, med = color_pixels(hsv, args.color)
        if n_px == 0:
            print("         %sish=0 （整帧几乎没有这个颜色）" % args.color)
        else:
            print("         %sish=%d  H_med=%d S_med=%d V_med=%d"
                  % (args.color, n_px, med[0], med[1], med[2]))
            hues.append(med[0])

        v2 = bc.detect_balls_v2(frame, 300, sat_min=55, val_min=50)
        v3 = vision._from_v3(frame, None)
        print("         v2=%d %s" % (len(v2), [(d[0], d[1], d[2]) for d in v2][:3]))
        print("         v3=%d %s" % (len(v3), [(it["color"], it["kind"],
                                               it["cx"], it["cy"])
                                              for it in v3][:3]))
        if args.save:
            cv2.imwrite(os.path.join(args.save, "f%02d.jpg" % i), frame)

    cap.release()
    print()
    print("命中 %d/%d 帧" % (hits, args.frames))
    if hues:
        print("H 中位数范围：%d ~ %d（HSV 的 H 是 0~180）"
              % (min(hues), max(hues)))
    if hits == 0:
        print("建议：")
        print("  1) 画面里这个颜色的像素数是不是 0？是 -> 光/遮挡/根本没在视野")
        print("  2) v2/v3 都空但像素很多 -> 面积或形状闸门挡了（试 --min-area）")
        print("  3) 只有 v2 空、v3 有 -> 正常（球任务主要靠 v3）")
    return 0 if hits else 2


if __name__ == "__main__":
    sys.exit(main())
