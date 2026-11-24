#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""二维码相机预览（独立于颜色相机）

和 webcam.py 的区别
--------------------
· 固定用 **qr 角色** 的相机（/dev/cam_qr，或 cameras.json 里绑的那个 USB 口）
· 固定套 **QR_PROFILE**（对比度优先、降饱和，专门给扫码调的画面）
· 默认端口 **8091** —— 可以和颜色相机的 8080 同时开（8081 被别的项目占着）

用法
----
    python3 webcam_qr.py                  # 默认 8091
    python3 webcam_qr.py --port 8082
    python3 webcam_qr.py --dev /dev/video2    # 临时指定设备
    python3 webcam_qr.py --no-preset          # 不改相机参数

浏览器打开: http://<树莓派IP>:8091
"""
import argparse

import cv2

try:
    from camera_conf import device_for, role_hint
    from qr.scan import QR_PROFILE
    from webcam import apply_camera_preset, serve_capture, SETTLE_FRAMES
except ImportError as e:
    print("导入失败：%s" % e)
    print()
    print("常见原因：")
    print("  1) 不在 pi/ 目录下运行 —— 应该先 cd ~/projects/car/pi")
    print("  2) 缺少 qr/ 目录 —— 运行 ls qr/ 看看")
    print("  3) webcam.py 是旧版（没有 serve_capture）—— 用最新代码覆盖")
    print()
    print("跑一下自检看看：python3 selfcheck.py")
    raise SystemExit(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", default=None, help="覆盖设备（默认按 qr 角色取）")
    ap.add_argument("--port", type=int, default=8091)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--quality", type=int, default=75)
    ap.add_argument("--flip", choices=["h", "v", "hv"], default=None)
    ap.add_argument("--settle", type=int, default=SETTLE_FRAMES,
                    help="开相机后丢弃多少帧等自动曝光/白平衡收敛")
    ap.add_argument("--no-preset", action="store_true", help="不改相机参数")
    args = ap.parse_args()

    dev = args.dev or device_for("qr")
    if dev is None:
        print(role_hint("qr"))
        print("插好扫码相机后先跑一次: python3 cam_devices.py --map")
        return

    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("二维码相机打不开: %s" % dev)
        print(role_hint("qr"))
        return

    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_FPS, args.fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    if not args.no_preset:
        apply_camera_preset(dev, QR_PROFILE, verbose=True)
        if args.settle > 0:
            for _ in range(args.settle):
                cap.read()
            print("已丢弃 %d 帧等待收敛" % args.settle)

    serve_capture(cap, args.port, args.fps, args.flip, args.quality,
                  title="二维码")


if __name__ == "__main__":
    main()
