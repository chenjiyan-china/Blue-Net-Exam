#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""双相机**硬件**联调：两台相机同时跑，测带宽/帧率/互不干扰

⚠️ 这不是比赛流程！
   比赛是**先扫码、再认球**（扫完就把扫码相机关掉），见 `mission_test.py`。
   本脚本只在"怀疑两台相机抢带宽/抢 USB"时用来做压力验证。

用途
----
确认两台相机能**同时**工作、互不干扰，并给出各自的采集/识别速度：
  · 颜色相机 → 找色球（ball_color.detect_any）
  · 扫码相机 → 解二维码（qr.auto.decode_frame）

⚠️ 两台相机各用一个**读帧线程**（和 camera_lease 同一个思路）：
   单线程顺序 read 会被相机节拍卡住（15fps 的两台各读一次 → 最多 7.5fps），
   线程化之后每台都能满帧率取流，识别只处理"最新一帧"。

用法
----
    python3 dual_test.py                  # 跑 15 秒
    python3 dual_test.py --duration 30
    python3 dual_test.py --no-recog       # 只测取流
"""
import argparse
import threading
import time

import cv2

import camera_conf as cc
from ball_color import detect_any
from qr.auto import decode_frame

COLOR_SIZE = (640, 480)
QR_SIZE = (1280, 720)


class Reader(threading.Thread):
    """后台读帧，只保留最新一帧"""

    def __init__(self, cap, name):
        super().__init__(daemon=True, name="read-%s" % name)
        self.cap = cap
        self.name2 = name
        self.lock = threading.Lock()
        self.frame = None
        self.seq = 0
        self.n = 0
        self.running = True

    def run(self):
        while self.running:
            ok, f = self.cap.read()
            if ok:
                with self.lock:
                    self.frame = f
                    self.seq += 1
                    self.n += 1
            else:
                time.sleep(0.01)

    def latest(self):
        with self.lock:
            return self.seq, self.frame

    def stop(self):
        self.running = False
        self.join(timeout=1.0)


def open_cam(role, size, profile):
    dev = cc.device_for(role)
    if dev is None:
        print("  ✗ %-6s %s" % (role, cc.role_hint(role)))
        return None
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("  ✗ %-6s %s 打不开" % (role, dev))
        return None
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    cc.apply_profile(dev, profile, verbose=False)
    for _ in range(40):
        cap.read()
    print("  ✓ %-6s %-14s %dx%d" % (role, dev, size[0], size[1]))
    return cap


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration", type=float, default=15)
    ap.add_argument("--no-recog", action="store_true", help="只测取流")
    ap.add_argument("--qr-every", type=float, default=0.5)
    args = ap.parse_args()

    print("打开两台相机：")
    from webcam import PROFILES
    from qr.scan import QR_PROFILE
    cap_c = open_cam("color", COLOR_SIZE, PROFILES["color"])
    cap_q = open_cam("qr", QR_SIZE, QR_PROFILE)
    if cap_c is None or cap_q is None:
        print("\n至少一台打不开，检查 cam_device.py --check")
        return 1

    rc = Reader(cap_c, "color")
    rq = Reader(cap_q, "qr")
    rc.start()
    rq.start()

    t0 = time.time()
    n_det = n_qr = 0
    last_qr = 0.0
    last_seq_c = last_seq_q = -1
    balls = []
    code = None
    last_report = t0

    print("\n开始联调（Ctrl+C 结束）…\n")
    try:
        while time.time() - t0 < args.duration:
            if not args.no_recog:
                seq, f = rc.latest()
                if f is not None and seq != last_seq_c:
                    last_seq_c = seq
                    balls = detect_any(f, 300, "v2")
                    n_det += 1

                seq, f = rq.latest()
                if (f is not None and seq != last_seq_q
                        and time.time() - last_qr >= args.qr_every):
                    last_seq_q = seq
                    last_qr = time.time()
                    c, info = decode_frame(f, max_ms=200)
                    n_qr += 1
                    if c:
                        code = c
                        print("  [扫码] 解出 %s（%s, %.0fms）"
                              % (c, info["stage"], info["ms"]))

            now = time.time()
            if now - last_report >= 3.0:
                dt = now - t0
                print("  %5.1fs  采集 颜色 %5.1f / 扫码 %5.1f fps  "
                      "识别 颜色 %4.1f / 扫码 %4.1f fps  球=%s  码=%s"
                      % (dt, rc.n / dt, rq.n / dt, n_det / dt, n_qr / dt,
                         ",".join(b[0] for b in balls) or "-", code or "-"))
                last_report = now

            time.sleep(0.005)
    except KeyboardInterrupt:
        pass

    dt = max(time.time() - t0, 1e-6)
    rc.stop()
    rq.stop()
    cap_c.release()
    cap_q.release()

    print("\n=== 结果 ===")
    print("  采集：颜色 %.1f fps / 扫码 %.1f fps"
          % (rc.n / dt, rq.n / dt))
    print("  识别：颜色 %.1f 次/秒 / 扫码 %.1f 次/秒"
          % (n_det / dt, n_qr / dt))
    if balls:
        print("  最后识别到: %s" % ", ".join(
            "%s(%d,%d)" % (b[0], b[1], b[2]) for b in balls))
    print("  二维码: %s" % (code or "没解出"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
