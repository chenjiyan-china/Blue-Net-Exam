#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""二维码相机预览（网页实时画面）

和 webcam.py 的区别
--------------------
· 固定用 **qr 角色** 的相机（/dev/cam_qr，或 cameras.json 里绑的那个 USB 口）
· 固定套 **QR_PROFILE**（对比度优先、降饱和，专门给扫码调的画面）
· 默认端口 **8091** —— 可以和颜色相机的 8080 同时开
· 加 `--decode` 会在画面上实时显示解码结果（调"扫不到码"时最有用）

用法
----
    python3 webcam_qr.py                    # 默认 8091
    python3 webcam_qr.py --decode           # 顺便实时解码，画面上显示结果
    python3 webcam_qr.py --dev /dev/video2  # 临时指定设备
    python3 webcam_qr.py --no-preset        # 不改相机参数

浏览器打开: http://<树莓派IP>:8091
"""
import argparse
import os
import sys
import time

import cv2

try:
    from camera_conf import QR_PROFILE, device_for, role_hint
    from webcam import SETTLE_FRAMES, apply_camera_preset, serve_capture
except ImportError as e:
    print("导入失败：%s" % e)
    print()
    print("常见原因：")
    print("  1) 不在 car/pi 目录下运行 —— 先 cd ~/projects/car/pi")
    print("  2) 代码不全 —— 跑 python3 selfcheck.py 看看")
    raise SystemExit(1)


def find_qr_module():
    """找队友的 pi_vision.qr（和 pi_main 同一套搜索顺序）"""
    import importlib

    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.expanduser("~/projects/qr_zone"),
              os.path.dirname(here), here):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
        try:
            return importlib.import_module("pi_vision.qr")
        except Exception:
            continue
    return None


class DecodeOverlay:
    """每隔一会儿解一帧，把结果画在画面上（不阻塞视频流）"""

    def __init__(self, mod, interval=1.5, budget_ms=300):
        self.mod = mod
        self.interval = interval
        self.budget = budget_ms
        self.last = 0.0
        self.text = "等待解码…"
        self.ok = False

    def update(self, frame):
        now = time.time()
        if self.mod is None or now - self.last < self.interval:
            return
        self.last = now
        try:
            code = self.mod.decode(frame, self.budget)
        except Exception as e:
            self.text = "解码异常: %s" % e
            self.ok = False
            return
        if code:
            self.text = "QR: %r" % code
            self.ok = True
        else:
            self.text = "QR: 没解到"
            self.ok = False

    def draw(self, vis):
        color = (0, 220, 0) if self.ok else (0, 165, 255)
        cv2.putText(vis, self.text, (12, 34), cv2.FONT_HERSHEY_SIMPLEX,
                    0.8, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(vis, self.text, (12, 34), cv2.FONT_HERSHEY_SIMPLEX,
                    0.8, color, 2, cv2.LINE_AA)
        return vis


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
    ap.add_argument("--decode", action="store_true",
                    help="实时解码，把结果画在画面上（要队友的 pi_vision.qr）")
    args = ap.parse_args()

    dev = args.dev or device_for("qr")
    if dev is None:
        print("没有可用的扫码相机。")
        print(role_hint("qr"))
        print("插好相机后跑一次: python3 cam_devices.py --map")
        return

    print("扫码相机: %s" % dev)
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("二维码相机打不开: %s" % dev)
        print(role_hint("qr"))
        print("可能原因：① 被别的程序占着（pi_main / 服务）② USB 口松了 ③ 不是这台")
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

    overlay = None
    if args.decode:
        mod = find_qr_module()
        if mod is None:
            print("⚠ 找不到队友的 pi_vision.qr，--decode 用不了")
            print("  把 pi_vision 放到 ~/projects/car/ 或 ~/projects/qr_zone 下")
        else:
            print("解码引擎: %s" % getattr(mod, "__file__", "?"))
            overlay = DecodeOverlay(mod)

    if overlay is not None:
        serve_capture(cap, args.port, args.fps, args.flip, args.quality,
                      title="二维码", hook=overlay)
    else:
        serve_capture(cap, args.port, args.fps, args.flip, args.quality,
                      title="二维码")


if __name__ == "__main__":
    main()
