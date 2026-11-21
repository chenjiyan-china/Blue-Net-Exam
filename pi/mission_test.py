#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务流程联调：**先扫码、再认球**（和比赛流程一致）

和 dual_test.py 的区别
----------------------
· `dual_test.py` 是**硬件联调**：两台相机同时开，测带宽/帧率/互不干扰
· 本脚本是**流程联调**：严格按比赛顺序

      ① 扫码相机拍二维码 → 解析 A+B+C → **关掉扫码相机**
      ② 颜色相机找球 → 按 A（排爆物颜色）挑出目标球 → 给坐标

  同一时刻只有一台相机开着 —— 这也正是车上的真实状态。

用法
----
    python3 mission_test.py                 # 完整跑一遍
    python3 mission_test.py --qr-timeout 8  # 扫码最多等 8 秒
    python3 mission_test.py --votes 3
"""
import argparse
import time

import cv2

import camera_conf as cc
from ball_color import detect_any
from qr_auto import decode_frame
from qr_task import COLOR_NAME, COLOR_WORD, describe, parse_qr
from qr_scan import QR_PROFILE
from webcam import PROFILES

QR_SIZE = (1280, 720)
COLOR_SIZE = (640, 480)


def open_cam(role, size, profile):
    dev = cc.device_for(role)
    if dev is None:
        print("  ✗ %-6s %s" % (role, cc.role_hint(role)))
        return None, None
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("  ✗ %-6s %s 打不开" % (role, dev))
        return None, dev
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    cc.apply_profile(dev, profile, verbose=False)
    for _ in range(40):
        cap.read()
    return cap, dev


# ---------------------------------------------------------------- ① 扫码
def phase_qr(timeout_s, max_ms=300, image=None):
    print("\n【阶段 1】扫码（二维码相机）")
    if image:
        img = cv2.imread(image)
        if img is None:
            print("  读不了图片: %s" % image)
            return None
        c, info = decode_frame(img, max_ms=2000)
        if c:
            print("  ✓ 图片解出 %s（%s, %.0fms）" % (c, info["stage"], info["ms"]))
            return c, parse_qr(c)
        print("  ✗ 图片里没有可解的二维码")
        return None, None

    cap, dev = open_cam("qr", QR_SIZE, QR_PROFILE)
    if cap is None:
        return None

    t0 = time.time()
    n = 0
    code = None
    parsed = None
    try:
        while time.time() - t0 < timeout_s:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.01)
                continue
            n += 1
            c, info = decode_frame(frame, max_ms=max_ms)
            if c:
                code = c
                parsed = parse_qr(c)
                print("  ✓ %.1fs 解出 %s（%s, %.0fms，试了 %d 帧）"
                      % (time.time() - t0, c, info["stage"], info["ms"], n))
                print("    %s" % (describe(c) or "格式不是 A+B+C"))
                break
            if n % 5 == 0:
                print("  … %.1fs 已试 %d 帧，%s"
                      % (time.time() - t0, n, info["stage"]))
    finally:
        cap.release()          # 扫完立刻放掉，颜色阶段不占带宽
        print("  扫码相机已释放（%s）" % dev)
    return code, parsed


# ---------------------------------------------------------------- ② 认球
def phase_color(votes, max_s=5.0, image=None):
    print("\n【阶段 2】认球（颜色相机）")
    if image:
        img = cv2.imread(image)
        if img is None:
            print("  读不了图片: %s" % image)
            return []
        dets = detect_any(img, 300, "v2")
        for name, x, y, r, a, h in dets:
            print("  %-9s 中心=(%3d,%3d) r=%d" % (name, x, y, r))
        return [(d[0], d[1], d[2], 1) for d in dets]

    cap, dev = open_cam("color", COLOR_SIZE, PROFILES["color"])
    if cap is None:
        return []

    votes_map = {}
    t0 = time.time()
    stable = []
    try:
        while time.time() - t0 < max_s:
            ok, frame = cap.read()
            if not ok:
                continue
            for d in detect_any(frame, 300, "v2"):
                lst = votes_map.setdefault(d[0], [])
                lst.append(d)
            # 凑满票数的颜色取中位数
            stable = []
            for name, lst in votes_map.items():
                if len(lst) < votes:
                    continue
                xs = sorted(d[1] for d in lst[-votes:])
                ys = sorted(d[2] for d in lst[-votes:])
                if xs[-1] - xs[0] > 40 or ys[-1] - ys[0] > 40:
                    continue
                mid = len(xs) // 2
                stable.append((name, xs[mid], ys[mid], len(lst)))
            if len(stable) >= 1 and time.time() - t0 > 1.0:
                break
    finally:
        cap.release()
        print("  颜色相机已释放（%s）" % dev)

    stable.sort(key=lambda t: t[1])
    for name, x, y, n in stable:
        print("  %-9s 中心=(%3d,%3d)  命中 %d 帧" % (name, x, y, n))
    if not stable:
        print("  没认出球（检查光照 / 球在不在画面里）")
    return stable


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qr-timeout", type=float, default=6.0)
    ap.add_argument("--votes", type=int, default=3)
    ap.add_argument("--qr-only", action="store_true")
    ap.add_argument("--qr-image", help="用图片代替扫码相机（离线验证流程）")
    ap.add_argument("--color-image", help="用图片代替颜色相机")
    args = ap.parse_args()

    print("=" * 56)
    print(" 任务流程联调：先扫码 → 再认球")
    print("=" * 56)

    r = phase_qr(args.qr_timeout, image=args.qr_image)
    if r is None:
        print("\n扫码相机打不开，流程终止")
        return 1
    code, parsed = r
    if code is None:
        print("\n扫码超时：%g 秒内没解出二维码（车上这时应该停车报警）"
              % args.qr_timeout)
        return 1
    if parsed is None:
        print("\n码解出来了但不是 A+B+C 格式：%r" % code)
        return 1

    explosive, rescue, zone = parsed
    print("\n  任务解读：")
    print("    排爆物   = %s" % COLOR_NAME[explosive])
    print("    救援目标 = %s" % COLOR_NAME[rescue])
    print("    安置区   = %s" % COLOR_NAME[zone])

    if args.qr_only:
        return 0

    balls = phase_color(args.votes, image=args.color_image)

    print("\n" + "=" * 56)
    print(" 结果")
    print("=" * 56)
    print("  二维码: %s  →  排爆物=%s" % (code, COLOR_NAME[explosive]))
    if not balls:
        print("  没认出球")
        return 1

    want = COLOR_WORD.get(explosive, explosive)      # 'B' -> 'blue'
    hit = [b for b in balls if b[0] == want]
    if hit:
        name, x, y, n = hit[0]
        print("  ✓ 找到排爆物（%s）: (%d, %d)" % (COLOR_NAME[explosive], x, y))
        print("    下一步：像素 → 机械臂坐标（vision_to_arm），再发 RSP")
    else:
        print("  ✗ 没找到排爆物颜色（%s）" % COLOR_NAME[explosive])
        print("    看到的球: %s" % ", ".join(
            "%s(%d,%d)" % (b[0], b[1], b[2]) for b in balls))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
