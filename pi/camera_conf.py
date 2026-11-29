#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""相机角色分配：哪一台看颜色、哪一台扫二维码

两台同型号 USB 相机在系统里都是 `/dev/videoN`，**编号会随插拔/开机顺序变**，
所以不能把 "video0 = 颜色" 写死。这里按下面的优先级给每个角色找设备：

1. `/dev/cam_color` `/dev/cam_qr`  —— udev 按 USB 口生成的稳定链接（最可靠）
2. 仓库里的 `cameras.json`：`{"color": "/dev/video0", "qr": "/dev/video2"}`
3. 环境变量 `CAM_COLOR` / `CAM_QR`
4. 默认索引（color=0, qr=1）

配套命令
--------
    python3 cam_devices.py --list          # 列出当前插着的相机（含 USB 口）
    python3 cam_devices.py --set color 0   # 写入 cameras.json
    python3 cam_devices.py --check         # 检查两个角色是否都能打开
"""
import glob
import json
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_PATH = os.path.join(HERE, "cameras.json")

ROLES = ("color", "qr")
DEFAULT_INDEX = {"color": 0, "qr": 1}

# v4l2 控制名 → (最小, 最大)
CTRL_RANGE = {    "brightness": (-64, 64),
    "contrast": (0, 100),
    "saturation": (0, 100),
    "gamma": (100, 500),
    "sharpness": (0, 100),
    "backlight_compensation": (0, 121),
    "white_balance_temperature": (2800, 6500),
    "exposure_time_absolute": (50, 10000),
    "power_line_frequency": (0, 2),
}

# ---------------------------------------------------------------- 相机档位
# 预览/颜色用的两档（二维码那档在 qr/scan.py::QR_PROFILE）
_COMMON = dict(
    auto_exposure=True,     # 自动曝光（手动会过曝）
    exposure=250,           # 仅 auto_exposure=False 时生效（100µs 单位）
    auto_wb=True,           # 自动白平衡（本机固定色温偏蓝）
    wb_temp=6500,           # 仅 auto_wb=False 时生效
    power_line=1,           # 1 = 50Hz（中国）
    backlight=0,            # 关背光补偿
)

PROFILES = {
    # 通用预览 / 调试
    "main": dict(_COMMON, brightness=0, contrast=50, saturation=85,
                 gamma=300, sharpness=60),
    # 色球识别：饱和度拉满，颜色分离更开
    "color": dict(_COMMON, brightness=0, contrast=55, saturation=100,
                  gamma=300, sharpness=60),
    # 扫码：对比度优先、降饱和（避免彩边干扰解码）
    "qr": dict(_COMMON, brightness=4, contrast=62, saturation=55,
               gamma=320, sharpness=90),
}

# 扫码档位的别名（老代码里叫 QR_PROFILE）
QR_PROFILE = PROFILES["qr"]

# 开相机后丢弃的帧数：等自动曝光/白平衡收敛（实测约 40 帧）
SETTLE_FRAMES = 40

# 画面朝向：相机倒装时需要上下翻转
#   "none" 正装 / "v" 倒装（上下翻）/ "h" 左右镜像 / "hv" 都翻
# 也可以在 cameras.json 里写 {"flip": "v"} 覆盖
FLIP = "v"
# 为什么默认是 "v"：这台车的相机是**倒装的**，不翻画面上下颠倒。
# 换成正装相机就改成 "none"；也可以用 cameras.json 里的 "flip" 覆盖。


def flip_frame(frame, flip=None):
    """统一入口：所有取到的帧都从这里过一遍

    flip 可以是 "none"/"h"/"v"/"hv"，也可以是翻转码（0/1/-1）；
    不传就用 cameras.json 里的配置（默认相机倒装，上下翻）。
    """
    import cv2
    if flip is None:
        code = flip_code()
    elif isinstance(flip, int):
        code = flip
    else:
        code = {"h": 1, "v": 0, "hv": -1}.get(str(flip).lower())
    if code is None:
        return frame
    return cv2.flip(frame, code)


def flip_code():
    """当前生效的翻转码：None=不翻，0=上下，1=左右，-1=都翻"""
    conf = load_conf()
    mode = conf.get("flip", FLIP)
    if mode in (None, "", "none", False):
        return None
    return {"h": 1, "v": 0, "hv": -1}.get(str(mode).lower(), 0)


# ---------------------------------------------------------------- 设备发现
def _read(path):
    """读一个小文本文件（sysfs 用），失败返回空串。"""
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def scan(include_all=False):
    """列出「采集节点」

    默认只保留 USB 相机（树莓派内部的 codec/ISP 节点也带 index=0，
    但它们不是相机，混进来会把索引搞乱）。
    """
    out = []
    for node in sorted(glob.glob("/dev/video*"),
                       key=lambda p: int(p.replace("/dev/video", "") or 0)):
        n = os.path.basename(node)
        idx = _read("/sys/class/video4linux/%s/index" % n)
        if idx != "0":              # index=1 是 metadata 节点，不能出图
            continue
        name = _read("/sys/class/video4linux/%s/name" % n)
        dev_link = os.path.realpath("/sys/class/video4linux/%s/device" % n)
        is_usb = "/usb" in dev_link
        if not is_usb and not include_all:
            continue
        port = os.path.basename(dev_link).split(":")[0]
        # USB2 口 480M，USB3 口 5000M —— 帮用户认物理口
        speed = _read(os.path.join(os.path.dirname(dev_link), "speed"))
        out.append({"node": node, "name": name, "port": port,
                    "speed": speed, "usb": dev_link, "is_usb": is_usb})
    return out


def load_conf():
    """读 cameras.json（角色 → 设备/端口）。文件不存在或坏了返回空 dict。"""
    # 注意用 utf-8-sig：Windows 上编辑过的 cameras.json 可能带 BOM，
    # 普通 utf-8 读会让 json.load 直接报错、绑定全部失效。
    for enc in ("utf-8-sig", "utf-8"):
        try:
            with open(CONF_PATH, encoding=enc) as f:
                conf = json.load(f)
            if isinstance(conf, dict):
                return conf
        except (OSError, ValueError):
            continue
    return {}


def save_conf(conf):
    """写 cameras.json，返回文件路径。"""
    with open(CONF_PATH, "w") as f:
        json.dump(conf, f, indent=2)
    return CONF_PATH


def support_sizes(dev):
    """相机支持哪些分辨率 → [(W,H), ...]（解析 v4l2-ctl 的输出）"""
    import re
    out = []
    try:
        r = subprocess.run(["v4l2-ctl", "-d", str(dev), "--list-formats-ext"],
                           capture_output=True, text=True, timeout=5)
    except Exception:
        return out
    for m in re.finditer(r"Size:\s*Discrete\s*(\d+)x(\d+)", r.stdout):
        wh = (int(m.group(1)), int(m.group(2)))
        if wh not in out:
            out.append(wh)
    return out


def warn_if_size(cap, want_w, want_h, dev=None, who=""):
    """设完分辨率后核对实际值 —— 驱动不支持时会静默改成别的"""
    aw = int(cap.get(3))
    ah = int(cap.get(4))
    if (aw, ah) != (want_w, want_h):
        print("⚠ %s 不支持 %dx%d，实际输出 %dx%d"
              % (who or "相机", want_w, want_h, aw, ah))
        if dev:
            sizes = support_sizes(dev)
            if sizes:
                print("  支持：%s" % " ".join("%dx%d" % s for s in sizes))
    return aw, ah


def device_for(role):
    """按角色返回设备

    优先级：udev 链接 → cameras.json（port/node/index）→ 环境变量 → 默认索引
    配了 port 但那个口没插设备时返回 None（宁可报错，也不要开错相机）。
    """
    link = "/dev/cam_%s" % role
    if os.path.exists(link):
        return link

    conf = load_conf().get(role)
    if conf:
        if isinstance(conf, dict):
            if conf.get("port"):
                for c in scan():
                    if c["port"] == conf["port"]:
                        return c["node"]
                return None                 # 口对了但没插
            if conf.get("node"):
                return conf["node"]
        elif isinstance(conf, str):
            if conf.startswith("/dev/"):
                return conf
            if conf.isdigit():
                return int(conf)
        elif isinstance(conf, int):
            return conf

    env = os.environ.get("CAM_%s" % role.upper())
    if env:
        return env

    return DEFAULT_INDEX.get(role, 0)


def role_hint(role):
    """给用户看的说明：这个角色应该插在哪"""
    conf = load_conf().get(role)
    if isinstance(conf, dict) and conf.get("port"):
        return "%s 相机应插在 USB 口 %s（cameras.json 里绑定的）" % (role, conf["port"])
    return "没找到 %s 相机；先用 python3 cam_devices.py --map 绑定一次" % role


def bind_port(role, port):
    """把某个角色绑到指定的 USB 口（写进 cameras.json）。
    
    参数
    ----
    role : "color" 或 "qr"
    port : USB 口路径，如 "1-1.3"（cam_devices.py --map 会自动取）"""
    conf = load_conf()
    conf[role] = {"port": port}
    return save_conf(conf)


# ---------------------------------------------------------------- 相机参数
def _clamp(name, val):
    """把 v4l2 控件值夹到合法范围内（范围见 CTRL_RANGE）。"""
    lo, hi = CTRL_RANGE.get(name, (-10 ** 6, 10 ** 6))
    return max(lo, min(hi, int(val)))


def _v4l2(dev, ctrls, quiet=True):
    """把一组控件值写进相机（调 v4l2-ctl，失败静默）。"""
    if not ctrls:
        return True
    cmd = ["v4l2-ctl", "-d", str(dev), "--set-ctrl=" + ",".join(
        "%s=%d" % (k, v) for k, v in ctrls.items())]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if r.returncode != 0 and not quiet:
            print("  ! %s" % (r.stderr.strip() or r.stdout.strip()))
        return r.returncode == 0
    except Exception as e:
        if not quiet:
            print("  ! v4l2-ctl 失败: %s" % e)
        return False


def apply_profile(dev, preset, verbose=False):
    """先关自动项，再写手动值（顺序不能反）"""
    if not preset:
        return True
    auto = {
        "white_balance_automatic": 1 if preset.get("auto_wb") else 0,
        "auto_exposure": 1 if not preset.get("auto_exposure") else 3,
    }
    _v4l2(dev, auto)

    manual = {}
    if not preset.get("auto_wb") and preset.get("wb_temp") is not None:
        manual["white_balance_temperature"] = _clamp(
            "white_balance_temperature", preset["wb_temp"])
    if not preset.get("auto_exposure") and preset.get("exposure") is not None:
        manual["exposure_time_absolute"] = _clamp(
            "exposure_time_absolute", preset["exposure"])

    for key, ctrl in (("brightness", "brightness"),
                      ("contrast", "contrast"),
                      ("saturation", "saturation"),
                      ("gamma", "gamma"),
                      ("sharpness", "sharpness"),
                      ("backlight", "backlight_compensation"),
                      ("power_line", "power_line_frequency")):
        if key in preset and preset[key] is not None:
            manual[ctrl] = _clamp(ctrl, preset[key])

    ok = _v4l2(dev, manual)
    if verbose:
        for k, v in manual.items():
            print("  %-28s = %d" % (k, v))
        print("  %s" % ("✓ 已写入" if ok else "⚠ 部分参数未生效"))
    return ok


def print_controls(dev):
    """打印相机当前的所有 v4l2 控件值（排查曝光/白平衡用）。"""
    try:
        r = subprocess.run(["v4l2-ctl", "-d", str(dev), "--list-ctrls"],
                           capture_output=True, text=True, timeout=5)
    except Exception as e:
        print("读取失败: %s" % e)
        return
    keep = ("brightness", "contrast", "saturation", "gamma", "sharpness",
            "white_balance_automatic", "white_balance_temperature",
            "auto_exposure", "exposure_time_absolute",
            "power_line_frequency", "backlight_compensation")
    for line in r.stdout.splitlines():
        s = line.strip()
        if any(s.startswith(k) for k in keep):
            print("  " + s)
