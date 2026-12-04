#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""二维码跑分：我的 qr.py  vs  队友的 qr/auto.py

用法
----
    python -m pi_vision.tools.bench_qr_vs
    python -m pi_vision.tools.bench_qr_vs --dir shots/hard_qr
    python -m pi_vision.tools.bench_qr_vs --opponent /home/pi/projects/car/pi
    python -m pi_vision.tools.bench_qr_vs --all          # 连标注过的图也测

参数
----
--dir       图片目录，默认 shots
--opponent  队友代码的目录（里面要有 qr/auto.py），默认 ~/projects/car/pi
--all       把 _zone / 讲解 这类标注图也算进来（默认跳过）

输出
----
逐图对照 + 最后两行总计：解出张数、平均耗时。
"""
import argparse
import os
import sys
import time

import cv2


def load_opponent(root):
    """把队友的 qr/auto.py 导进来。导不到就返回 None。

    只读导入，不改他们的任何文件。
    """
    if not root or not os.path.isdir(root):
        return None
    sys.path.insert(0, root)
    try:
        from qr.auto import decode_frame
        return decode_frame
    except Exception as e:
        print("队友的 qr/auto.py 用不了：%s" % e)
        return None


def pick_images(folder, include_all=False):
    out = []
    for f in sorted(os.listdir(folder)):
        if not f.lower().endswith((".jpg", ".png")):
            continue
        if not include_all and ("_zone" in f or "讲解" in f):
            continue
        out.append(os.path.join(folder, f))
    return out


def run(folder, opponent_dir, include_all=False):
    try:
        from .. import qr as mine
    except ImportError:
        from pi_vision import qr as mine

    files = pick_images(folder, include_all)
    if not files:
        print("目录里没有图片:", folder)
        return

    theirs = load_opponent(opponent_dir)
    has_op = theirs is not None

    head = "%-34s %-12s %7s" % ("图片", "我的", "ms")
    if has_op:
        head += "   %-12s %7s" % ("队友的", "ms")
    print(head)
    print("-" * (len(head) + 6))

    ok_m = 0
    ms_m = 0.0
    ok_t = 0
    ms_t = 0.0

    for p in files:
        img = cv2.imread(p)
        if img is None:
            continue

        t0 = time.time()
        cands, info = mine.decode_ex(img)
        tm = (time.time() - t0) * 1000.0
        a = cands[0] if cands else "MISS"
        ok_m += bool(cands)
        ms_m += tm

        line = "%-34s %-12s %7.0f" % (os.path.basename(p)[:34], a, tm)

        if has_op:
            t0 = time.time()
            code, _ = theirs(img)
            tt = (time.time() - t0) * 1000.0
            b = code or "MISS"
            ok_t += bool(code)
            ms_t += tt
            line += "   %-12s %7.0f" % (b, tt)

        print(line)

    n = len(files)
    print("-" * (len(head) + 6))
    print("我的:   %d/%d 解出   平均 %.0f ms" % (ok_m, n, ms_m / max(1, n)))
    if has_op:
        print("队友的: %d/%d 解出   平均 %.0f ms" % (ok_t, n, ms_t / max(1, n)))
        diff = ok_m - ok_t
        print("差距:   %+d 张" % diff)


def main():
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.join(here, "shots"))
    ap.add_argument("--opponent", default=os.path.expanduser("~/projects/car/pi"))
    ap.add_argument("--all", action="store_true", help="包含标注过的图")
    args = ap.parse_args()

    run(args.dir, args.opponent, args.all)


if __name__ == "__main__":
    if __package__ in (None, ""):
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))))
    main()
