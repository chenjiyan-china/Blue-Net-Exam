#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在队友的实时画面上，看我安置区的代码认没认出小球。

它干的事：
    读队友推出来的画面 → 跑我的 judge_here() → 把结果画在画面上 → 网页上看

用法
----
    # 读队友的流（8080 是颜色相机）
    python -m pi_vision.tools.zone_live_check --stream http://127.0.0.1:8080/stream

    # 指定目标颜色（二维码第三位 C）
    python -m pi_vision.tools.zone_live_check --stream http://127.0.0.1:8080/stream --target blue

    # 模拟"手里也拿着蓝球"，看会不会选错
    ... --target blue --carry blue

    # 读二维码结果里的 C（先扫过码才有）
    ... --target-qr

然后浏览器打开  http://树莓派IP:8093
"""
import argparse
import json
import pathlib
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

try:
    from .. import config, zone
except ImportError:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
    from pi_vision import config, zone

LOCK = threading.Lock()
STATE = {"jpg": b"", "note": "", "yes": None, "ms": 0.0, "seq": 0}

QR_FILE = pathlib.Path(__file__).resolve().parents[2] / "out" / "qr_result.json"
QR_MAP = {"1": "red", "2": "blue", "3": "black"}


# ---------------------------------------------------------------- 写字
_FONTS = {}


def _font(paths, size):
    for p in paths:
        key = (p, size)
        if key in _FONTS:
            return _FONTS[key]
        if not pathlib.Path(p).exists():
            continue
        try:
            from PIL import ImageFont
            f = ImageFont.truetype(p, size)
            _FONTS[key] = f
            return f
        except Exception:
            continue
    return None


CJK = ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
       "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc")
LAT = ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",)


def put_text(img, text, xy, color=(255, 255, 0), size=22):
    """中英文都能显示。cv2.putText 只认英文，中文会变问号。"""
    cjk = _font(CJK, size)
    lat = _font(LAT, size) or cjk
    if cjk is None and lat is None:
        cv2.putText(img, text, (xy[0], xy[1] + size),
                    cv2.FONT_HERSHEY_SIMPLEX, size / 34.0, color, 2)
        return img

    from PIL import Image, ImageDraw
    pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil)

    # 按"中文 / 非中文"切段，各用各的字体
    runs, buf, cur = [], "", None
    for ch in text:
        o = ord(ch)
        want = cjk if (0x3000 <= o <= 0x9FFF) else lat
        if cur is None or want is cur:
            buf += ch
        else:
            runs.append((buf, cur))
            buf = ch
        cur = want
    if buf:
        runs.append((buf, cur))

    x, y = xy
    for piece, f in runs:
        if f is None:
            continue
        draw.text((x, y), piece, font=f, fill=(color[2], color[1], color[0]))
        try:
            x += draw.textlength(piece, font=f)
        except Exception:
            x += size * 0.6 * len(piece)

    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


# ---------------------------------------------------------------- 识别
def load_qr_color():
    """从二维码结果里读第三位 C，换成颜色。"""
    try:
        d = json.loads(QR_FILE.read_text(encoding="utf-8"))
        if time.time() - d.get("ts", 0) > 600:      # 10 分钟前的不要
            return None
        return QR_MAP.get(d["detail"][2])
    except Exception:
        return None


def judge_frame(frame, color, carry):
    """跑一次判定，返回 (画好的图, 说明, 耗时)。"""
    t0 = time.time()
    small = frame
    cfg = config.__dict__

    yes, info = zone.judge_here(small, cfg, color, carry_color=carry)
    ms = (time.time() - t0) * 1000.0

    vis = frame.copy()

    # 所有候选球：细灰圈（看清画面里有几个）
    try:
        for _a, cx, cy, r, shp in zone._ball_candidates(small, color, cfg):
            col = (140, 140, 140) if shp >= 0.45 else (80, 80, 200)
            cv2.circle(vis, (int(cx), int(cy)), int(r), col, 1)
    except Exception:
        pass

    # 选中的那个：粗圈 + 十字
    if info.get("cx") is not None:
        cx, cy = int(info["cx"]), int(info["cy"])
        r = int(info.get("r", 20))
        col = (0, 220, 0) if yes else (60, 60, 255)
        cv2.circle(vis, (cx, cy), r, col, 3)
        cv2.line(vis, (cx - 14, cy), (cx + 14, cy), col, 2)
        cv2.line(vis, (cx, cy - 14), (cx, cy + 14), col, 2)

    note = "判 %s  [%s%s]  %s" % (
        "YES" if yes else "NO ", color,
        ("/手里:" + carry) if carry else "",
        info.get("reason", ""))
    if info.get("off") is not None:
        note += "  偏 %.0f%%" % (info["off"] * 100)
    return vis, note, ms, yes


# ---------------------------------------------------------------- 循环 + 网页
def loop(cap, color, carry, fps, show_text=False):
    while True:
        ok, frame = cap.read()
        if not ok:
            time.sleep(0.02)
            continue

        try:
            vis, note, ms, yes = judge_frame(frame, color, carry)
        except Exception as e:
            vis, note, ms, yes = frame, "识别异常: %s" % e, 0.0, None

        if show_text:
            print(note, flush=True)

        vis = put_text(vis, note, (12, 12), (255, 255, 0), 20)
        vis = put_text(vis, "%d ms" % ms, (12, 42), (200, 200, 200), 16)

        ok2, buf = cv2.imencode(".jpg", vis, [cv2.IMWRITE_JPEG_QUALITY, 78])
        if not ok2:
            continue
        with LOCK:
            STATE["jpg"] = buf.tobytes()
            STATE["note"] = note
            STATE["yes"] = yes
            STATE["ms"] = ms
            STATE["seq"] += 1

        time.sleep(max(1.0 / fps - 0.01, 0))


PAGE = b"""<!doctype html><meta charset=utf-8><title>zone check</title>
<body style="margin:0;background:#111;text-align:center">
<img src="/stream" style="max-width:100%">
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type",
                             "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            last = -1
            while True:
                with LOCK:
                    jpg, seq = STATE["jpg"], STATE["seq"]
                if not jpg or seq == last:
                    time.sleep(0.02)
                    continue
                last = seq
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n")
                self.wfile.write(jpg + b"\r\n")
        elif self.path == "/status":
            with LOCK:
                body = json.dumps({"yes": STATE["yes"], "note": STATE["note"],
                                   "ms": round(STATE["ms"], 1),
                                   "seq": STATE["seq"]},
                                  ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/snap":
            with LOCK:
                jpg = STATE["jpg"]
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.end_headers()
            self.wfile.write(jpg)
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(PAGE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stream", help="队友的流，如 http://127.0.0.1:8080/stream")
    ap.add_argument("--device", default="/dev/video2")
    ap.add_argument("--target", choices=("red", "blue", "black"))
    ap.add_argument("--target-qr", action="store_true", help="用二维码第三位 C")
    ap.add_argument("--carry", choices=("red", "blue", "black", "green", "yellow",
                                        "lightblue", "darkblue"),
                    help="手里拿着的颜色（B），撞色时用")
    ap.add_argument("--port", type=int, default=8093)
    ap.add_argument("--fps", type=float, default=10)
    ap.add_argument("--print", dest="show_text", action="store_true",
                    help="不开浏览器，判定结果直接打终端")
    args = ap.parse_args()

    color = args.target
    if args.target_qr:
        color = load_qr_color() or color
    if color is None:
        color = "blue"
        print("没指定 --target，也没扫过码，先用 blue 试")

    cap = (cv2.VideoCapture(args.stream) if args.stream
           else cv2.VideoCapture(args.device, cv2.CAP_V4L2))
    if not cap.isOpened():
        raise SystemExit("打不开: %s" % (args.stream or args.device))

    threading.Thread(target=loop, args=(cap, color, args.carry, args.fps,
                                        args.show_text), daemon=True).start()

    print("=" * 52)
    print(" 目标颜色: %s   手里: %s" % (color, args.carry or "无"))
    print(" 打开 http://树莓派IP:%d" % args.port)
    print(" Ctrl+C 退出")
    print("=" * 52)

    srv = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        cap.release()


if __name__ == "__main__":
    main()
