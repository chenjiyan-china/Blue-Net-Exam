#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""带识别的实时网页预览（自己一套，不依赖别人的 webcam.py）

浏览器打开 http://<树莓派IP>:8080 就能看到实时画面，
画面上直接标着三个区号 / 二维码结果。

用法
----
    python -m pi_vision.tools.web_preview                 # 安置区，:8080
    python -m pi_vision.tools.web_preview --mode qr       # 二维码，:8081
    python -m pi_vision.tools.web_preview --image shots/xxx.jpg   # 没相机时播一张图
    python -m pi_vision.tools.web_preview --every 2       # 每 2 帧识别一次，省 CPU

参数
----
--mode     zone=安置区（默认），qr=二维码
--image    用一张图代替相机，循环播（演示/自测用）
--port     端口，默认 zone 8080、qr 8081
--device   相机设备，默认取 config 里的 CAM_TASK / CAM_QR
--every    每几帧识别一次，1=每帧
--width / --height / --fps   采集参数

接口
----
    /          网页
    /stream    MJPEG 流
    /snap      单张 JPEG（可直接存图）
    /status    JSON：帧率、识别耗时、上一次结果
"""
import argparse
import json
import pathlib
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2

from .. import config, qr, zone

# ---------------------------------------------------------------- 状态
LOCK = threading.Lock()
STATE = {"jpg": None, "seq": 0, "fps": 0.0, "note": "", "ms": 0.0,
         "result": None, "size": (0, 0), "code": None}

# 识别到的三位码写到这里，队友直接读文件就行
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
QR_FILE = os.path.join(_ROOT, "out", "qr_result.json")


# ---------------------------------------------------------------- 相机包装
class ImageCap:
    """把一张图片当成相机，用来在没有相机时演示。"""

    def __init__(self, path, fps=8):
        self.img = cv2.imread(path)
        if self.img is None:
            raise SystemExit("读不到图片: " + path)
        self.dt = 1.0 / max(1, fps)

    def read(self):
        time.sleep(self.dt)
        return True, self.img.copy()

    def release(self):
        pass


def _flip(frame, mode):
    if mode == "h":
        return cv2.flip(frame, 1)
    if mode == "v":
        return cv2.flip(frame, 0)
    if mode == "hv":
        return cv2.flip(frame, -1)
    return frame


_CJK_PATHS = (
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
)
_LATIN_PATHS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/opentype/urw-base35/NimbusSans-Regular.otf",
)
_FONT_CACHE = {}


def _load_font(paths, size):
    """按 (路径, 字号) 缓存字体对象，别每帧都去读文件。"""
    for p in paths:
        key = (p, size)
        if key in _FONT_CACHE:
            return _FONT_CACHE[key]
        if not pathlib.Path(p).exists():
            continue
        try:
            from PIL import ImageFont
            f = ImageFont.truetype(p, size)
            _FONT_CACHE[key] = f
            return f
        except Exception:
            continue
    return None


def _is_cjk(ch):
    """是不是中日韩字符（这些才需要中文字体）。"""
    o = ord(ch)
    return (0x3000 <= o <= 0x9FFF) or (0xFF00 <= o <= 0xFFEF)


def put_text(img, text, xy, color=(255, 255, 0), size=22):
    """在图上写一行字，中英文都能显示。

    cv2.putText 只认 ASCII，中文直接变问号；PIL 的中文字体又没有英文
    字形（Droid Sans Fallback 就是这样）。所以按字符切段：
    中文用中文字体、其它用拉丁字体，x 一路推进去。

    color 是 BGR，和 cv2 一致。
    """
    cjk_font = _load_font(_CJK_PATHS, size)
    lat_font = _load_font(_LATIN_PATHS, size) or cjk_font
    if cjk_font is None and lat_font is None:      # 什么字体都没有，退回 cv2
        cv2.putText(img, text, (xy[0], xy[1] + size),
                    cv2.FONT_HERSHEY_SIMPLEX, size / 34.0, color, 2)
        return img

    from PIL import Image, ImageDraw
    import numpy as np
    pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil)

    x, y = xy
    buf, cur = "", None
    runs = []
    for ch in text:
        want = cjk_font if _is_cjk(ch) else lat_font
        if cur is None or want is cur:
            buf += ch
            cur = want
        else:
            runs.append((buf, cur))
            buf, cur = ch, want
    if buf:
        runs.append((buf, cur))

    fill = (color[2], color[1], color[0])
    for piece, font in runs:
        if font is None:
            continue
        draw.text((x, y), piece, font=font, fill=fill)
        try:
            x += draw.textlength(piece, font=font)
        except Exception:
            x += size * 0.6 * len(piece)

    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


def annotate_zone(frame, stab=None):
    """跑一次安置区识别，返回 (画好框的图, 文字说明, 耗时ms, 原始结果)。

    传了 stab 就先过一遍多帧稳定，结果不会一帧一变。
    """
    t0 = time.time()
    small, _ = _to_width(frame, config.PROCESS_WIDTH)
    res = zone.detect(small, config.__dict__)
    if stab is not None:
        res = stab.feed(res)
    ms = (time.time() - t0) * 1000.0

    k = frame.shape[1] / float(config.PROCESS_WIDTH)
    vis = frame.copy()
    for z in res["zones"]:
        cx, cy, r = int(z["cx"] * k), int(z["cy"] * k), int(z["r"] * k)
        # 有球画绿色，空圈画橙色（灰色在黑白环上根本看不见）
        color = (0, 220, 0) if z["has_ball"] else (0, 165, 255)
        cv2.circle(vis, (cx, cy), r, color, 2)
        cv2.putText(vis, "%d:%s" % (z["id"] or 0, z["name"] or "?"),
                    (cx - 40, cy - r - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2)

    if res["zones"]:
        note = "  ".join("%d:%s" % (z["id"] or 0, z["name"] or "?")
                         for z in res["zones"])
        if res.get("partial"):
            note = "只看到 %d 个环  " % len(res["zones"]) + note
    else:
        note = res["reason"]
    return vis, note, ms, res


def annotate_judge(frame, target, carry=None):
    """按 judge_here 的规则判：这一帧里正前方是不是目标色的球。

    把所有候选球都画出来（细灰圈），选中的画粗圈 + 十字，
    这样一眼能看出"为什么判 YES / NO"。
    """
    t0 = time.time()
    small, k = _to_width(frame, config.PROCESS_WIDTH)
    cfg = config.__dict__
    yes, info = zone.judge_here(small, cfg, target, carry_color=carry)
    ms = (time.time() - t0) * 1000.0

    vis = frame.copy()

    # 所有候选：细灰圈，看得到"有几个球"
    try:
        for _area, cx, cy, r, shp in zone._ball_candidates(small, target, cfg):
            col = (140, 140, 140) if shp >= 0.45 else (80, 80, 200)
            cv2.circle(vis, (int(cx * k), int(cy * k)), int(r * k), col, 1)
    except Exception:
        pass

    # 选中的那个：粗圈 + 十字
    if info.get("cx") is not None:
        cx, cy = int(info["cx"] * k), int(info["cy"] * k)
        r = int(info.get("r", 20) * k)
        col = (0, 220, 0) if yes else (60, 60, 255)
        cv2.circle(vis, (cx, cy), r, col, 3)
        cv2.line(vis, (cx - 14, cy), (cx + 14, cy), col, 2)
        cv2.line(vis, (cx, cy - 14), (cx, cy + 14), col, 2)

    note = "判 %s  [%s%s]  %s" % (
        "YES" if yes else "NO", target,
        ("/手里:" + carry) if carry else "",
        info.get("reason", ""))
    off = info.get("off")
    if off is not None:
        note += "  偏 %.0f%%" % (off * 100)
    return vis, note, ms, {"yes": yes, "info": info}


QR_TO_COLOR = {"1": "red", "2": "blue", "3": "black"}
QR_MAX_AGE = 600        # 二维码结果超过 10 分钟就不认了


def load_qr_target():
    """从 qr_result.json 里读第三位（安置区），换成颜色。

    二维码扫一次就写进这个文件，安置区这边直接读，不用再传参。
    还没扫到就返回 None。
    """
    try:
        with open(QR_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if time.time() - d.get("ts", 0) > QR_MAX_AGE:   # 太老的不认
            return None
        return QR_TO_COLOR.get(d["detail"][2])
    except Exception:
        return None


def annotate_target(frame, target):
    """只找指定颜色的球：找到画绿圈，找不到就说不在视野里。"""
    t0 = time.time()
    small, k = _to_width(frame, config.PROCESS_WIDTH)
    r = zone.find_target(small, config.__dict__, target)
    ms = (time.time() - t0) * 1000.0

    vis = frame.copy()
    if r is None:
        return vis, "目标 %s 不在视野里" % target, ms, None

    cx, cy, rr = int(r["cx"] * k), int(r["cy"] * k), int(r["r"] * k)
    cv2.circle(vis, (cx, cy), rr, (0, 220, 0), 3)
    cv2.putText(vis, "%s %.0f%%" % (target, r["conf"]),
                (max(0, cx - 50), max(20, cy - rr - 10)),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 220, 0), 2)
    note = "目标 %s 在 (%d,%d)  %s" % (target, r["cx"], r["cy"], r["src"])
    return vis, note, ms, r


def annotate_qr(frame, reader):
    """跑一次二维码识别，返回 (图, 文字说明, 耗时ms, 结果)。

    reader 会记住上一帧码的位置，第二帧起只在那一小块里解，快很多。
    """
    t0 = time.time()
    code, detail, info = reader.read(frame)
    ms = (time.time() - t0) * 1000.0

    vis = frame.copy()
    text = "+".join(detail) if detail else "MISS"
    return vis, text, ms, detail


def _to_width(img, width):
    h, w = img.shape[:2]
    if w == width:
        return img, 1.0
    k = width / float(w)
    return cv2.resize(img, (width, int(h * k)), interpolation=cv2.INTER_AREA), k


def _save_qr(detail):
    """把识别结果写成 json，队友读这个文件就能拿到。"""
    try:
        os.makedirs(os.path.dirname(QR_FILE), exist_ok=True)
        code = "+".join(detail)
        with open(QR_FILE, "w", encoding="utf-8") as f:
            json.dump({"code": code, "detail": list(detail),
                       "ts": time.time(),
                       "time": time.strftime("%H:%M:%S")}, f, ensure_ascii=False)
        with LOCK:
            STATE["code"] = code
    except Exception:
        pass


# ---------------------------------------------------------------- 采集线程
def stream_loop(cap, mode, every, fps, flip, quality, target=None,
                target_qr=False, carry=None):
    reader = qr.Reader(budget_ms=700, votes=config.QR["votes"],
                       window=config.QR["window"])
    stab = zone.Stabilizer(need=3, hold_s=1.5)
    n = 0
    prev = time.time()
    note, ms, res = "", 0.0, None
    last_qr = None          # 投票成功后会清历史，这里记住最后一次结果

    while True:
        ok, frame = cap.read()
        if not ok:
            time.sleep(0.02)
            continue

        frame = _flip(frame, flip)
        n += 1

        # 识别比推流慢，可以隔几帧做一次，框会稍微滞后
        if n % max(1, every) == 0:
            try:
                if mode == "raw":
                    vis, note, ms, res = frame, "", 0.0, None
                elif mode == "zone" and target_qr:
                    tgt = load_qr_target()
                    if tgt is None:
                        vis, note, ms, res = frame.copy(), "还没扫到二维码", 0.0, None
                    else:
                        vis, note, ms, res = annotate_target(frame, tgt)
                        note = "[二维码给的] " + note
                elif mode == "judge":
                    tgt = load_qr_target() if target_qr else target
                    if tgt is None:
                        vis, note, ms, res = frame.copy(), "还没扫到二维码（或没给 --target）", 0.0, None
                    else:
                        vis, note, ms, res = annotate_judge(frame, tgt, carry)
                elif mode == "zone" and target:
                    vis, note, ms, res = annotate_target(frame, target)
                elif mode == "zone":
                    vis, note, ms, res = annotate_zone(frame, stab)
                else:
                    vis, note, ms, res = annotate_qr(frame, reader)
                    if res is not None:
                        last_qr = res
                        _save_qr(res)
                    elif last_qr is not None:
                        note = "+".join(last_qr) + "（保持）"
            except Exception as e:            # 识别崩了也不能中断直播
                vis, note, ms, res = frame, "识别异常: %s" % e, 0.0, None

            vis = put_text(vis, note, (14, 76), (255, 255, 0), 22)
            vis = put_text(vis, "%.0f ms" % ms, (14, 108), (200, 200, 200), 18)
        else:
            vis = frame

        ok2, buf = cv2.imencode(".jpg", vis, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok2:
            continue

        now = time.time()
        dt = max(now - prev, 1e-6)
        prev = now
        with LOCK:
            STATE["jpg"] = buf.tobytes()
            STATE["seq"] += 1
            STATE["fps"] = 0.9 * STATE["fps"] + 0.1 * (1.0 / dt)
            STATE["note"] = note
            STATE["ms"] = ms
            STATE["result"] = res
            STATE["size"] = vis.shape[:2][::-1]

        time.sleep(max(1.0 / fps - (time.time() - now), 0))


# ---------------------------------------------------------------- 网页
PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
 body{{margin:0;background:#111;color:#ddd;font-family:system-ui,sans-serif;
      display:flex;flex-direction:column;align-items:center}}
 h1{{font-size:16px;font-weight:500;margin:12px 0 8px}}
 img{{max-width:100vw;max-height:78vh;background:#000;border-radius:6px}}
 .bar{{font-size:13px;color:#888;margin:10px}}
 a{{color:#4ea1ff;text-decoration:none;margin:0 8px}}
</style></head>
<body>
 <h1>{title}</h1>
 <img src="/stream">
 <div class="bar"><a href="/snap">截图</a><a href="/status">状态</a>
 <span id="s"></span></div>
<script>
setInterval(async () => {{
  const r = await fetch('/status'); const j = await r.json();
  document.getElementById('s').textContent =
    j.fps.toFixed(1) + ' fps | ' + j.ms.toFixed(0) + ' ms | ' + j.note;
}}, 1000);
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    title = "实时预览"

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/":
            body = PAGE.format(title=self.title).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == "/status":
            with LOCK:
                body = json.dumps({
                    "fps": STATE["fps"], "ms": STATE["ms"],
                    "note": STATE["note"], "seq": STATE["seq"],
                    "size": STATE["size"],
                }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == "/qr":
            with LOCK:
                code = STATE["code"]
            if not code:
                self.send_error(404, "no qr yet")
                return
            body = code.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == "/snap":
            with LOCK:
                jpg = STATE["jpg"]
            if jpg is None:
                self.send_error(503, "no frame yet")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.end_headers()
            self.wfile.write(jpg)
            return

        if self.path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type",
                             "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            last = -1
            while True:
                with LOCK:
                    jpg, seq = STATE["jpg"], STATE["seq"]
                if jpg is None or seq == last:
                    time.sleep(0.02)
                    continue
                last = seq
                try:
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n"
                                     b"Content-Length: " + str(len(jpg)).encode()
                                     + b"\r\n\r\n" + jpg + b"\r\n")
                except Exception:
                    return
            return

        self.send_error(404)


def local_ips():
    import socket
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    return ips


# ---------------------------------------------------------------- 入口
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("zone", "judge", "qr", "raw"), default="zone",
                    help="raw = 只推流不识别（当别人的摄像头用）")
    ap.add_argument("--stream", help="读别人的直播流，比如 http://127.0.0.1:8081/stream")
    ap.add_argument("--carry", choices=("red", "blue", "black", "green",
                                        "yellow", "lightblue", "darkblue"),
                    help="机械臂手里拿着的颜色（二维码第二位 B），撞色时用")
    ap.add_argument("--target", choices=("red", "blue", "black"),
                    help="只找这个颜色的球（二维码给的目标区颜色）")
    ap.add_argument("--target-qr", action="store_true",
                    help="目标色从二维码结果里读（out/qr_result.json）")
    ap.add_argument("--image", help="用一张图代替相机")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--device", default=None)
    ap.add_argument("--every", type=int, default=1)
    ap.add_argument("--width", type=int, default=None)
    ap.add_argument("--height", type=int, default=None)
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--quality", type=int, default=75)
    ap.add_argument("--flip", choices=("h", "v", "hv"), default=None)
    args = ap.parse_args()

    cam_cfg = config.CAM_QR if args.mode == "qr" else config.CAM_TASK
    port = args.port or (8081 if args.mode == "qr" else 8080)

    if args.stream:
        # 读队友推出来的画面，自己不占相机
        cap = cv2.VideoCapture(args.stream)
        if not cap.isOpened():
            raise SystemExit("读不到这个流: " + args.stream)
        dev = args.stream
    elif args.image:
        cap = ImageCap(args.image)
        dev = "图片 " + args.image
    else:
        from ..camera import Camera
        cfg = dict(cam_cfg)
        if args.device:
            cfg["device"] = args.device
        if args.width:
            cfg["width"] = args.width
        if args.height:
            cfg["height"] = args.height
        cam = Camera(cfg, args.mode)
        cap = cam
        dev = str(cfg["device"])

    Handler.title = {"zone": "安置区识别", "judge": "安置区判定",
                     "qr": "二维码识别"}.get(args.mode, "原始画面")
    t = threading.Thread(target=stream_loop,
                         args=(cap, args.mode, args.every, args.fps,
                               args.flip, args.quality, args.target,
                               args.target_qr, args.carry), daemon=True)
    t.start()

    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("=" * 50)
    print(" %s 已启动   设备: %s" % (Handler.title, dev))
    for ip in local_ips():
        print("   http://%s:%d" % (ip, port))
    print(" Ctrl+C 退出")
    print("=" * 50)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
        cap.release()


if __name__ == "__main__":
    main()
