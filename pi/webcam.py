#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""摄像头网页直播（MJPEG）

在树莓派上跑，然后在电脑/手机浏览器打开网址就能看实时画面。

用法:
    python webcam.py
    python webcam.py --width 640 --height 480 --fps 15
    python webcam.py --src 1 --port 8081
    python webcam.py --flip h            # 画面左右镜像
    python webcam.py --flip v            # 上下翻转（相机装反时用）

打开:
    http://<树莓派IP>:8080

页面里的 /snap 是单张截图，方便用脚本抓帧。
"""
import argparse
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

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

        # 控制采集节奏（不影响网络发送）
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
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--quality", type=int, default=75)
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--flip", choices=["h", "v", "hv"], default=None)
    args = ap.parse_args()

    cap = cv2.VideoCapture(args.src, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("摄像头打不开: src=%d" % args.src)
        return
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_FPS, args.fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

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
