#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""标定 --ms-per-px：机械臂转多少毫秒，画面里目标挪 1 像素

为什么要标
----------
视觉对中是"看一眼 → 转一点 → 再看一眼"。转多少，取决于
**1 像素对应多少毫秒** 这个比例。设备/舵机/相机装法一变，这个值就变。

不标也能跑（代码会在线自己估），但标一次能少转两步、对得更快。

怎么用
------
    # 板子和颜色相机都接好，镜头里放一个球
    python3 calib_arm.py /dev/ttyUSB0

它会：拍一张 → 记下球的位置 → 让云台转 300 ms → 再拍一张 →
算出 1px 等于多少毫秒，重复几次取中位数，最后打印要加的参数。

    python3 calib_arm.py /dev/ttyUSB0 --ms 400 --speed 30 --rounds 5
"""
import argparse
import statistics
import sys
import time

import cv2

from camera_conf import PROFILES, apply_profile, device_for, flip_frame
from serial_link import SerialLink, SerialTransport


def find_target(frame, want=None):
    """返回画面里最大目标的 (cx, cy, color)，没有返回 None"""
    from vision import detect_scene
    try:
        sc = detect_scene(frame, want=want)
    except Exception:
        return None
    items = sc.get("items") or []
    if not items:
        return None
    it = max(items, key=lambda t: t["area"])
    return it["cx"], it["cy"], it["color"]


def grab(cap, settle=3):
    frame = None
    for _ in range(settle):
        ok, frame = cap.read()
        if not ok:
            return None
    if frame is None:
        return None
    return flip_frame(frame)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", nargs="?", default="/dev/ttyUSB0")
    ap.add_argument("--ms", type=int, default=300, help="每次转多少毫秒（默认 300）")
    ap.add_argument("--speed", type=int, default=30, help="云台速度（默认 30）")
    ap.add_argument("--rounds", type=int, default=3, help="来回测几次（默认 3）")
    ap.add_argument("--dev", default=None, help="相机设备（默认按 color 角色取）")
    ap.add_argument("--want", choices=["ball", "frustum"], default="ball")
    args = ap.parse_args()

    dev = args.dev or device_for("color")
    if dev is None:
        print("没有颜色相机，先跑 cam_devices.py --map")
        return 1

    print("相机 %s，串口 %s" % (dev, args.port))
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

    f = grab(cap)
    if f is None:
        print("取不到画面")
        return 1
    t = find_target(f, args.want)
    if t is None:
        print("画面里没找到目标 —— 把球放到镜头前面再试")
        return 1
    print("看到目标 %s 在 (%d, %d)" % (t[2], t[0], t[1]))

    link = SerialLink(SerialTransport(args.port, 115200))
    print("提示：按一下板子复位，让它空闲（不要跑到任务里）")
    time.sleep(0.5)

    results = []
    for i in range(args.rounds):
        direction = 1 if i % 2 == 0 else -1       # 来回转，避免一直往一边顶
        seq = link.send("ARM", "Y", direction * args.speed, args.ms)
        print("第 %d 次：转 %+d ms …" % (i + 1, direction * args.ms), end="", flush=True)
        t0 = time.time()
        link.wait_done(args.ms / 1000.0 + 1.5)
        time.sleep(0.15)

        f = grab(cap, settle=2)
        t2 = find_target(f, args.want) if f is not None else None
        if t2 is None:
            print(" 目标丢了，跳过这次")
            continue
        dx = t2[0] - t[0]
        moved = abs(dx)
        if moved < 5:
            print(" 只挪了 %d px，太小了（拧一下 --ms 或 --speed）" % moved)
            continue
        ms_per_px = args.ms / moved
        results.append(ms_per_px)
        print(" 挪了 %+d px -> 1px ≈ %.2f ms" % (dx, ms_per_px))
        t = t2

    cap.release()
    link.close() if hasattr(link, "close") else None

    if not results:
        print("\n一次有效数据都没有，换个 --ms / --speed 再试")
        return 1

    med = statistics.median(results)
    print("\n" + "=" * 50)
    print(" 建议参数： --ms-per-px %.2f" % med)
    print(" （%d 次有效，范围 %.2f ~ %.2f）"
          % (len(results), min(results), max(results)))
    print("=" * 50)
    print("\n用法： python3 pi_main.py /dev/ttyUSB0 --ms-per-px %.2f" % med)
    return 0


if __name__ == "__main__":
    sys.exit(main())
