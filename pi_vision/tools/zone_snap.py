#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""现场抓一帧，把"它到底看见了什么"全部打出来，并存图。

用在你觉得判错的时候：车停在某个球前，跑这个脚本，
它会把画面里每个候选（什么颜色、多大、填充率、形状分）列出来，
同时存一张图，方便回看。

用法
----
    python -m pi_vision.tools.zone_snap                    # 用 /dev/video2
    python -m pi_vision.tools.zone_snap --stream http://127.0.0.1:8080/stream
    python -m pi_vision.tools.zone_snap --save /tmp/z1.jpg

看输出怎么判断
--------------
    · 有 black 候选但中心套在 blue 球里 → 那是蓝球外面的黑环
    · black 的 fill（填充率）< 0.55     → 是环，不是球
    · black 的 r 比 blue 还大           → 环比球大，被当成"更近"
"""
import argparse
import sys
from pathlib import Path

import cv2

try:
    from .. import config, zone
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pi_vision import config, zone


def grab(args):
    if args.stream:
        cap = cv2.VideoCapture(args.stream)
    else:
        cap = cv2.VideoCapture(args.device, cv2.CAP_V4L2)
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    if not cap.isOpened():
        raise SystemExit("打不开: %s" % (args.stream or args.device))

    frame = None
    for _ in range(10):          # 丢掉前几帧，等曝光稳定
        ok, f = cap.read()
        if ok:
            frame = f
    cap.release()
    if frame is None:
        raise SystemExit("读不到画面")
    return frame


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stream")
    ap.add_argument("--device", default="/dev/video2")
    ap.add_argument("--save", default="/tmp/zone_snap.jpg")
    ap.add_argument("--target", choices=("red", "blue", "black"))
    ap.add_argument("--carry", choices=("red", "blue", "black", "green",
                                        "yellow", "lightblue", "darkblue"))
    args = ap.parse_args()

    frame = grab(args)
    cfg = config.__dict__

    print("=" * 66)
    print("画面 %dx%d   已存: %s" % (frame.shape[1], frame.shape[0], args.save))

    # 不做任何筛选，把所有候选都列出来
    print()
    print("%-8s %-10s %-6s %-8s %-8s %s" %
          ("颜色", "位置", "半径", "填充率", "形状分", "判定"))
    print("-" * 66)

    rows = []
    for c in ("red", "blue", "black"):
        for area, cx, cy, r, shape in zone._ball_candidates(frame, c, cfg):
            fill = area / (3.1415926 * r * r + 1e-6)
            rows.append((c, cx, cy, r, fill, shape))

    for c, cx, cy, r, fill, shape in rows:
        note = ""
        if c == "black" and fill < 0.55:
            note = "← 填充率低，像环不像球"
        print("%-8s (%4d,%4d) %-6.0f %-8.2f %-8.2f %s"
              % (c, cx, cy, r, fill, shape, note))

    if not rows:
        print("   （一个候选都没有）")

    print()
    print("=== 最终判定（跟车上一致）===")
    for c in ("red", "blue", "black"):
        yes, info = zone.judge_here(frame, cfg, c, carry_color=args.carry)
        print("  目标 %-6s → %-4s %s" % (c, "YES" if yes else "NO ", info["reason"]))

    cv2.imwrite(args.save, frame)
    print()
    print("图片存好了，发这张图 + 上面的输出，就能定位问题。")


if __name__ == "__main__":
    main()
