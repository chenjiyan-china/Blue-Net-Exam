#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""标定 --aim-offset-px：相机画面中心 vs 夹爪竖直线差多少像素

为什么需要
----------
相机和夹爪不在同一根竖直线上。对中时如果死磕"画面正中"，
夹爪下去就会偏 —— 现场实测偏 4px 就把球顶飞了。

标定思路
--------
把球放在**夹爪正下方**（手动摆一次，肉眼看着夹爪正对球心），
然后跑这个脚本，它会打印"球的 cx 与画面中心差多少"，
那个差值就是 --aim-offset-px。

用法
----
    # ① 只打印：把球放在夹爪正下方，跑它，读数
    python3 calib_gripper.py

    # ② 网页预览：画面上画三条线（画面中心 / 当前偏移目标 / 检测到的球）
    python3 calib_gripper.py --live --offset 40

    # ③ 连续测几秒，取中位数
    python3 calib_gripper.py --seconds 5
"""
import argparse
import statistics
import sys
import time

import cv2

from camera_conf import PROFILES, apply_profile, device_for, flip_frame


def find_ball(frame):
    """返回画面里最大彩色目标的 (cx, cy, color)"""
    from vision import detect_scene
    try:
        sc = detect_scene(frame, want="ball")
    except Exception:
        return None
    items = sc.get("items") or []
    if not items:
        return None
    it = max(items, key=lambda t: t["area"])
    return it["cx"], it["cy"], it["color"], it["area"]


class Overlay:
    """在画面上画：画面中心(蓝) / 目标线(绿) / 球(红点+读数)"""

    def __init__(self, offset):
        self.offset = offset
        self.text = "waiting..."

    def update(self, frame):
        pass

    def draw(self, vis):
        h, w = vis.shape[:2]
        mid = w // 2
        tx = mid + self.offset
        cv2.line(vis, (mid, 0), (mid, h), (255, 120, 0), 1)      # 画面中心
        cv2.line(vis, (tx, 0), (tx, h), (0, 220, 0), 2)          # 夹爪竖直线
        res = find_ball(vis)
        if res:
            cx, cy, color, area = res
            cv2.circle(vis, (int(cx), int(cy)), 6, (0, 0, 255), -1)
            self.text = "%s cx=%d  中心=%d  dx=%+d  建议offset=%+d" % (
                color, cx, mid, cx - mid, cx - mid)
        else:
            self.text = "没看到球（把球放到夹爪正下方）"
        cv2.putText(vis, self.text, (10, 28), cv2.FONT_HERSHEY_SIMPLEX,
                    0.62, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(vis, self.text, (10, 28), cv2.FONT_HERSHEY_SIMPLEX,
                    0.62, (255, 255, 255), 1, cv2.LINE_AA)
        return vis


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dev", default=None, help="相机设备（默认 color 角色）")
    ap.add_argument("--offset", type=int, default=0,
                    help="当前使用的偏移，画绿线用（默认 0）")
    ap.add_argument("--seconds", type=float, default=0,
                    help="持续测多少秒（0=只测一帧）")
    ap.add_argument("--live", action="store_true", help="网页预览 :8095")
    ap.add_argument("--port", type=int, default=8095)
    args = ap.parse_args()

    dev = args.dev or device_for("color")
    if dev is None:
        print("没有颜色相机，先跑 cam_devices.py --map")
        return 1

    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("相机打不开:", dev)
        return 1
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    try:
        apply_profile(dev, PROFILES["color"], verbose=False)
    except Exception:
        pass
    for _ in range(20):
        cap.read()

    if args.live:
        from webcam import serve_capture
        ov = Overlay(args.offset)
        print("预览：http://<树莓派IP>:%d" % args.port)
        print("把球放到夹爪正下方，看画面里绿线和红点是否重合；")
        print("不重合时读 dx，那个值就是 --aim-offset-px")
        serve_capture(cap, args.port, 15, None, 75,
                      title="夹爪对中偏移", hook=ov)
        return 0

    samples = []
    t_end = time.time() + (args.seconds if args.seconds > 0 else 1)
    width = 640
    while time.time() < t_end:
        ok, frame = cap.read()
        if not ok:
            continue
        frame = flip_frame(frame)
        width = frame.shape[1]
        res = find_ball(frame)
        if res:
            samples.append(res[0] - width / 2.0)
        time.sleep(0.05)
    cap.release()

    mid = width // 2
    if not samples:
        print("画面里没看到球 —— 把球放到夹爪正下方再跑")
        return 1
    med = statistics.median(samples)
    print("采样 %d 次，画面中心 x=%d" % (len(samples), mid))
    print("球的 cx 相对中心：中位数 %+.0f px（范围 %+.0f ~ %+.0f）"
          % (med, min(samples), max(samples)))
    print()
    print("=" * 56)
    print(" 建议参数： --aim-offset-px %+d" % int(round(med)))
    print("=" * 56)
    print("（含义：对中时把球停到 中心%+d；代替原来的「正中」）"
          % int(round(med)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
