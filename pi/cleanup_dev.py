#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""清理调试用的文件，把 pi/ 收成"上车跑的干净目录"

和以前不一样的地方：**先看自启动配置再决定删不删**。

    · car.service / crontab 里引用的文件（比如 cam_kill.py）绝对不能删
    · 只有"没人引用 + 不是运行必需"的调试工具才会被删
    · 诊断/扫描类工具（diag_*.py、check_undefined.py）上车一律不需要，
      除非被自启动引用 —— 那种情况会自动保留并提示

用法
----
    python3 cleanup_dev.py                # 只列清单，不动（默认）
    python3 cleanup_dev.py --yes          # 真删
    python3 cleanup_dev.py --yes --tools  # 连一次性工具一起删
    python3 cleanup_dev.py --list-all     # 每类都列出来（含保留的）
"""
import argparse
import glob
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# 🔵 调试/预览：上车可以删（但**被自启动引用就不删**）
DEV_ONLY = [
    "webcam.py",          # 颜色相机网页预览
    "webcam_qr.py",       # 二维码相机预览
    # 所有 diag_*.py：球/深蓝/转速/面积/转盘/判色 的现场诊断工具
    # （用通配，以后新加的 diag_ 也自动算进来）
    "diag_*.py",
    "check_undefined.py",  # 扫"用了没定义"的名字（开发期用，上车不需要）
    "cam_kill.py",        # 清相机的进程 —— car.service 的 ExecStartPre 会用它！
    "start_car.sh",       # crontab @reboot 用的启动包装（用 systemd 就不需要）
    "install_cron.sh",    # 装 crontab 自启用
    "install_service.sh", # 装 systemd 服务用
    "vscode_reset.sh",    # 清 VS Code 远程缓存
    "network-config.pi",  # 网络配置模板（配好就不用了）
]

# ❌ 产物
ARTIFACTS = [
    "__pycache__",
    "*.jpg",
    "out_*",
]

# 🟡 一次性工具（--tools 才删）
TOOLS = [
    "cam_devices.py",     # 相机绑定完就不需要
    "calib_arm.py",       # 标定完就不需要
    "calib_gripper.py",   # 标定完就不需要
    "selfcheck.py",       # 环境自检（出问题才有用，可留）
]

# 🟢 运行必需 —— 永远不删，删完还要检查它们还在
#    （cam_kill.py 虽然算调试工具，但 car.service 的 ExecStartPre 会引用它，
#      cleanup 会自动检测到"被自启动引用"并保留）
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
    # 现场应急脚本，上车也要留
    "safe_off.sh",        # 断电前先 sync + 关服务
    "wifi_diag.sh",       # 现场没网时排查
    "setup_sd_protect.sh",  # 可选，但很小，留着
]

# 配置（不在 git，但运行时必须有）
CONFIGS = ["cameras.json"]


def sh(cmd):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           timeout=10)
        return p.stdout or ""
    except Exception:
        return ""


def strip_comments(text):
    """去掉 # / ; 开头的行和行尾注释 —— 注释里提到的文件名不算"被引用"

    （踩过：car.service 的注释里写了"别杀 webcam.py"，结果 webcam.py
      被当成自启动引用，永远删不掉）
    """
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith(";"):
            continue
        for mark in (" #", "\t#", " ;"):
            i = s.find(mark)
            if i > 0:
                s = s[:i]
        out.append(s)
    return "\n".join(out)


def autostart_text():
    """把"自启动会用到的文件"全部收集起来（systemd + crontab + 本地 unit）"""
    text = ""
    text += sh("systemctl cat car 2>/dev/null")
    text += sh("crontab -l 2>/dev/null")
    for name in ("car.service", "dsh-vision.service"):
        p = os.path.join(HERE, name)
        if os.path.exists(p):
            text += open(p, encoding="utf-8", errors="replace").read()
    return strip_comments(text)


def referenced(text, fname):
    """自启动配置里有没有提到这个文件名"""
    if not text:
        return False
    return re.search(r"(?<![\w.-])" + re.escape(fname) + r"(?![\w.-])",
                     text) is not None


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
    try:
        return os.path.getsize(p)
    except OSError:
        return None


def expand(patterns):
    out = []
    for pat in patterns:
        if any(ch in pat for ch in "*?["):
            for p in sorted(glob.glob(os.path.join(HERE, pat))):
                out.append(os.path.basename(p))
        else:
            out.append(pat)
    return out


def human(n):
    if n is None:
        return "-"
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return "%.0f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0
    return "%.1f GB" % n


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--yes", action="store_true", help="真的删（默认只看）")
    ap.add_argument("--tools", action="store_true", help="连一次性工具一起删")
    ap.add_argument("--list-all", action="store_true", help="把保留的也列出来")
    args = ap.parse_args()

    at = autostart_text()
    protected = set(REQUIRED) | set(CONFIGS)

    print("=" * 66)
    print(" 清理前检查：自启动引用")
    print("=" * 66)
    hits = [f for f in expand(DEV_ONLY) + expand(TOOLS)
            if referenced(at, f)]
    if hits:
        for f in hits:
            print("  🔒 %-22s 被自启动引用，**不能删**" % f)
        print("     （systemd: systemctl cat car / crontab -l 里能看到）")
    else:
        print("  （自启动没有引用任何工具文件）")

    groups = [("调试/预览", expand(DEV_ONLY)),
              ("产物", expand(ARTIFACTS)),
              ("一次性工具", expand(TOOLS) if args.tools else [])]

    to_delete, kept = [], []
    for title, files in groups:
        print("\n" + "-" * 66)
        print(" %s%s" % (title, "" if files else "（无）"))
        print("-" * 66)
        for f in files:
            p = os.path.join(HERE, f)
            if not os.path.exists(p):
                continue
            sz = size_of(f)
            if f in protected:
                kept.append((f, "运行必需"))
                if args.list_all:
                    print("  🟢 %-24s %-9s 保留（运行必需）" % (f, human(sz)))
                continue
            if referenced(at, f):
                kept.append((f, "自启动引用"))
                print("  🔒 %-24s %-9s 保留（自启动在用）" % (f, human(sz)))
                continue
            print("  🗑  %-24s %-9s 删除" % (f, human(sz)))
            to_delete.append(f)

    print("\n" + "=" * 66)
    print(" 将被删除 %d 项，保留 %d 项" % (len(to_delete), len(kept)))
    if kept and not args.list_all:
        print(" 保留：", ", ".join("%s(%s)" % (f, why) for f, why in kept[:8]),
              "…" if len(kept) > 8 else "")
    print("=" * 66)

    if not args.yes:
        print("\n（这是预览，加 --yes 才会真删）")
        return 0

    for f in to_delete:
        p = os.path.join(HERE, f)
        try:
            if os.path.isdir(p):
                shutil.rmtree(p)
            else:
                os.remove(p)
            print("  已删 %s" % f)
        except OSError as e:
            print("  ✗ %s: %s" % (f, e))

    # 删完再检查运行必需还在不在
    print("\n检查运行必需文件：")
    missing = [f for f in REQUIRED if not os.path.exists(os.path.join(HERE, f))]
    if missing:
        print("  ⚠ 少了：%s" % ", ".join(missing))
        return 1
    print("  ✅ 都还在")
    return 0


if __name__ == "__main__":
    sys.exit(main())
