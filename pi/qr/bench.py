#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""二维码解码跑分：旧链路(QRCodeDetector 直接解) vs 新引擎(qr_auto)

用法:
    python bench_qr.py                        # 默认扫 ~/projects/car/qr_samples
    python bench_qr.py 目录名 /*.jpg
"""
import glob
import os
import sys
import time

import cv2

# 允许 `python3 qr/bench.py` 直接跑
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qr.auto import decode_frame    # noqa: E402
from qr.scan import QRReader        # noqa: E402


def main():
    pat = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser(
        "~/projects/car/qr_samples/*.jpg")
    files = sorted(glob.glob(pat))
    if not files:
        print("没有图片:", pat)
        return

    reader = QRReader()
    old_ok = new_ok = 0
    old_ms = new_ms = 0.0

    print("%-12s %-12s %-14s %6s   %-14s %6s" %
          ("文件", "旧链路", "新引擎", "ms", "命中阶段", "ms"))
    print("-" * 78)
    for f in files:
        img = cv2.imread(f)
        if img is None:
            continue
        name = os.path.basename(f)[:10]

        t0 = time.time()
        old, _ = reader.decode(img)
        t_old = (time.time() - t0) * 1000.0

        t0 = time.time()
        new, info = decode_frame(img)
        t_new = (time.time() - t0) * 1000.0

        old_ok += bool(old)
        new_ok += bool(new)
        old_ms += t_old
        new_ms += t_new

        print("%-12s %-12s %-14s %6.0f   %-14s %6.0f" %
              (name, old or "MISS", new or "MISS", t_old,
               info["stage"], t_new))

    n = len(files)
    print("-" * 78)
    print("旧链路: %d/%d 解出  平均 %.0f ms" % (old_ok, n, old_ms / n))
    print("新引擎: %d/%d 解出  平均 %.0f ms" % (new_ok, n, new_ms / n))
    if n:
        print("提升:   %+d 张" % (new_ok - old_ok))


if __name__ == "__main__":
    main()
