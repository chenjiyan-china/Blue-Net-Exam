#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""识别画面里的小球颜色

用法
----
看实时（浏览器）:
    python ball_color.py --serve

跑几秒后存一张标注图:
    python ball_color.py --duration 10 --save /tmp/balls.jpg

只打印中心点 HSV（调阈值用）:
    python ball_color.py --probe

参数
----
--src 0          摄像头编号
--width/--height 分辨率（默认 640x480）
--min-area       最小色块面积，默认 300
--detector       v2=先找球再定色（默认）；v1=逐色掩膜（旧）
--votes N        多帧投票，每种颜色攒够 N 票才输出（0=关）
--spread PX      投票的跨帧散布上限
--serve          开网页实时画面 :8080
--duration N     跑 N 秒后退出
--save PATH      保存最佳标注帧
--image PATH     分析单张图片
--out PATH       标注图输出
--profile        相机档位 main/color/qr
--settle N       开相机后丢弃 N 帧等自动曝光/白平衡收敛
"""
import argparse
import math
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import numpy as np

# ---------------- 颜色阈值（OpenCV HSV: H 0-180）----------------
# 小球只有三种颜色：红 / 绿 / 蓝
# （深蓝、浅蓝、黄、黑是**圆台**的颜色，在 detect_scene_v3.py 里，不要混进来）
#
# 区间故意放宽、且首尾相接：
#   现场光偏暖，红球实测能到 H=20~25（看着像橙），窄区间会让它一帧进一帧出，
#   画面就"闪"。小球任务里没有黄色，所以 0~35 全算红，绿从 35 起。
# 实测(640x480, 室内白光): 蓝 H114 / 绿 H56 / 红 H25
COLORS = {
    "red":    {"bgr": (0, 0, 255),
               "ranges": [((0, 110, 60), (35, 255, 255)),
                          ((160, 110, 60), (180, 255, 255))]},
    "green":  {"bgr": (0, 255, 0),
               "ranges": [((35, 55, 50), (90, 255, 255))]},
    "blue":   {"bgr": (255, 0, 0),
               "ranges": [((90, 110, 100), (135, 255, 255))]},
}

# 三个区间的含义（OpenCV 的 H 是 0~180，不是 0~360）：
#
#   颜色   H 范围        S 下限   V 下限   说明
#   ----   -----------   ------   ------   ------------------------------
#   红     0~35 / 160~180  110      60     现场光偏暖，红球实测 H≈24（发橙），
#                                          所以 0~35 全算红（小球任务里没有黄）
#   绿     35~90           55       50     绿球比较暗，S 下限要放低
#   蓝     90~135         110      100     蓝球要够饱和才认得准
#
# 调法：
#   · 认不出某颗球 → 先看 --probe 打印的 HSV，再把对应 H 范围放宽一点
#   · 认错颜色     → 把两个颜色的 H 边界往中间收
#   · 背景被认成球 → 提高 S/V 下限

# 小球任务允许的颜色名（给串口 RSP 用）
BALL_COLORS = ("red", "green", "blue")

MIN_AREA_DEFAULT = 300
STATE = {"jpg": None, "seq": 0}


def build_mask(hsv, ranges):
    """多个 HSV 区间取并集 → 二值掩膜（开运算去噪 + 闭运算补洞）。
    
    参数
    ----
    hsv    : 已经转成 HSV 的整帧
    ranges : [(下限, 上限), ...]
    
    返回
    ----
    0/255 单通道掩膜"""
    m = None
    for lo, hi in ranges:
        t = cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
        m = t if m is None else cv2.bitwise_or(m, t)
    k = np.ones((5, 5), np.uint8)
    return cv2.morphologyEx(cv2.morphologyEx(m, cv2.MORPH_OPEN, k),
                            cv2.MORPH_CLOSE, k)


def detect(frame, min_area):
    """v1：逐色掩膜找球（旧做法）

    返回 [(颜色, x, y, r, 面积, HSV均值), ...]，按 x 从左到右
    """
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    found = []
    for name, cfg in COLORS.items():
        m = build_mask(hsv, cfg["ranges"])
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            continue
        c = max(cnts, key=cv2.contourArea)
        area = cv2.contourArea(c)
        if area < min_area:
            continue
        (x, y), r = cv2.minEnclosingCircle(c)
        if r < 5:
            continue
        # 圆度过滤：球是圆的，背景纸片/桌面斑块不是
        per = cv2.arcLength(c, True)
        if per <= 1:
            continue
        circ = 4 * math.pi * area / (per * per)
        if circ < 0.55:
            continue
        blob = np.zeros(m.shape, np.uint8)
        cv2.drawContours(blob, [c], -1, 255, -1)
        h, s, v, _ = cv2.mean(hsv, mask=blob)
        found.append((name, int(x), int(y), int(r), int(area),
                      (int(h), int(s), int(v))))

    # 去重：小色块落在更大色块的圆内就丢掉（例如蓝球高光被判成"浅蓝"）
    found.sort(key=lambda t: t[4], reverse=True)
    kept = []
    for d in found:
        if any((d[1] - k[1]) ** 2 + (d[2] - k[2]) ** 2 < (k[3] * 0.9) ** 2
               for k in kept):
            continue
        kept.append(d)
    kept.sort(key=lambda t: t[1])
    return kept


def detect_balls_v2(frame, min_area, sat_min=55, val_min=50, circ_min=0.55,
                    with_shapes=False):
    """v2：先按「饱和+够亮」找球，再在球内按色相票数定色

    思路来自 GKS_Competition 的 tasks/_color.py：找球与定色解耦。
    逐色掩膜找球时，球在桌面上的彩色反光会被并进轮廓、把圆度拉低（实测 0.29），
    整颗球被剔掉；只看饱和度时球是紧的整体（圆度 0.74）。

    ⚠️ 性能：颜色掩膜只在**每个球的包围盒**里算（不是整帧算 7 遍）。
    整帧 7 次 inRange 在 Pi 上要 ~300ms，改包围盒后只要几毫秒。

    with_shapes=True 时额外返回 (smask, contours)，供上层判"球/圆台"。

    返回格式与 detect() 一致
    """
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    s_ch = hsv[:, :, 1]
    v_ch = hsv[:, :, 2]

    smask = ((s_ch >= sat_min) & (v_ch >= val_min)).astype(np.uint8) * 255
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    smask = cv2.morphologyEx(smask, cv2.MORPH_OPEN, k)
    smask = cv2.morphologyEx(smask, cv2.MORPH_CLOSE, k)

    cnts, _ = cv2.findContours(smask, cv2.RETR_EXTERNAL,
                               cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        # ⚠ 必须和下面的返回约定一致：with_shapes 时要给三元组，
        #   否则调用方 vision._from_v2 解包会 ValueError（空画面必崩）
        return ([], smask, []) if with_shapes else []

    out = []
    for c in cnts:
        area = cv2.contourArea(c)
        if area < min_area:
            continue
        per = cv2.arcLength(c, True)
        if per <= 1:
            continue
        if 4 * math.pi * area / (per * per) < circ_min:
            continue

        (x, y), r = cv2.minEnclosingCircle(c)
        bx, by, bw, bh = cv2.boundingRect(c)
        roi = hsv[by:by + bh, bx:bx + bw]
        if roi.size == 0:
            continue
        blob = np.zeros((bh, bw), np.uint8)
        cv2.drawContours(blob, [c], -1, 255, -1, offset=(-bx, -by))

        # 只在球的小框里试 7 种颜色
        best, best_hits = None, 0
        for name, cfg in COLORS.items():
            m = None
            for lo, hi in cfg["ranges"]:
                t = cv2.inRange(roi, np.array(lo, np.uint8),
                                np.array(hi, np.uint8))
                m = t if m is None else cv2.bitwise_or(m, t)
            hits = int(cv2.countNonZero(cv2.bitwise_and(m, blob)))
            if hits > best_hits:
                best, best_hits = name, hits

        # 球内彩色像素太少 → 定色不成立，丢掉（宁可漏，不给错色）
        if best is None or best_hits < max(40, area * 0.10):
            continue

        h, s, v, _ = cv2.mean(roi, mask=blob)
        out.append( ((best, int(x), int(y), int(r), int(area),
                      (int(h), int(s), int(v))), c) )

    # 两颗球中心太近 → 疑似同一球裂两块，只留大的
    out.sort(key=lambda t: -t[0][4])
    kept = []
    for det, c in out:
        if any(abs(det[1] - q[0][1]) < 30 and abs(det[2] - q[0][2]) < 30
               for q in kept):
            continue
        kept.append((det, c))
    kept.sort(key=lambda t: t[0][1])
    dets = [k[0] for k in kept]
    if with_shapes:
        return dets, smask, [k[1] for k in kept]
    return dets


def _to_ball_colors(dets):
    """把任何颜色名强制归到红/绿/蓝（小球只有这三种）

    兜底路径（逐色掩膜）会给出 lightblue/darkblue，小球这边一律并回 blue。
    """
    out = []
    for name, x, y, r, area, hsv_mean in dets:
        if name not in BALL_COLORS:
            if name in ("lightblue", "darkblue"):
                name = "blue"
            else:
                continue
        out.append((name, x, y, r, area, hsv_mean))
    return out


def detect_any(frame, min_area, detector="v2", sat_min=55, val_min=50):
    """统一入口：v2 = 先找球再定色；v1 = 逐色掩膜（旧）

    v2 找不到时会用"逐色掩膜+闸门"兜底一次：
    背景本身饱和度很高（木桌/黄地面）时，v2 的 S/V 掩膜会把整幅连成一块，
    什么都找不到；这时逐色掩膜反而能挑出来。

    ⚠️ 小球只有红/绿/蓝 —— 兜底路径也给定小球色板，深蓝/浅蓝一律并回 blue。
    """
    if detector == "v1":
        return detect(frame, min_area)
    dets = detect_balls_v2(frame, min_area, sat_min=sat_min, val_min=val_min)
    if dets:
        return dets
    try:
        from vision import detect_scene
        sc = detect_scene(frame, min_area, want="ball",
                          palette=list(BALL_COLORS))
        return _to_ball_colors([(it["color"], it["cx"], it["cy"], it["r"],
                                it["area"], it["hsv"])
                               for it in sc["items"]])
    except Exception:
        return dets


def _aggregate(lst, spread):
    """多帧投票：把同一个颜色最近几帧的检测合成一个稳定结果。
    
    取每项的中位数（中心、半径、面积），并且要求各帧中心的
    散布不超过 ``spread`` 像素 —— 超过就认为"这几帧不是同一颗球"，
    整组作废（返回 None）。
    
    参数
    ----
    lst    : 同一颜色最近 N 帧的检测元组列表
    spread : 允许的中心散布（像素）
    
    返回
    ----
    合成后的元组，或 None"""
    """多帧投票汇总：cx/cy/r 取中位数，散布超限返回 None（整色作废）"""
    xs = sorted(d[1] for d in lst)
    ys = sorted(d[2] for d in lst)
    rs = sorted(d[3] for d in lst)
    if xs[-1] - xs[0] > spread or ys[-1] - ys[0] > spread:
        return None

    def med(v):
        """取中位数（比平均数抗离群值）。"""
        n = len(v)
        return v[n // 2] if n % 2 else (v[n // 2 - 1] + v[n // 2]) // 2

    big = max(lst, key=lambda d: d[4])
    return (lst[0][0], med(xs), med(ys), med(rs), big[4], big[5])


def annotate(frame, dets):
    """把检测结果画到图上：圆 + 颜色名 + 中心坐标，返回新图（不改原图）。"""
    vis = frame.copy()
    for name, x, y, r, area, hsv_mean in dets:
        col = COLORS.get(name, {}).get("bgr", (255, 255, 255))
        cv2.circle(vis, (x, y), r, col, 3)
        cv2.circle(vis, (x, y), 2, col, -1)
        cv2.putText(vis, "%s" % name, (max(x - 30, 2), max(y - r - 8, 18)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, col, 2)
    return vis


def summary_line(dets):
    """一行文字总结当前帧的检测结果，给终端日志用。"""
    if not dets:
        return "未检测到球"
    return " | ".join("%s(%d,%d) HSV=%s" % (n, x, y, h)
                      for n, x, y, r, a, h in dets)


# ---------------- 网页 ----------------
PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>Ball Colors</title>
<style>body{margin:0;background:#111;color:#ddd;font-family:system-ui}
img{max-width:100vw;max-height:88vh;display:block;margin:auto}
p{text-align:center;font-size:14px;color:#888}</style></head>
<body><img src="/stream"><p>识别中…</p></body></html>"""


class Handler(BaseHTTPRequestHandler):
    """内置的 MJPEG 网页服务：浏览器访问就能看到实时标注画面。
    
    只用于调试（--serve / --live）；比赛运行不依赖它。"""
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/":
            b = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif self.path == "/stream":
            self.send_response(200)
            self.send_header("Content-Type",
                             "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            last = -1
            try:
                while True:
                    with threading.Lock():
                        jpg = STATE["jpg"]
                        seq = STATE["seq"]
                    if jpg is None or seq == last:
                        time.sleep(0.01)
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


def _smooth(stab, dets):
    """把这一帧的检测喂给稳定器，返回稳定的结果（框不再闪）"""
    items = [{"color": d[0], "kind": "ball", "cx": d[1], "cy": d[2],
              "r": d[3], "w": d[3] * 2, "h": d[3] * 2, "area": d[4],
              "conf": 1, "hsv": d[5]} for d in dets]
    out = stab.update(items)
    return [(it["color"], it["cx"], it["cy"], it["r"], it["area"], it["hsv"])
            for it in out]


def main():
    """命令行入口。
    
        python ball_color.py --serve               # 网页实时看 :8093
        python ball_color.py --duration 6 --save a.jpg
        python ball_color.py --image shot.jpg      # 离线看一张图
        python ball_color.py --probe               # 只打印画面中心/左上角的 HSV"""
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=None,
                    help="颜色相机设备（默认按角色 color 自动取）")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--min-area", type=int, default=MIN_AREA_DEFAULT)
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--duration", type=float, default=0)
    ap.add_argument("--save", default=None)
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--image", help="分析单张图片（不打开摄像头）")
    ap.add_argument("--out", help="--image 模式的标注图输出路径")
    ap.add_argument("--profile", default="color", help="相机档位 main/color/qr")
    ap.add_argument("--settle", type=int, default=40,
                    help="开相机后丢弃多少帧等自动曝光/白平衡收敛")
    ap.add_argument("--no-preset", action="store_true", help="不改相机参数")
    ap.add_argument("--detector", choices=["v1", "v2"], default="v2",
                    help="v2=先找球再定色(推荐)；v1=逐色掩膜(旧)")
    ap.add_argument("--sat-min", type=int, default=55, help="v2 找球的饱和度下限")
    ap.add_argument("--val-min", type=int, default=50, help="v2 找球的亮度下限")
    ap.add_argument("--votes", type=int, default=0,
                    help="多帧投票：每种颜色攒够 N 票才输出（0=关）")
    ap.add_argument("--spread", type=int, default=40,
                    help="投票的跨帧散布上限(px)，超过整色作废")
    ap.add_argument("--flip", choices=["none", "h", "v", "hv"], default=None,
                    help="画面翻转（相机倒装用 v；不填按 cameras.json）")
    ap.add_argument("--no-smooth", action="store_true",
                    help="关掉画面稳定（默认开会去抖，框不闪）")
    args = ap.parse_args()

    # ---- 单张图片模式 ----
    if args.image:
        frame = cv2.imread(args.image)
        if frame is None:
            print("读不了图片: %s" % args.image)
            return
        dets = detect_any(frame, args.min_area, args.detector, args.sat_min, args.val_min)
        print("画面 %dx%d  检测器=%s" % (frame.shape[1], frame.shape[0],
                                        args.detector))
        print(summary_line(dets))
        print("\n=== 检测到 %d 个色块 ===" % len(dets))
        for name, x, y, r, area, hsv_mean in dets:
            print("  %-9s 中心=(%3d,%3d) r=%2d 面积=%5d HSV=%s"
                  % (name, x, y, r, area, hsv_mean))
        if args.out:
            cv2.imwrite(args.out, annotate(frame, dets))
            print("标注图: %s" % args.out)
        return

    if args.src is None:
        try:
            from camera_conf import device_for, role_hint
            args.src = device_for("color")
            if args.src is None:
                print(role_hint("color"))
                print("插好相机后先跑一次: python3 cam_devices.py --map")
                return
        except Exception:
            args.src = 0

    cap = cv2.VideoCapture(args.src, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("摄像头打不开: %s" % args.src)
        print("  用 python3 cam_devices.py --list 看当前插着哪几台")
        return
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    # 套相机档位，并等自动曝光/白平衡收敛（实测要 ~40 帧）
    if not args.no_preset:
        try:
            from camera_conf import PROFILES, apply_profile
            dev = args.src if isinstance(args.src, str) else "/dev/video%s" % args.src
            if args.profile in PROFILES:
                apply_profile(dev, PROFILES[args.profile], verbose=False)
        except Exception as e:
            print("套用相机档位失败（继续用当前参数）: %s" % e)

    for _ in range(max(args.settle, 1)):
        cap.read()
        time.sleep(0.01)

    try:
        from camera_conf import flip_frame
    except Exception:
        def flip_frame(f, mode=None):
            return f

    if args.serve:
        threading.Thread(
            target=lambda: ThreadingHTTPServer(("0.0.0.0", args.port),
                                               Handler).serve_forever(),
            daemon=True).start()
        print("实时画面: http://<树莓派IP>:%d" % args.port)

    if args.probe:
        ok, frame = cap.read()
        if ok:
            frame = flip_frame(frame, args.flip)
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
            h, w = frame.shape[:2]
            print("画面尺寸 %dx%d" % (w, h))
            print("中心 HSV:", hsv[h // 2, w // 2])
            print("左上 HSV:", hsv[h // 4, w // 4])
        cap.release()
        return

    deadline = time.time() + (args.duration if args.duration else 1e9)
    best = (0, None, [])
    last_print = 0
    votes = {}
    stable = {}
    try:
        from stabilizer import Stabilizer
        stab = (None if args.no_smooth
                else Stabilizer(min_hits=2, hold=5, alpha=0.45))
    except Exception:
        stab = None
    try:
        while time.time() < deadline:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.02)
                continue
            frame = flip_frame(frame, args.flip)

            raw = detect_any(frame, args.min_area, args.detector, args.sat_min, args.val_min)
            dets = raw
            if args.votes > 0:
                for d in raw:
                    lst = votes.setdefault(d[0], [])
                    lst.append(d)
                    if len(lst) >= args.votes:
                        agg = _aggregate(lst[-args.votes:], args.spread)
                        if agg is not None:
                            stable[d[0]] = agg
                dets = sorted(stable.values(), key=lambda t: t[1])

            if stab is not None:
                dets = _smooth(stab, dets)

            vis = annotate(frame, dets)

            if len(dets) > best[0]:
                best = (len(dets), vis.copy(), dets)

            if time.time() - last_print > 1.0:
                print(summary_line(dets), flush=True)
                last_print = time.time()

            if args.serve:
                ok2, buf = cv2.imencode(".jpg", vis,
                                        [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok2:
                    with threading.Lock():
                        STATE["jpg"] = buf.tobytes()
                        STATE["seq"] += 1
            elif args.duration:
                time.sleep(0.01)

    except KeyboardInterrupt:
        pass
    finally:
        cap.release()

    print("\n=== 最终结果（最多 %d 个）===" % best[0])
    for name, x, y, r, area, hsv_mean in best[2]:
        print("  %-8s 中心=(%3d,%3d) r=%2d 面积=%4d  HSV=%s"
              % (name, x, y, r, area, hsv_mean))
    if not best[2]:
        print("  没检测到球：检查光照 / --min-area 调小 / 颜色阈值")

    if args.save and best[1] is not None:
        cv2.imwrite(args.save, best[1])
        print("标注图已保存: %s" % args.save)


if __name__ == "__main__":
    main()
