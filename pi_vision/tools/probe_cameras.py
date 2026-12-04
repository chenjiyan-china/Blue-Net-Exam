#!/usr/bin/env python3
"""检查两个相机：认到没有、能不能同时跑、各自多少帧。

用法：
    python3 -m pi_vision.tools.probe_cameras
    python3 -m pi_vision.tools.probe_cameras --qr 0 --task 2
"""

import argparse
import glob
import subprocess
import sys
import time

import cv2

from pi_vision import config


def list_devices():
    """列出 /dev/video*，顺带把 v4l2-ctl 里的名字打出来。"""
    devs = sorted(glob.glob("/dev/video*"))
    if not devs:
        print("没找到 /dev/video*，相机没插好或者没上电")
        return []

    print("系统里的视频设备：")
    for d in devs:
        name = ""
        try:
            out = subprocess.run(["v4l2-ctl", "-d", d, "--info"],
                                 capture_output=True, text=True, timeout=3).stdout
            for line in out.splitlines():
                if "Card type" in line:
                    name = line.split(":", 1)[1].strip()
        except Exception:
            pass
        print(f"  {d:16s} {name}")
    return devs


def test_one(dev, width, height, seconds=2.0):
    """单独打开一个相机，测帧率和实际分辨率。"""
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        return None
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    for _ in range(5):
        cap.read()

    t0 = time.time()
    n = 0
    shape = None
    while time.time() - t0 < seconds:
        ok, f = cap.read()
        if ok:
            n += 1
            shape = f.shape
    fps = n / max(1e-6, time.time() - t0)
    cap.release()
    return dict(fps=fps, shape=shape)


def test_both(a, b, width, height, seconds=2.0):
    """同时打开两个，看会不会因为带宽不够掉帧。"""
    caps = []
    for dev in (a, b):
        cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        caps.append(cap)

    if not all(c.isOpened() for c in caps):
        for c in caps:
            c.release()
        return None

    for c in caps:
        for _ in range(5):
            c.read()

    counts = [0, 0]
    t0 = time.time()
    while time.time() - t0 < seconds:
        for i, c in enumerate(caps):
            ok, _ = c.read()
            if ok:
                counts[i] += 1
    dt = time.time() - t0
    for c in caps:
        c.release()
    return [n / dt for n in counts]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qr", default=None, help="二维码相机，如 0 或 /dev/video0")
    ap.add_argument("--task", default=None, help="任务相机，如 2 或 /dev/video2")
    ap.add_argument("--width", type=int, default=config.CAM_QR["width"])
    ap.add_argument("--height", type=int, default=config.CAM_QR["height"])
    args = ap.parse_args()

    devs = list_devices()
    if not devs:
        sys.exit(1)

    print("\n逐个单独测：")
    for d in devs:
        r = test_one(d, args.width, args.height)
        if r and r["shape"]:
            h, w = r["shape"][:2]
            print(f"  {d:16s} {w}x{h}  {r['fps']:.1f} fps")
        else:
            print(f"  {d:16s} 打不开（可能被占用，或者是同一个相机的第二个节点）")

    qr = args.qr or config.CAM_QR["device"]
    task = args.task or config.CAM_TASK["device"]
    print(f"\n同时测 {qr} + {task}（检查带宽够不够）：")
    res = test_both(qr, task, args.width, args.height)
    if res is None:
        print("  同时打开失败。常见原因：两个相机抢带宽、或者其中一个打不开")
    else:
        print(f"  二维码相机 {res[0]:.1f} fps    任务相机 {res[1]:.1f} fps")
        if min(res) < 15:
            print("  帧率偏低，可以把分辨率降到 640x480，或者把两个相机插到不同的 USB 控制器上")

    print("\n要固定设备名，可以按 ID 认：")
    print("  ls -l /dev/v4l/by-id")
    print("然后把 config.py 里 CAM_QR / CAM_TASK 的 device 改成 by-id 名字里的关键字")


if __name__ == "__main__":
    main()
