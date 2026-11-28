#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清理调试用的文件，把 pi/ 收成"上车跑的干净目录"

默认**只看不删**，确认后加 --yes。

用法
----
    python3 cleanup_dev.py              # 列出会删什么（不动）
    python3 cleanup_dev.py --yes        # 删掉调试/预览 + 缓存产物
    python3 cleanup_dev.py --yes --tools  # 连一次性工具一起删

详见 docs/file_triage.md
"""
import argparse
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# 🔵 调试/预览：上车可以删
#  （扫码/安置区模块归队友，在 ~/projects/qr_zone，不在这个目录里）
DEV_ONLY = [
    "webcam.py",          # 颜色相机网页预览
    "cam_kill.py",        # 杀占用相机的进程（现场排障也可以留）
]

# ❌ 产物
ARTIFACTS = [
    "__pycache__",
    "qr_annotated.jpg",
    "out_*",
]

# 🟡 一次性工具（--tools 才删）
TOOLS = [
    "cam_devices.py",     # 相机绑定完就不需要
    "calibrate.py",       # 坐标法标定（v1.6 之后不用）
    "vision_to_arm.py",   # 只有坐标法才用
    "place_point.py",     # 同上（放桶坐标常量）
]

# 🟢 运行必需 —— 删完检查它们还在
REQUIRED = [
    "pi_main.py",
    "serial_link.py",
    "colors.py",
    "camera_conf.py",
    "camera_lease.py",
    "vision.py",
    "ball_color.py",
    "detect_scene_v3.py",
    "bucket.py",
    "stabilizer.py",
]

# 配置（不在 git，但运行时必须有）
#  camras.json 必需；calib/place 只有坐标法才用
CONFIGS = ["cameras.json"]


def size_of(path):
    p = os.path.join(HERE, path)
    if not os.path.exists(p):
        return None
    if os.path.isdir(p):
        total = 0
        for root, _, files in os.walk(p):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
        return total
    return os.path.getsize(p)


def show(title, items):
    print("\n%s" % title)
    if not items:
        print("  （无）")
        return
    for it in items:
        s = size_of(it)
        if s is None:
            print("  %-24s 不存在" % it)
        else:
            print("  %-24s %8.1f KB" % (it, s / 1024.0))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="真的删（默认只列出来）")
    ap.add_argument("--tools", action="store_true", help="连一次性工具一起删")
    args = ap.parse_args()

    targets = list(DEV_ONLY) + list(ARTIFACTS)
    if args.tools:
        targets += TOOLS
    targets = [t for t in targets if os.path.exists(os.path.join(HERE, t))]

    show("将删除（调试/预览 + 产物%s）："
         % ("+ 一次性工具" if args.tools else ""), targets)

    missing_req = [f for f in REQUIRED
                   if not os.path.exists(os.path.join(HERE, f))]
    missing_cfg = [f for f in CONFIGS
                   if not os.path.exists(os.path.join(HERE, f))]

    print("\n运行必需文件检查")
    if missing_req:
        print("  ✗ 缺少必需文件：%s" % ", ".join(missing_req))
        print("  → 说明这个目录不完整，先别删")
        return 1
    print("  ✓ %d 个运行时文件都在" % len(REQUIRED))

    print("\n配置检查")
    for f in CONFIGS:
        ok = f not in missing_cfg
        print("  [%s] %s" % ("✓" if ok else "!", f))
    if missing_cfg:
        print("  ⚠ 缺 cameras.json 会导致相机角色取不到，先跑 cam_devices.py --map")
    print("  （calib.json / place.json 只有坐标法才用，v1.6 走视觉对中，不需要）")

    if not args.yes:
        print("\n这是预览，没有删任何东西。确认无误后加 --yes 执行。")
        return 0

    if not targets:
        print("\n没有要删的文件。")
        return 0

    print("\n开始删除…")
    for t in targets:
        p = os.path.join(HERE, t)
        try:
            if os.path.isdir(p):
                shutil.rmtree(p)
            else:
                os.remove(p)
            print("  已删 %s" % t)
        except OSError as e:
            print("  失败 %s: %s" % (t, e))

    print("\n剩余文件：")
    for f in sorted(os.listdir(HERE)):
        if f.startswith("."):
            continue
        if f == "qr":
            print("  qr/  (%s)" % ", ".join(sorted(os.listdir(os.path.join(HERE, "qr")))))
        else:
            print("  %s" % f)
    print("\n建议再跑一次： python3 selfcheck.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
