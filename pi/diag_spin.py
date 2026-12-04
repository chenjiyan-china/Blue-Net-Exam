#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""量转盘"转起来有多快"，用来定 --m4-spin-px-s

做法
----
对着转盘连拍 N 秒，每帧找一个圆台，算它的 cx 漂移**速度**（像素/秒），
打印统计量。然后把 --m4-spin-px-s 设成"转起来时的中位数"的 40%~60%。

用法
----
    python3 diag_spin.py                  # 拍 4 秒，最慢/中位/最快
    python3 diag_spin.py --seconds 6
    python3 diag_spin.py --color darkblue # 只盯某个颜色（默认取任意圆台里最大的）
    python3 diag_spin.py --distances      # 顺便列出两两帧的位移

判断标准
--------
    · 转起来时：速率应该明显 > 100 px/s
    · 停住时  ：速率应该 < 20 px/s（抖动）
    · --m4-spin-px-s 取两者之间，比如 60~80
"""
import argparse
import statistics
import sys
import time

import cv2

import camera_conf as cc
import vision


def pick(frame, color):
    try:
        sc = vision.detect_scene(frame, want="frustum")
    except Exception:
        return None
    items = [it for it in (sc.get("items") or []) if it["kind"] == "frustum"]
    if color:
        items = [it for it in items if it["color"] == color]
    if not items:
        return None
    return max(items, key=lambda t: t["area"])


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seconds", type=float, default=4.0)
    ap.add_argument("--color", default=None,
                    choices=["darkblue", "lightblue", "yellow", "red",
                             "green", "black"])
    ap.add_argument("--dev", default=None)
    ap.add_argument("--gap", type=float, default=0.05,
                    help="采样间隔秒（默认 0.05，和 pi_main 一致）")
    ap.add_argument("--distances", action="store_true", help="打印每次位移")
    args = ap.parse_args()

    dev = args.dev or cc.device_for("color")
    if dev is None:
        print("没有颜色相机：先跑 cam_devices.py --map")
        return 1
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("打不开:", dev)
        return 1
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    try:
        cc.apply_profile(dev, cc.PROFILES["color"], verbose=False)
    except Exception:
        pass
    for _ in range(20):
        cap.read()

    print("采样 %.1f 秒（间隔 %.0f ms）…让转盘转起来" %
          (args.seconds, args.gap * 1000))
    pts = []
    t_end = time.time() + args.seconds
    while time.time() < t_end:
        ok, f = cap.read()
        if ok:
            f = cc.flip_frame(f)
            it = pick(f, args.color)
            if it is not None:
                pts.append((time.time(), it["cx"], it["color"], it["area"]))
        time.sleep(args.gap)
    cap.release()

    if len(pts) < 4:
        print("只看到 %d 次圆台，转盘是不是空的？" % len(pts))
        return 1

    rates, moves = [], []
    for (t0, x0, c0, a0), (t1, x1, c1, a1) in zip(pts, pts[1:]):
        dt = max(t1 - t0, 1e-3)
        d = x1 - x0
        moves.append((dt, d, d / dt, c0, c1))
        # 换了个颜色 = 换成另一个圆台了，这次位移不算
        if c0 == c1 and abs(d) < 400:
            rates.append(abs(d / dt))

    print("\n共 %d 个采样点，%d 段位移" % (len(pts), len(moves)))
    if args.distances:
        for dt, d, r, c0, c1 in moves:
            print("   dt=%.0fms  移动 %+5d px  -> %+7.0f px/s  (%s->%s)"
                  % (dt * 1000, d, r, c0, c1))

    if rates:
        rates.sort()
        p50 = statistics.median(rates)
        print("\n速率（绝对值，像素/秒）：")
        print("   最慢 %5.0f   中位 %5.0f   最快 %5.0f"
              % (rates[0], p50, rates[-1]))
        lo = max(20.0, p50 * 0.4)
        hi = max(30.0, p50 * 0.6)
        print("\n建议 --m4-spin-px-s 取 %.0f ~ %.0f（转起来的中位数的 40%%~60%%）"
              % (lo, hi))
        if p50 < 40:
            print("⚠ 中位数只有 %.0f px/s —— 转盘可能没转，或者这次拍的是停着的" % p50)
    else:
        print("没有有效的同色位移（是不是一直在换圆台？）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
