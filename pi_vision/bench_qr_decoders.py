#!/usr/bin/env python3
"""对比三种二维码解码引擎：微信 / pyzbar / OpenCV。

用法：
    python3 -m pi_vision.tools.bench_qr_decoders 照片目录
    python3 -m pi_vision.tools.bench_qr_decoders shots/*.jpg

输出每张图每个引擎解出什么、各自耗时，最后给成功率。
用来决定现场用哪一档——哪一档在你自己的照片上成功率高就用哪一档。
"""

import argparse
import glob
import os
import time

import cv2

from pi_vision import qr


def run_one(img):
    """三种引擎各跑一次，返回 {引擎名: (结果列表, 毫秒)}。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    out = {}

    wechat = qr._get_wechat()
    if wechat is not None:
        t0 = time.time()
        try:
            texts, _ = wechat.detectAndDecode(gray)
            res = [t.strip() for t in texts if t and t.strip()]
        except Exception:
            res = []
        out["wechat"] = (res, (time.time() - t0) * 1000)

    zbar = qr._get_pyzbar()
    if zbar is not None:
        t0 = time.time()
        try:
            res = []
            for obj in zbar(gray):
                s = obj.data.decode("utf-8", "ignore").strip()
                if s and s not in res:
                    res.append(s)
        except Exception:
            res = []
        out["pyzbar"] = (res, (time.time() - t0) * 1000)

    t0 = time.time()
    out["opencv"] = (qr.decode_ex(img)[0], (time.time() - t0) * 1000)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+", help="图片路径或目录")
    args = ap.parse_args()

    files = []
    for p in args.paths:
        if os.path.isdir(p):
            files += sorted(glob.glob(os.path.join(p, "*.jpg")) +
                            glob.glob(os.path.join(p, "*.png")))
        else:
            files.append(p)

    if not files:
        raise SystemExit("没找到图片")

    print(f"引擎状态：微信={'有' if qr._get_wechat() else '无'}  "
          f"pyzbar={'有' if qr._get_pyzbar() else '无'}  OpenCV=有\n")

    score = {}
    print(f"{'图片':28s} {'微信':14s} {'pyzbar':14s} {'OpenCV':14s}")
    for f in files:
        img = cv2.imread(f)
        if img is None:
            print(f"{os.path.basename(f):28s} 读不到")
            continue
        res = run_one(img)
        cells = []
        for name in ("wechat", "pyzbar", "opencv"):
            if name not in res:
                cells.append("-")
                continue
            got, ms = res[name]
            ok = "+".join(got[:1]) if got else "×"
            score[name] = score.get(name, 0) + (1 if got else 0)
            cells.append(f"{ok} {ms:.0f}ms")
        print(f"{os.path.basename(f)[:28]:28s} {cells[0]:14s} {cells[1]:14s} {cells[2]:14s}")

    n = len(files)
    print(f"\n成功率（共 {n} 张）：")
    for name in ("wechat", "pyzbar", "opencv"):
        if name in score:
            print(f"  {name:8s} {score[name]}/{n}  {100.0*score[name]/n:.0f}%")


if __name__ == "__main__":
    main()

