#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""造「远处小码」测试图，并跑分。

思路
----
从一张真实照片里把二维码抠出来、摆正，再缩小、加点模糊、转个角度，
贴到米黄底色的大图上 —— 模拟车停在 1~3 米外时码在画面里只有几十像素。

用法
----
    python -m pi_vision.tools.make_hard_qr                # 造图 + 跑分
    python -m pi_vision.tools.make_hard_qr --gen-only     # 只造图
    python -m pi_vision.tools.make_hard_qr --src shots/xxx.jpg --out shots/hard_qr

参数
----
--src      源图（要能解出二维码），默认自动挑第一张能解的
--out      输出目录，默认 shots/hard_qr
--truth    真实码值，默认 1+3+2
--gen-only 只生成，不跑分
"""
import argparse
import os
import sys

import cv2
import numpy as np

BEIGE = (176, 198, 208)          # 米黄桌面
CANVAS = (1280, 720)
SIZES = (60, 80, 100, 130, 170, 220)
BLURS = (0, 1, 2)
ANGLES = (10, 20, 30)


def order_points(q):
    s = q.sum(axis=1)
    d = q[:, 0] - q[:, 1]
    return np.array([q[np.argmin(s)], q[np.argmax(d)],
                     q[np.argmax(s)], q[np.argmin(d)]], "float32")


def base_patch(path):
    """从真实照片里抠出二维码，摆正成 300x300。"""
    img = cv2.imread(path)
    if img is None:
        return None, None
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    data, pts, _ = cv2.QRCodeDetector().detectAndDecode(gray)
    if pts is None:
        return None, None
    q = order_points(pts.reshape(4, 2))
    dst = np.array([[0, 0], [299, 0], [299, 299], [0, 299]], "float32")
    m = cv2.getPerspectiveTransform(q, dst)
    return cv2.warpPerspective(img, m, (300, 300)), data


def make_one(patch, side, blur, angle, out_dir):
    """缩到 side 像素 →（可选）转角度 →（可选）模糊 → 贴到画布中央。"""
    canvas = np.full((CANVAS[1], CANVAS[0], 3), BEIGE, np.uint8)
    tile = cv2.resize(patch, (side, side), interpolation=cv2.INTER_AREA)

    if angle:
        # 旋转要留出四角，否则码被削掉，任何解码器都读不出
        pad = int(side * 0.5)
        tile = cv2.copyMakeBorder(tile, pad, pad, pad, pad,
                                  cv2.BORDER_CONSTANT, value=BEIGE)
        m = cv2.getRotationMatrix2D((tile.shape[1] / 2, tile.shape[0] / 2),
                                    angle, 1.0)
        tile = cv2.warpAffine(tile, m, (tile.shape[1], tile.shape[0]),
                              borderValue=BEIGE)

    if blur:
        tile = cv2.GaussianBlur(tile, (blur * 2 + 1, blur * 2 + 1), 0)

    h, w = tile.shape[:2]
    x, y = CANVAS[0] // 2 - w // 2, CANVAS[1] // 2 - h // 2
    canvas[y:y + h, x:x + w] = tile

    name = "s%03d_b%d_a%02d.jpg" % (side, blur, angle)
    path = os.path.join(out_dir, name)
    cv2.imwrite(path, canvas, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return path


def find_src(folder):
    """在目录里找第一张能解出二维码的照片。"""
    for f in sorted(os.listdir(folder)):
        if not f.lower().endswith(".jpg"):
            continue
        p = os.path.join(folder, f)
        img = cv2.imread(p)
        if img is None:
            continue
        data, pts, _ = cv2.QRCodeDetector().detectAndDecode(
            cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))
        if data and pts is not None:
            return p, data
    return None, None


def main():
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=None)
    ap.add_argument("--out", default=os.path.join(here, "shots", "hard_qr"))
    ap.add_argument("--truth", default=None, help="真实码值，默认从源图读")
    ap.add_argument("--gen-only", action="store_true")
    args = ap.parse_args()

    src = args.src
    truth = args.truth
    if src is None:
        src, truth = find_src(os.path.join(here, "shots"))
        if src is None:
            raise SystemExit("shots/ 里找不到能解出二维码的照片，用 --src 指定")
    if truth is None:
        _, truth = base_patch(src) or (None, None)
        truth = truth or "?"

    patch, got = base_patch(src)
    if patch is None:
        raise SystemExit("这张图检测不到二维码: " + src)

    os.makedirs(args.out, exist_ok=True)
    for f in os.listdir(args.out):
        os.remove(os.path.join(args.out, f))

    paths = []
    for side in SIZES:
        for blur in BLURS:
            paths.append(make_one(patch, side, blur, 0, args.out))
    for angle in ANGLES:
        paths.append(make_one(patch, 110, 1, angle, args.out))

    print("源图: %s（码值 %s）" % (src, truth))
    print("已生成 %d 张到 %s" % (len(paths), args.out))

    if args.gen_only:
        return

    try:
        from .bench_qr_vs import run as bench
    except ImportError:
        from pi_vision.tools.bench_qr_vs import run as bench
    bench(args.out, os.path.expanduser("~/projects/car/pi"), include_all=True)


if __name__ == "__main__":
    if __package__ in (None, ""):
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))))
    main()
