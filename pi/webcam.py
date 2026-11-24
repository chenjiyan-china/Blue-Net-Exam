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
import os
import socket
import subprocess
import sys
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

# 预览/颜色用的两个档位
# ⚠️ 二维码档位不在这里 —— 那是另一台相机，参数在 qr_scan.py::QR_PROFILE
PROFILES = {
    # 通用预览 / 调试
    "main": dict(_COMMON, brightness=0, contrast=50, saturation=85,
                 gamma=300, sharpness=60),
    # 色球识别：饱和度拉满一点，颜色分离更开
    "color": dict(_COMMON, brightness=0, contrast=55, saturation=100,
                  gamma=300, sharpness=60),
}

# 兼容旧名字（ball_color / camera_lease 还在用）
CAMERA_PROFILES = PROFILES
CAMERA_PRESET = PROFILES["main"]

# 开相机后丢弃的帧数：等自动曝光/白平衡收敛（实测约 40 帧）
SETTLE_FRAMES = 40


# ---------------------------------------------------------------- 相机参数
def apply_camera_preset(dev, preset, verbose=True):
    """转发给 camera_conf —— 参数写入只保留一份实现"""
    from camera_conf import apply_profile
    if verbose:
        print("应用相机预设:")
    return apply_profile(dev, preset, verbose=verbose)


def print_controls(dev):
    from camera_conf import print_controls as _pc
    _pc(dev)


STATE = {"jpg": None, "seq": 0, "fps": 0.0, "w": 0, "h": 0}
LOCK = threading.Lock()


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
    ap.add_argument("--role", choices=["color", "qr"], default="color",
                    help="用哪台相机：color=颜色相机 / qr=扫码相机")
    ap.add_argument("--src", default=None,
                    help="显式指定设备(/dev/videoN 或索引)，覆盖 --role")
    ap.add_argument("--dev", default=None, help="同 --src，用于写相机参数")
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

    # 设备：显式 --dev/--src 优先，否则按角色从 camera_conf 取
    from camera_conf import device_for, role_hint
    dev = args.dev if args.dev is not None else device_for(args.role)
    if dev is None:
        print(role_hint(args.role))
        print("插好相机后先跑一次: python3 cam_devices.py --map")
        return
    src = args.src if args.src is not None else dev

    if args.print_ctrl:
        print("相机当前参数 (%s):" % dev)
        print_controls(dev)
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

    cap = cv2.VideoCapture(src, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("摄像头打不开: %s" % src)
        print("  用 python3 cam_devices.py --list 看当前插着哪几台")
        return
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_FPS, args.fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    if not args.no_preset:
        apply_camera_preset(dev, preset, verbose=False)
        # 等自动曝光/白平衡收敛：实测约 40 帧（否则头一秒颜色是错的）
        if args.settle > 0:
            t0 = time.time()
            for _ in range(args.settle):
                cap.read()
            print("已丢弃 %d 帧等待自动曝光/白平衡收敛（%.2fs）"
                  % (args.settle, time.time() - t0))

    serve_capture(cap, args.port, args.fps, args.flip, args.quality,
                  title="%s 相机" % args.role)


def serve_capture(cap, port, fps, flip, quality, title="摄像头"):
    """把已经打开的相机跑成网页直播（阻塞到 Ctrl+C）"""
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    except OSError as e:
        print("端口 %d 起不来：%s" % (port, e))
        print("  多半是已经有一个预览/程序占着这个端口了。查一下：")
        print("    ss -ltnp | grep %d" % port)
        print("  换一个端口再试： python3 %s --port %d"
              % (os.path.basename(sys.argv[0] or "webcam.py"), port + 10))
        cap.release()
        return

    t = threading.Thread(target=capture_loop,
                         args=(cap, quality, fps, flip),
                         daemon=True)
    t.start()

    ips = local_ips()
    print("=" * 52)
    print(" %s 直播已启动" % title)
    for ip in ips:
        print("   http://%s:%d" % (ip, port))
    if not ips:
        print("   http://<树莓派IP>:%d" % port)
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
