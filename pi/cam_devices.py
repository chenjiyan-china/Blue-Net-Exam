#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""相机分配工具：列出设备 / 绑定角色 / 自检

用法
----
    python3 cam_devices.py --list          # 列出插着的相机（含 USB 口）
    python3 cam_devices.py --set color 0   # 把 color 绑到 /dev/video0
    python3 cam_devices.py --set qr 2
    python3 cam_devices.py --show          # 看当前角色分配
    python3 cam_devices.py --check         # 两个角色各抓一帧验证
"""
import argparse
import sys

import camera_conf as cc


def cmd_list():
    cams = cc.scan()
    if not cams:
        print("没找到采集设备（/dev/video* 里没有 index=0 的节点）")
        return
    print("当前插着的相机：")
    print("  索引  节点          名字                     USB 口")
    for i, c in enumerate(cams):
        print("  %-4d %-13s %-24s %s"
              % (i, c["node"], c["name"][:24], c["port"]))
    print("\n提示：两台同型号相机名字一样，只能靠 USB 口区分。")
    print("     把颜色相机插固定口后，用 --set 绑定一次即可。")


def cmd_set(role, value):
    if role not in cc.ROLES:
        print("角色只能是: %s" % " / ".join(cc.ROLES))
        return 1
    if str(value).isdigit():
        cams = cc.scan()
        i = int(value)
        if i >= len(cams):
            print("没有第 %d 台相机（当前 %d 台）" % (i, len(cams)))
            return 1
        node = cams[i]["node"]
        port = cams[i]["port"]
    else:
        node = value
        port = "手工指定"
    conf = cc.load_conf()
    conf[role] = node
    path = cc.save_conf(conf)
    print("已绑定 %s -> %s（USB 口 %s）" % (role, node, port))
    print("写入: %s" % path)
    return 0


def cmd_show():
    print("当前角色分配：")
    for role in cc.ROLES:
        print("  %-6s -> %s" % (role, cc.device_for(role)))
    conf = cc.load_conf()
    src = "cameras.json" if conf else "默认/环境变量"
    print("来源：%s" % src)


def cmd_check():
    try:
        import cv2
    except ImportError:
        print("需要 cv2 才能自检")
        return 1
    ok_all = True
    for role in cc.ROLES:
        dev = cc.device_for(role)
        cap = cv2.VideoCapture(dev if isinstance(dev, str) else int(dev),
                               cv2.CAP_V4L2)
        if not cap.isOpened():
            print("  [FAIL] %-6s %s 打不开" % (role, dev))
            ok_all = False
            continue
        good = 0
        for _ in range(8):
            ok, frame = cap.read()
            if ok:
                good += 1
        cap.release()
        if good:
            print("  [ OK ] %-6s %s 出图 %d/8 帧，%dx%d"
                  % (role, dev, good, frame.shape[1], frame.shape[0]))
        else:
            print("  [FAIL] %-6s %s 打开了但取不到帧" % (role, dev))
            ok_all = False
    return 0 if ok_all else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--set", nargs=2, metavar=("ROLE", "INDEX|NODE"))
    args = ap.parse_args()

    if args.list:
        cmd_list()
    elif args.set:
        return cmd_set(args.set[0], args.set[1])
    elif args.show:
        cmd_show()
    elif args.check:
        return cmd_check()
    else:
        cmd_list()
        print()
        cmd_show()
    return 0


if __name__ == "__main__":
    sys.exit(main())
