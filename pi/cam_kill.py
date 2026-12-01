#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""杀掉占着某台相机的进程

场景
----
「摄像头打不开 / 设备忙 / 上一个脚本没退干净」时用。

用法
----
    python3 cam_kill.py              # 默认处理二维码相机（qr）
    python3 cam_kill.py --role color # 处理颜色相机
    python3 cam_kill.py --list       # 只看谁占着，不杀
    python3 cam_kill.py --dev /dev/video0
    python3 cam_kill.py --all        # 两台都处理
"""
import argparse
import os
import signal
import sys
import time

import camera_conf as cc


def holders(dev):
    """扫 /proc 找出打开着 dev 的进程 → [(pid, cmdline)]"""
    target = os.path.realpath(dev)
    out = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        fd_dir = "/proc/%s/fd" % pid
        try:
            fds = os.listdir(fd_dir)
        except (PermissionError, FileNotFoundError):
            continue
        for fd in fds:
            try:
                link = os.readlink(os.path.join(fd_dir, fd))
            except (PermissionError, FileNotFoundError, OSError):
                continue
            if link == target or link == dev:
                try:
                    with open("/proc/%s/cmdline" % pid, "rb") as f:
                        cmd = f.read().replace(b"\0", b" ").decode(
                            "utf-8", "ignore").strip()
                except OSError:
                    cmd = "?"
                out.append((int(pid), cmd))
                break
    return out


def describe(dev):
    return "%s -> %s" % (dev, os.path.realpath(dev))


def kill_pids(pids, force=False):
    sig = signal.SIGKILL if force else signal.SIGTERM
    for pid in pids:
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            print("  ! pid %d 没权限（可能是 sudo 起的），用 sudo 跑本脚本" % pid)


def try_open(dev):
    """验证设备能不能打开"""
    try:
        import cv2
    except ImportError:
        return None
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    ok = cap.isOpened()
    if ok:
        ok, _ = cap.read()
    cap.release()
    return ok


SKIP_HINTS = ("webcam", "calib_gripper", "calib_arm", "diag_",
              "run_my_part", "pi_vision/main")


def is_tool(cmd):
    """是不是"人正在用的调试工具"（--skip-tools 时不杀）"""
    return any(h in cmd for h in SKIP_HINTS)


def handle(role, dev, do_kill, skip_tools=False):
    print("=== %s ===" % describe(dev))
    hs = holders(dev)
    if not hs:
        print("  没有进程占着它")
    else:
        for pid, cmd in hs:
            print("  pid %-6d %s" % (pid, cmd[:90]))

    ok = try_open(dev)
    if ok is not None:
        print("  能打开: %s" % ("是" if ok else "否"))
        if ok:
            return True
        if not hs:
            print("  打不开但也没人占 —— 可能是驱动/线的问题（拔插一次试试）")
            return False

    if not do_kill:
        return False

    pids = [p for p, cmd in hs if not (skip_tools and is_tool(cmd))]
    if skip_tools and len(pids) < len(hs):
        kept = [p for p, c in hs if skip_tools and is_tool(c)]
        print("  --skip-tools：保留调试工具 %s" % kept)
    if not pids:
        # 占着相机的都是"人正在用"的工具，不动它
        return True
    print("  结束进程 %s（先 SIGTERM）…" % pids)
    kill_pids(pids)
    time.sleep(1.0)

    left = [p for p, _ in holders(dev)]
    if left:
        print("  还活着 %s，用 SIGKILL" % left)
        kill_pids(left, force=True)
        time.sleep(0.5)

    ok = try_open(dev)
    print("  清理后能打开: %s" % ("是 ✓" if ok else "否 ✗"))
    return bool(ok)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", choices=["qr", "color"], default="qr")
    ap.add_argument("--dev", default=None, help="直接指定设备，覆盖 --role")
    ap.add_argument("--list", action="store_true", help="只看不杀")
    ap.add_argument("--all", action="store_true", help="两台都处理")
    ap.add_argument("--skip-tools", action="store_true",
                    help="别杀 webcam / calib_gripper 这类调试工具"
                         "（开机自启时用，免得把正在看的预览打断）")
    args = ap.parse_args()

    if args.dev:
        targets = [(None, args.dev)]
    elif args.all:
        targets = []
        for role in ("color", "qr"):
            d = cc.device_for(role)
            if d:
                targets.append((role, d))
    else:
        d = cc.device_for(args.role)
        if d is None:
            print(cc.role_hint(args.role))
            return 1
        targets = [(args.role, d)]

    ok_all = True
    for i, (role, dev) in enumerate(targets):
        if i:
            print()
        if not handle(role, dev, not args.list, args.skip_tools):
            ok_all = False
        if args.list:
            ok_all = True

    if args.list:
        return 0
    print()
    print("完成。重新开预览：" if ok_all else "没弄干净，可能需要 sudo：")
    if ok_all:
        print("  颜色相机: python3 webcam.py")
        print("  二维码相机: python3 webcam_qr.py")
    else:
        print("  sudo python3 cam_kill.py --role %s" % args.role)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
