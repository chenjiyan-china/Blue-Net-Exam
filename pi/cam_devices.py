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
        print("没找到采集设备（/dev/video* 里没有 USB 相机的 index=0 节点）")
        return
    print("当前插着的 USB 相机：")
    print("  索引  节点          名字                     USB 口   速率")
    for i, c in enumerate(cams):
        sp = c.get("speed", "")
        kind = "USB3" if sp and float(sp or 0) >= 5000 else "USB2"
        print("  %-4d %-13s %-24s %-8s %s" % (i, c["node"], c["name"][:24],
                                             c["port"], kind))
    print("\n提示：两台同型号相机名字一样，只能靠 USB 口区分。")


def cmd_map():
    """交互式绑定：一次只插一台，记下各自的 USB 口"""
    print("=" * 52)
    print(" 相机绑定向导（按 USB 口绑定，插拔顺序变了也不会认错）")
    print("=" * 52)
    ports = {}
    for role, label in (("color", "颜色相机"), ("qr", "扫码相机")):
        print("\n【%s】请只插这一台相机，拔掉另一台，然后按回车…" % label)
        try:
            input()
        except EOFError:
            print("需要交互式终端")
            return 1
        cams = cc.scan()
        if not cams:
            print("  ✗ 没检测到相机，检查线插好没有，再跑一次")
            return 1
        if len(cams) > 1:
            print("  ✗ 检测到 %d 台，先拔到只剩 1 台" % len(cams))
            for c in cams:
                print("     %-13s %s" % (c["node"], c["port"]))
            return 1
        c = cams[0]
        sp = c.get("speed", "")
        kind = "USB3" if sp and float(sp or 0) >= 5000 else "USB2"
        ports[role] = c["port"]
        print("  ✓ %s -> %s（USB 口 %s，%s）" % (label, c["node"], c["port"], kind))

    if ports["color"] == ports["qr"]:
        print("\n✗ 两次检测到同一个口，说明没换相机，重来一次")
        return 1

    conf = cc.load_conf()
    for role, port in ports.items():
        conf[role] = {"port": port}
    path = cc.save_conf(conf)
    print("\n✓ 已写入 %s" % path)
    for role in cc.ROLES:
        print("  %-6s -> USB 口 %s" % (role, ports[role]))

    print("\n可选：装 udev 规则后可以用 /dev/cam_color、/dev/cam_qr 这样的稳定名字")
    print("把下面两行写进 /etc/udev/rules.d/99-cam-roles.rules：")
    for role in cc.ROLES:
        print('SUBSYSTEM=="video4linux", KERNELS=="%s", ATTRS{index}=="0", '
              'SYMLINK+="cam_%s"' % (ports[role], role))
    return 0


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
        conf = cc.load_conf()
        conf[role] = {"port": port}       # 按口绑定，插拔顺序变了也不怕
    else:
        node = value
        port = "手工指定"
        conf = cc.load_conf()
        conf[role] = {"node": node}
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
    ap.add_argument("--map", action="store_true", help="交互式按 USB 口绑定两台相机")
    ap.add_argument("--set", nargs=2, metavar=("ROLE", "INDEX|NODE"))
    args = ap.parse_args()

    if args.list:
        cmd_list()
    elif args.map:
        return cmd_map()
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
