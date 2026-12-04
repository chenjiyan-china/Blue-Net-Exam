#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""整条流程演示：一张二维码照片 + 一张安置区照片，走完整条链路。

用来跟电控对接口：跑出来这两行就是「视觉要给主控的东西」，
具体用什么协议发、字段怎么排，等商量好再填。

用法
----
    python -m pi_vision.tools.demo_flow
    python -m pi_vision.tools.demo_flow --qr shots/xxx.jpg --zone shots/yyy.jpg
"""
import argparse
import glob
import os
import sys

import cv2

from .. import config, qr, zone

COLOR_OF = {"1": "red", "2": "blue", "3": "black"}
COLOR_CN = {"red": "红", "blue": "蓝", "black": "黑"}


def pick_by_content(paths, need_qr):
    """从一堆图里挑一张有二维码 / 有球的。"""
    for p in paths:
        img = cv2.imread(p)
        if img is None:
            continue
        if need_qr:
            cands, _ = qr.read(img)
            if cands:
                return p, img, cands[0]
        else:
            z = zone.detect(img, config.__dict__)
            if z["zones"]:
                return p, img, z
    return None, None, None


def main():
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap = argparse.ArgumentParser()
    ap.add_argument("--qr", help="二维码照片")
    ap.add_argument("--zone", help="安置区照片")
    args = ap.parse_args()

    shots = os.path.join(here, "shots")
    paths = sorted(glob.glob(os.path.join(shots, "*.jpg")))
    # 注意：只看文件名，别拿整个路径判断 —— 目录名就叫 qr_zone，带 "_zone"
    paths = [p for p in paths
             if "_zone" not in os.path.basename(p) and "讲解" not in os.path.basename(p)]

    # ---- 第一步：读二维码 ----
    print("=" * 56)
    print("【第一步】读二维码")
    if args.qr:
        qpath, qimg, code = args.qr, cv2.imread(args.qr), None
        cands, _ = qr.read(qimg) if qimg is not None else ([], None)
        code = cands[0] if cands else None
    else:
        qpath, qimg, code = pick_by_content(paths, need_qr=True)

    if not code:
        print("  没找到能解的二维码照片")
        return

    detail = qr.Voter.parse(code)
    print("  照片: %s" % os.path.basename(qpath))
    print("  码值: %s" % code)
    print("  含义: 排爆物=%s  救援目标=%s  安置区=%s" % (
        qr.EOD[detail[0]], qr.PRI[detail[1]], qr.ZONE[detail[2]]))

    # 这一行是给电控看的第一个输出
    print("\n  >>> 发给主控： TASK_QR  a=%s b=%s c=%s" % detail)

    # ---- 第二步：按第三位找安置区的球 ----
    print("=" * 56)
    print("【第二步】找安置区的目标球")
    color = COLOR_OF[detail[2]]
    print("  二维码说安置区是 %s（%s）" % (detail[2], COLOR_CN[color]))

    if args.zone:
        zpath = args.zone
        zimg = cv2.imread(zpath)
    else:
        others = [p for p in paths if p != qpath]
        zpath, zimg = None, None
        for p in others:
            img = cv2.imread(p)
            if img is not None and zone.detect(img, config.__dict__)["zones"]:
                zpath, zimg = p, img
                break

    if zimg is None:
        print("  没找到安置区照片")
        return

    print("  照片: %s" % os.path.basename(zpath))
    hit = zone.find_target(zimg, config.__dict__, color)
    if hit is None:
        print("  目标 %s 不在视野里 —— 主控应该挪车再拍" % color)
        print("\n  >>> 发给主控： ZONE  color=%s found=0" % color)
    else:
        print("  找到: (%0.f, %.0f) r=%.0f 通过 %s" % (
            hit["cx"], hit["cy"], hit["r"], hit["src"]))
        print("\n  >>> 发给主控： ZONE  color=%s found=1 x=%.0f y=%.0f" % (
            color, hit["cx"], hit["cy"]))
    print("=" * 56)


if __name__ == "__main__":
    if __package__ in (None, ""):
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))))
    main()
