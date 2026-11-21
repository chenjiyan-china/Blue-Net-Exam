#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""摄像头网页直播（MJPEG）+ 相机参数预设

在树莓派上跑，然后在电脑/手机浏览器打开网址就能看实时画面。

用法:
    python webcam.py                        # 用内置预设
    python webcam.py --no-preset            # 不改相机参数（恢复出厂行为）
    python webcam.py --exposure 300         # 临时改曝光
    python webcam.py --saturation 100       # 临时改饱和度
    python webcam.py --print-ctrl           # 只打印相机当前参数后退出
    python webcam.py --flip h               # 画面左右镜像

打开:
    http://<树莓派IP>:8080
    /snap   单张截图    /status  状态 JSON
"""
import argparse
import json
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

# ============================================================
# 相机档位表（按实测调的，改这里就行）
#
# 实测结论（2026-11-20/21，室内白光，640x480 MJPG）：
#   · 原厂把 brightness 拉到最大 64、gamma 400 → 画面发白、颜色发灰
#   · 自动白平衡要从"跑偏"收敛回中性需要 **~40 帧(≈1.5s)**：
#     强制 2800K 后切回自动，第 3 帧 R-B=+16 → 第 47 帧才 +2（仍在缓慢漂）
#     ⇒ 开相机后必须先丢 ~40 帧再判颜色
#   · 本相机固定 6500K 略偏蓝（白参考 R-B=-32），自动白平衡落在 R-B=+3（最中性）
#     ⇒ 自动白平衡更准；固定色温只用于"要求稳定"的场景（看路/靶标）
#   · 手动曝光 1000/2500 都过曝，自动曝光更稳
# ============================================================
_COMMON = dict(
    auto_exposure=True,     # 自动曝光（手动会过曝）
    exposure=250,           # 仅 auto_exposure=False 时生效（100µs 单位）
    auto_wb=True,           # 自动白平衡（本机固定色温偏蓝）
    wb_temp=6500,           # 仅 auto_wb=False 时生效
    power_line=1,           # 1 = 50Hz（中国），原 2 = 60Hz 会闪
    backlight=0,            # 原 1，关背光补偿
)

CAMERA_PROFILES = {
    # 通用预览 / 调试
    "main": dict(_COMMON, brightness=0, contrast=50, saturation=85,
                 gamma=300, sharpness=60),
    # 色球识别：饱和度拉满一点，颜色分离更开
    "color": dict(_COMMON, brightness=0, contrast=55, saturation=100,
                  gamma=300, sharpness=60),
    # 二维码：看对比度不看颜色，降饱和避免彩边干扰解码
    "qr": dict(_COMMON, brightness=4, contrast=62, saturation=55,
               gamma=320, sharpness=75),
}

# 开相机后丢弃的帧数：等自动曝光/白平衡收敛（实测约 40 帧）
SETTLE_FRAMES = 40

# 兼容旧名字
CAMERA_PRESET = CAMERA_PROFILES["main"]

# v4l2 控制名 → (最小, 最大)，设值前做一次夹取，防止越界被驱动拒绝
CTRL_RANGE = {
    "brightness": (-64, 64),
    "contrast": (0, 100),
    "saturation": (0, 100),
    "gamma": (100, 500),
    "sharpness": (0, 100),
    "backlight_compensation": (0, 121),
    "white_balance_temperature": (2800, 6500),
    "exposure_time_absolute": (50, 10000),
    "power_line_frequency": (0, 2),
}

STATE = {"jpg": None, "seq": 0, "fps": 0.0, "w": 0, "h": 0}
LOCK = threading.Lock()


# ---------------------------------------------------------------- 相机参数
def _v4l2(dev, ctrls, quiet=True):
    """调 v4l2-ctl 设置一组控制项"""
    if not ctrls:
        return True
    cmd = ["v4l2-ctl", "-d", dev, "--set-ctrl=" + ",".join(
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


def _clamp(name, val):
    lo, hi = CTRL_RANGE.get(name, (-10 ** 6, 10 ** 6))
    return max(lo, min(hi, int(val)))


def apply_camera_preset(dev, preset, verbose=True):
    """先关自动项，再写手动值（顺序不能反，否则手动值被判为 inactive）"""
    if verbose:
        print("应用相机预设:")

    # 1) 先关自动
    auto = {
        "white_balance_automatic": 1 if preset.get("auto_wb") else 0,
        "auto_exposure": 1 if not preset.get("auto_exposure") else 3,
    }
    _v4l2(dev, auto)

    # 2) 再写手动值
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
        print("  %s" % ("✓ 已写入" if ok else "⚠ 部分参数未生效（驱动可能不支持）"))


def print_controls(dev):
    """打印相机当前参数（排查用）"""
    try:
        r = subprocess.run(["v4l2-ctl", "-d", dev, "--list-ctrls"],
                           capture_output=True, text=True, timeout=5)
        keep = ("brightness", "contrast", "saturation", "gamma", "sharpness",
                "white_balance_automatic", "white_balance_temperature",
                "auto_exposure", "exposure_time_absolute",
                "power_line_frequency", "backlight_compensation")
        for line in r.stdout.splitlines():
            s = line.strip()
            if any(s.startswith(k) for k in keep):
                print("  " + s)
    except Exception as e:
        print("读取失败: %s" % e)


# ---------------------------------------------------------------- 采集线程
def capture_loop(cap, quality, fps_target, flip):
    prev = time.time()
    while True:
        ok, frame = cap.read()
        if not ok:
            time.sleep(0.02)
            continue

        if flip == "h":
            frame = cv2.flip(frame, 1)
        elif flip == "v":
            frame = cv2.flip(frame, 0)
        elif flip == "hv":
            frame = cv2.flip(frame, -1)

        ok2, buf = cv2.imencode(".jpg", frame,
                                [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok2:
            continue

        now = time.time()
        dt = max(now - prev, 1e-6)
        prev = now
        with LOCK:
            STATE["jpg"] = buf.tobytes()
            STATE["seq"] += 1
            STATE["fps"] = 0.9 * STATE["fps"] + 0.1 * (1.0 / dt)
            STATE["h"], STATE["w"] = frame.shape[:2]

        time.sleep(max(1.0 / fps_target - (time.time() - now), 0))


# ---------------------------------------------------------------- 网页
PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pi Camera</title>
<style>
  body{margin:0;background:#111;color:#ddd;font-family:system-ui,sans-serif;
       display:flex;flex-direction:column;align-items:center}
  h1{font-size:16px;font-weight:500;margin:12px 0 8px}
  img{max-width:100vw;max-height:80vh;background:#000;border-radius:6px}
  .bar{font-size:13px;color:#888;margin:8px}
  a{color:#4ea1ff;text-decoration:none;margin:0 6px}
</style></head>
<body>
  <h1>树莓派摄像头 · 实时画面</h1>
  <img id="v" src="/stream">
  <div class="bar">
    <a href="/snap">单张截图</a>
    <a href="/status">状态</a>
    <span id="s"></span>
  </div>
<script>
setInterval(async () => {
  try {
    const r = await fetch('/status');
    const j = await r.json();
    document.getElementById('s').textContent =
      `${j.width}x${j.height}  ${j.fps.toFixed(1)} fps  #${j.seq}`;
  } catch (e) {}
}, 1000);
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]

        if path == "/":
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/snap":
            with LOCK:
                jpg = STATE["jpg"]
            if not jpg:
                self.send_error(503, "no frame yet")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(jpg)

        elif path == "/status":
            with LOCK:
                j = {"width": STATE["w"], "height": STATE["h"],
                     "fps": STATE["fps"], "seq": STATE["seq"]}
            body = json.dumps(j).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type",
                             "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            last = -1
            try:
                while True:
                    with LOCK:
                        jpg = STATE["jpg"]
                        seq = STATE["seq"]
                    if jpg is None or seq == last:
                        time.sleep(0.005)
                        continue
                    last = seq
                    self.wfile.write(b"--frame\r\n")
                    self.wfile.write(b"Content-Type: image/jpeg\r\n")
                    self.wfile.write(b"Content-Length: %d\r\n\r\n" % len(jpg))
                    self.wfile.write(jpg)
                    self.wfile.write(b"\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            self.send_error(404)


# ---------------------------------------------------------------- 工具
def local_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", type=int, default=0)
    ap.add_argument("--dev", default="/dev/video0")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--quality", type=int, default=75)
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--flip", choices=["h", "v", "hv"], default=None)
    ap.add_argument("--no-preset", action="store_true", help="不修改相机参数")
    ap.add_argument("--print-ctrl", action="store_true", help="打印相机参数后退出")
    ap.add_argument("--profile", choices=sorted(CAMERA_PROFILES), default="main",
                    help="相机档位（main/color/qr）")
    ap.add_argument("--settle", type=int, default=SETTLE_FRAMES,
                    help="开相机后丢弃多少帧等自动曝光/白平衡收敛")
    # 临时覆盖预设
    ap.add_argument("--exposure", type=int)
    ap.add_argument("--saturation", type=int)
    ap.add_argument("--brightness", type=int)
    ap.add_argument("--wb", type=int)
    args = ap.parse_args()

    if args.print_ctrl:
        print("相机当前参数 (%s):" % args.dev)
        print_controls(args.dev)
        return

    preset = dict(CAMERA_PROFILES[args.profile])
    if args.exposure is not None:
        preset["exposure"] = args.exposure
        preset["auto_exposure"] = False
    if args.saturation is not None:
        preset["saturation"] = args.saturation
    if args.brightness is not None:
        preset["brightness"] = args.brightness
    if args.wb is not None:
        preset["wb_temp"] = args.wb
        preset["auto_wb"] = False

    cap = cv2.VideoCapture(args.src, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("摄像头打不开: src=%d" % args.src)
        return
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_FPS, args.fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    if not args.no_preset:
        apply_camera_preset(args.dev, preset, verbose=False)
        # 等自动曝光/白平衡收敛：实测约 40 帧（否则头一秒颜色是错的）
        if args.settle > 0:
            t0 = time.time()
            for _ in range(args.settle):
                cap.read()
            print("已丢弃 %d 帧等待自动曝光/白平衡收敛（%.2fs）"
                  % (args.settle, time.time() - t0))

    t = threading.Thread(target=capture_loop,
                         args=(cap, args.quality, args.fps, args.flip),
                         daemon=True)
    t.start()

    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    ips = local_ips()
    print("=" * 52)
    print(" 摄像头直播已启动")
    for ip in ips:
        print("   http://%s:%d" % (ip, args.port))
    if not ips:
        print("   http://<树莓派IP>:%d" % args.port)
    print(" Ctrl+C 退出")
    print("=" * 52)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        cap.release()


if __name__ == "__main__":
    main()
