#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""排爆桶识别（黑色圆筒）

实物：外径 62.5mm、内径 53.8mm、高 50.1mm，纯黑圆筒，立在浅色地面上。

思路
----
黑色靠"暗 + 不彩"判定（V 低、S 低），不靠色相 —— 色相在暗部毫无意义。
然后按"像不像一个立着的圆筒"筛：

    面积    别太小（远处噪点）也别太大（整片阴影）
    圆度    4πA/P²；正视是圆、斜视是椭圆，取 0.45 的门槛
    长宽比  圆筒侧视接近 1:1，太扁太细都不是
    填充率  轮廓内像素占外接框的比例，空洞太多说明是导线/支架

返回按"可信度"排序，取第一个即可。

用法
----
    python3 bucket.py 图片.jpg          # 单张测试，打印结果
    python3 bucket.py 图片.jpg --save out.jpg
    from bucket import detect_bucket
    cands = detect_bucket(frame)       # [(cx, cy, r, area, conf)]
"""
import argparse
import math

import cv2
import numpy as np

# 实物尺寸（mm），给"尺寸合理性"用
BUCKET_OD = 62.5
BUCKET_ID = 53.8
BUCKET_H = 50.1

# 黑色判定
# ⚠️ 只按亮度判：极暗的像素在 HSV 里 S 反而会是 255（实测桶身 S=251、V=6），
#    用"饱和度低"去筛黑会把真正的黑板/黑桶全筛掉。
DARK_V_MAX = 75      # 亮度上限
DARK_S_MAX = 255     # 饱和度不再限制（保留参数以便现场临时收紧）
# 形态学
OPEN_K = 5
CLOSE_K = 9

# 合理性闸门
MIN_AREA_PX = 700          # 小于这个不可能是桶（除非极远）
MAX_AREA_FRAC = 0.30       # 占全图超过 30% 的一律当阴影
CIRC_MIN = 0.45
ASP_MIN, ASP_MAX = 0.45, 2.20
FILL_MIN = 0.45

# 这几个数字分别挡住什么（都是实测调出来的）：
#
#   参数           挡掉的东西
#   ------------   ----------------------------------------------------
#   MIN_AREA_PX    远处的噪点、反光小点
#   MAX_AREA_FRAC  整片阴影、黑桌面（大于画面 30% 一律不要）
#   CIRC_MIN       电线、长条形阴影（圆度 = 4πA/P²，圆是 1）
#   ASP_MIN/MAX    太扁或太长的东西（长宽比）
#   FILL_MIN       空心框（轮廓面积 / 外接矩形面积，实心圆约 0.78）


def dark_mask(hsv):
    """暗且不彩 → 黑色物体"""
    v = hsv[:, :, 2]
    s = hsv[:, :, 1]
    m = ((v <= DARK_V_MAX) & (s <= DARK_S_MAX)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN,
                         cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                   (OPEN_K, OPEN_K)))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE,
                         cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                   (CLOSE_K, CLOSE_K)))
    return m


def _score(area, circ, asp, fill, frame_area):
    """0~100 的可信度：越像"立着的圆筒"越高"""
    s = 0.0
    s += 40.0 * min(circ, 1.0)                     # 越圆越像
    s += 25.0 * min(fill / 0.85, 1.0)              # 填充饱满
    s += 20.0 * (1.0 - abs(asp - 1.0))             # 接近正方形/圆
    frac = area / float(frame_area)
    if 0.004 <= frac <= 0.12:                      # 合理的"占比"
        s += 15.0
    return max(0.0, min(100.0, s))


def detect_bucket(frame, v_max=None, s_max=None, debug=False):
    """返回 [dict(cx,cy,r,w,h,area,conf)]，按可信度从高到低

    w/h 是外接矩形，画"框"要用；r 是外接圆半径，给距离估计用。
    """
    if frame is None:
        return []
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    if v_max is not None or s_max is not None:
        v = hsv[:, :, 2]
        s = hsv[:, :, 1]
        m = ((v <= (v_max or DARK_V_MAX))
             & (s <= (s_max or DARK_S_MAX))).astype(np.uint8) * 255
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN,
                             cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                       (OPEN_K, OPEN_K)))
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE,
                             cv2.getStructuringElement(cv2.MORPH_ELLIPSE,
                                                       (CLOSE_K, CLOSE_K)))
    else:
        m = dark_mask(hsv)

    H, W = frame.shape[:2]
    frame_area = float(H * W)
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL,
                               cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        area = cv2.contourArea(c)
        if area < MIN_AREA_PX or area > frame_area * MAX_AREA_FRAC:
            continue
        per = cv2.arcLength(c, True)
        if per <= 1:
            continue
        circ = 4 * math.pi * area / (per * per)
        if circ < CIRC_MIN:
            continue
        x, y, w, h = cv2.boundingRect(c)
        if h == 0:
            continue
        asp = w / float(h)
        if not (ASP_MIN <= asp <= ASP_MAX):
            continue
        fill = area / float(w * h)
        if fill < FILL_MIN:
            continue

        (cx, cy), r = cv2.minEnclosingCircle(c)
        conf = _score(area, circ, asp, fill, frame_area)
        if debug:
            print("  候选 (%3d,%3d) %dx%d r=%2d area=%5d circ=%.2f asp=%.2f "
                  "fill=%.2f -> conf=%.0f"
                  % (cx, cy, w, h, r, area, circ, asp, fill, conf))
        out.append({"cx": int(cx), "cy": int(cy), "r": int(r),
                    "w": int(w), "h": int(h),
                    "x": int(x), "y": int(y),
                    "area": int(area), "conf": conf})

    out.sort(key=lambda d: -d["conf"])
    return out


def annotate(frame, cands, top_only=True):
    """画框：矩形 + 中心点 + 可信度"""
    vis = frame.copy()
    for i, d in enumerate(cands):
        if top_only and i > 0:
            break
        cv2.rectangle(vis, (d["x"], d["y"]),
                      (d["x"] + d["w"], d["y"] + d["h"]), (0, 255, 255), 2)
        cv2.circle(vis, (d["cx"], d["cy"]), 3, (0, 200, 255), -1)
        cv2.putText(vis, "BUCKET %d" % d["conf"],
                    (max(d["x"], 4), max(d["y"] - 8, 18)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
    return vis


def run_live(args):
    """实时模式：摄像头 → 圈出排爆桶"""
    import threading
    import time
    from http.server import ThreadingHTTPServer

    from ball_color import Handler, STATE
    import camera_conf as cc
    from camera_conf import PROFILES, apply_profile, flip_frame, warn_if_size

    dev = args.src or cc.device_for("color")
    if dev is None:
        print(cc.role_hint("color"))
        return 1

    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("打不开相机:", dev)
        print("先跑 python3 cam_kill.py --role color")
        return 1
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    aw, ah = warn_if_size(cap, args.width, args.height, dev=dev, who="颜色")
    print("相机 %s  %dx%d" % (dev, aw, ah))

    apply_profile(dev, PROFILES["color"], verbose=False)
    for _ in range(40):
        cap.read()

    if args.serve:
        threading.Thread(
            target=lambda: ThreadingHTTPServer(("0.0.0.0", args.port),
                                               Handler).serve_forever(),
            daemon=True).start()
        print("实时画面: http://<树莓派IP>:%d" % args.port)
    print("实时识别排爆桶（Ctrl+C 退出）\n")

    t0 = time.time()
    n = 0
    last_report = t0
    last_vis = None
    last_cands = []
    smooth = None
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.01)
                continue
            frame = flip_frame(frame, args.flip)
            cands = detect_bucket(frame, args.v_max, args.s_max)

            # 平滑：框的位置别跳
            if cands and not args.no_smooth:
                cur = cands[0]
                if smooth is None:
                    smooth = dict(cur)
                else:
                    smooth = {k: smooth[k] + 0.45 * (cur[k] - smooth[k])
                              for k in ("cx", "cy", "r", "w", "h", "x", "y")}
                d = dict(cur)
                for k in ("cx", "cy", "r", "w", "h", "x", "y"):
                    d[k] = int(round(smooth[k]))
                cands = [d]

            vis = annotate(frame, cands)
            last_vis, last_cands = vis, cands
            n += 1

            if args.serve:
                ok2, buf = cv2.imencode(".jpg", vis,
                                        [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok2:
                    STATE["jpg"] = buf.tobytes()
                    STATE["seq"] += 1

            now = time.time()
            if now - last_report >= 1.0:
                if cands:
                    d = cands[0]
                    print("%5.1f fps  桶 (%3d,%3d) %dx%d conf=%d"
                          % (n / max(now - t0, 1e-6), d["cx"], d["cy"],
                             d["w"], d["h"], d["conf"]), flush=True)
                else:
                    print("%5.1f fps  没找到桶" % (n / max(now - t0, 1e-6)),
                          flush=True)
                last_report = now

            if args.duration and now - t0 >= args.duration:
                break
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()

    print("\n=== 最后一帧 ===")
    if last_cands:
        d = last_cands[0]
        print("  排爆桶 (%d,%d) %dx%d 面积=%d 可信度=%d"
              % (d["cx"], d["cy"], d["w"], d["h"], d["area"], d["conf"]))
    else:
        print("  没找到")
    if args.save and last_vis is not None:
        cv2.imwrite(args.save, last_vis)
        print("标注图:", args.save)
    return 0


def main():
    """命令行入口。
    
        python bucket.py 图片.jpg --save out.jpg   # 单张图
        python bucket.py --live --serve             # 实时（网页 :8094）"""
    ap = argparse.ArgumentParser(description="排爆桶识别（文件模式 或 实时模式）")
    ap.add_argument("image", nargs="?", default=None, help="单张图片（文件模式）")
    ap.add_argument("--save", default=None)
    ap.add_argument("--v-max", type=int, default=None)
    ap.add_argument("--s-max", type=int, default=None)
    # 实时模式
    ap.add_argument("--live", action="store_true", help="实时识别（摄像头）")
    ap.add_argument("--serve", action="store_true", help="实时模式下开网页画面")
    ap.add_argument("--src", default=None, help="相机设备（默认 color 角色）")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--port", type=int, default=8094)
    ap.add_argument("--duration", type=float, default=0)
    ap.add_argument("--flip", choices=["none", "h", "v", "hv"], default=None,
                    help="画面翻转（相机倒装用 v；不填按 cameras.json）")
    ap.add_argument("--no-smooth", action="store_true", help="关掉位置平滑")
    args = ap.parse_args()

    if args.live:
        return run_live(args)

    if not args.image:
        ap.error("文件模式需要图片；实时模式请加 --live")

    img = cv2.imread(args.image)
    if img is None:
        print("读不了图片:", args.image)
        return 1
    cands = detect_bucket(img, args.v_max, args.s_max, debug=True)
    print()
    if not cands:
        print("没找到像排爆桶的东西")
        return 1
    for i, d in enumerate(cands):
        print("%d. 中心=(%3d,%3d) %dx%d 面积=%5d 可信度=%d"
              % (i + 1, d["cx"], d["cy"], d["w"], d["h"],
                 d["area"], d["conf"]))
    if args.save:
        cv2.imwrite(args.save, annotate(img, cands))
        print("标注图:", args.save)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
