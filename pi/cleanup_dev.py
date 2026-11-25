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
DEV_ONLY = [
    "webcam.py",
    "webcam_qr.py",
    "qrfocus.py",
    "mission_test.py",
    "dual_test.py",
    "qr/analyze.py",
    "qr/bench.py",
]

# ❌ 产物
ARTIFACTS = [
    "__pycache__",
    "qr/__pycache__",
    "qr_annotated.jpg",
]

# 🟡 一次性工具（--tools 才删）
TOOLS = [
    "cam_devices.py",
    "calibrate.py",
    "qr/samples",
]

# 🟢 运行必需 —— 删完检查它们还在
REQUIRED = [
    "pi_main.py",
    "serial_link.py",
    "camera_conf.py",
    "camera_lease.py",
    "vision.py",
    "ball_color.py",
    "detect_scene_v3.py",
    "bucket.py",
    "vision_to_arm.py",
    "place_point.py",
    "qr/__init__.py",
    "qr/task.py",
    "qr/auto.py",
    "qr/scan.py",
]

# 配置（不在 git，但运行时必须有）
CONFIGS = ["cameras.json", "calib.json", "place.json"]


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
    print("  ✓ 14 个运行时文件都在")

    print("\n配置检查")
    for f in CONFIGS:
        ok = f not in missing_cfg
        print("  [%s] %s" % ("✓" if ok else "!", f))
    if missing_cfg:
        print("  ⚠ 缺配置会让标定/放球点失效，确认是不是真的还没标定")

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
