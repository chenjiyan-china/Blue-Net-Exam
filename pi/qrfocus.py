#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扫码相机对焦辅助：一边拧镜头，一边看清晰度分数

为什么需要它
------------
这颗 USB 相机**没有对焦寄存器**（v4l2 里没有 focus_absolute），
只能在镜头上**用手拧**。拧的时候要有反馈，否则只能凭感觉。

用法
----
    cd ~/projects/car/pi
    python3 qrfocus.py

    # 想同时看画面：另开一个终端
    python3 webcam_qr.py          # http://<IP>:8091

看什么
------
    清晰度 = 中央区域的拉普拉斯方差（越大越锐）
    把二维码放在画面正中，慢慢拧镜头，让这个数**越大越好**
    数字变大 → 方向对了；变小 → 反方向拧

参考值（1280x720，二维码占画面 1/4）：
    < 60    太糊，基本解不出
    60~120  勉强
    > 150   清晰，扫码稳定
"""
import argparse
import time

import cv2

import camera_conf as cc
from qr.scan import QR_PROFILE

ROI = (0.30, 0.70, 0.30, 0.70)     # y0,y1,x0,x1（相对值）


def score(gray):
    h, w = gray.shape
    y0, y1 = int(h * ROI[0]), int(h * ROI[1])
    x0, x1 = int(w * ROI[2]), int(w * ROI[3])
    return float(cv2.Laplacian(gray[y0:y1, x0:x1], cv2.CV_64F).var())


def bar(v, vmax=250.0, width=24):
    n = int(max(0.0, min(v, vmax)) / vmax * width)
    return "#" * n + "." * (width - n)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dev", default=None, help="覆盖设备（默认按 qr 角色）")
    args = ap.parse_args()

    dev = args.dev or cc.device_for("qr")
    if dev is None:
        print(cc.role_hint("qr"))
        return 1

    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("打不开:", dev)
        print("先跑 python3 cam_kill.py --role qr 把占用的进程杀掉")
        return 1
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    cc.apply_profile(dev, QR_PROFILE, verbose=False)
    for _ in range(40):
        cap.read()

    det = cv2.QRCodeDetectorAruco()
    best = 0.0
    print("对着二维码，慢慢拧镜头；清晰度越大越好（Ctrl+C 退出）")
    print("想同时看画面：另开终端跑 python3 webcam_qr.py\n")
    try:
        while True:
            ok, f = cap.read()
            if not ok:
                continue
            g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY)
            s = score(g)
            best = max(best, s)

            qr_px = 0
            try:
                okd, pts = det.detect(g)
                if okd and pts is not None:
                    import numpy as np
                    a = np.array(pts).reshape(-1, 2)
                    qr_px = int(a[:, 0].max() - a[:, 0].min())
            except Exception:
                pass

            tag = "太糊" if s < 60 else ("勉强" if s < 120 else
                                        ("清晰" if s < 200 else "很锐"))
            print("清晰度 %6.1f [%s] %-4s  码宽 %4dpx  最好 %6.1f"
                  % (s, bar(s), tag, qr_px, best), flush=True)
            time.sleep(0.4)
    except KeyboardInterrupt:
        pass
    finally:
        print("\n\n最高清晰度: %.1f（记住这个镜头的角度）" % best)
        cap.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
