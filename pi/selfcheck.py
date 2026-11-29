#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""环境自检：一条命令看出"为什么跑不起来"

用法:
    cd ~/projects/car/pi
    python3 selfcheck.py

检查项：
    Python / 依赖库 / 各模块能否导入 / 配置文件 / 相机角色 / 串口
"""
import os
import sys

OK, BAD, WARN = "✓", "✗", "!"

fails = []


def line(name, ok, detail=""):
    mark = OK if ok else BAD
    print("  [%s] %-24s %s" % (mark, name, detail))
    if not ok:
        fails.append(name)


def warn(name, detail=""):
    print("  [%s] %-24s %s" % (WARN, name, detail))


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    os.chdir(here)
    print("工作目录: %s" % here)
    print()

    # 1. Python
    print("Python")
    line("版本", sys.version_info >= (3, 7), sys.version.split()[0])

    # 2. 第三方库
    print("\n依赖库")
    for mod in ("cv2", "numpy", "serial"):
        try:
            m = __import__(mod)
            v = getattr(m, "__version__", "?")
            line(mod, True, v)
        except Exception as e:
            line(mod, False, "%s: %s" % (type(e).__name__, e))

    # 3. 模块导入
    print("\n项目模块")
    modules = [
        ("colors", "颜色表"),
        ("serial_link", "串口协议"),
        ("camera_conf", "相机角色"),
        ("camera_lease", "相机租约"),
        ("ball_color", "色球识别"),
        ("vision", "视觉总入口"),
        ("bucket", "排爆桶"),

        ("webcam", "颜色预览"),

        ("pi_main", "主控"),
    ]
    for name, desc in modules:
        try:
            __import__(name)
            line("%s (%s)" % (name, desc), True)
        except Exception as e:
            line("%s (%s)" % (name, desc), False,
                 "%s: %s" % (type(e).__name__, e))

    # 3.5 队友的扫码模块
    print("\n队友模块（任务 1）")
    try:
        import importlib
        import os as _os
        import sys as _sys
        here = _os.path.dirname(_os.path.abspath(__file__))
        cands = [_os.path.expanduser("~/projects/qr_zone"),
                 _os.path.dirname(here), here]
        mod = None
        for p in cands:
            if _os.path.isdir(p) and p not in _sys.path:
                _sys.path.insert(0, p)
            try:
                mod = importlib.import_module("pi_vision.qr")
                if mod is not None:
                    break
            except Exception:
                mod = None
        line("pi_vision.qr (扫码)", mod is not None,
             "有 Reader/decode" if mod is not None else
             "没找到（--qr-path 指到 ~/projects/qr_zone）")
        try:
            zmod = importlib.import_module("pi_vision.zone")
        except Exception:
            zmod = None
        line("pi_vision.zone (安置区)", zmod is not None,
             "有 detect/pick" if zmod is not None else
             "没找到（--qr-path 指到 ~/projects/qr_zone）")
    except Exception as e:
        line("pi_vision.qr", False, str(e))

    # 4. 配置文件
    print("\n配置")
    for fn, desc, hint in (
            ("cameras.json", "相机绑定", "跑 cam_devices.py --map"),
            ("calib.json", "单应矩阵标定", "只有坐标法/调试需要"),
            ("place.json", "放球点", "只有坐标法/调试需要")):
        if os.path.exists(fn):
            line(fn, True, desc)
        elif fn == "cameras.json":
            warn(fn, "%s还没配（%s）" % (desc, hint))
        else:
            # v1.6 走视觉对中，这两样不是必需的
            warn(fn, "%s没配（不影响比赛，%s）" % (desc, hint))

    # 5. 相机
    print("\n相机")
    try:
        import camera_conf as cc
        cams = cc.scan()
        if cams:
            for c in cams:
                print("         %-13s %-22s USB口 %s" %
                      (c["node"], c["name"][:22], c["port"]))
        else:
            warn("没找到 USB 相机", "检查线 / 供电")
        for role in ("color", "qr"):
            dev = cc.device_for(role)
            if role == "qr" and dev is None:
                # 扫码用队友的 pi_vision.qr，插上相机才会有设备
                warn("角色 qr", "没插扫码相机（扫码任务时才需要）")
                continue
            line("角色 %s" % role, dev is not None, str(dev))
    except Exception as e:
        line("相机模块", False, str(e))

    # 6. 串口
    print("\n串口")
    try:
        import glob
        ports = sorted(glob.glob("/dev/ttyUSB*")) + sorted(glob.glob("/dev/ttyACM*"))
        if ports:
            for p in ports:
                print("         %s" % p)
            line("找到串口", True, "%d 个" % len(ports))
        else:
            warn("没找到 /dev/ttyUSB*", "板子没插？")
    except Exception as e:
        line("串口扫描", False, str(e))

    print()
    if fails:
        print("=" * 52)
        print(" 有 %d 项失败：" % len(fails))
        for f in fails:
            print("   - %s" % f)
        print(" 先解决它们，再跑 pi_main.py")
        return 1
    print("=" * 52)
    print(" 全部通过 ✓  可以直接跑：")
    print("   python3 pi_main.py /dev/ttyUSB0 --lease   # 主程序")
    return 0


if __name__ == "__main__":
    sys.exit(main())
