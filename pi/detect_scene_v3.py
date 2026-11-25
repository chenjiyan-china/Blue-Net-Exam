#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""球 / 圆台 分类器 v3

相比 v2 的改动（都由 132 张实测数据驱动）：
  1. 新增「合理性闸门」：fill / aspect / area，先剔除背景杂物再分类
  2. 黑色单独限制 aspect（电缆是细长条，asp>1.7）
  3. 平台 ROI 可选（比赛场地是白色圆盘时强烈建议开）
  4. 分类规则保持 v2 的最优形式（bulge+fill+aspect >= 2）

用法:
    python detect_scene_v3.py images/
    python detect_scene_v3.py images/ --platform
    python detect_scene_v3.py images/ --truth frustum
"""
import argparse
import glob
import os

import cv2
import numpy as np

COLORS = {
    "red":    {"draw": (0, 0, 255), "ranges": [((0, 120, 70), (10, 255, 255)),
                                              ((170, 120, 70), (180, 255, 255))]},
    "green":  {"draw": (0, 255, 0), "ranges": [((40, 80, 50), (85, 255, 255))]},
    "blue":   {"draw": (255, 0, 0), "ranges": [((95, 100, 50), (130, 255, 255))]},
    "yellow": {"draw": (0, 255, 255), "ranges": [((20, 100, 100), (35, 255, 255))]},
    "black":  {"draw": (160, 160, 160), "ranges": [((0, 0, 0), (180, 70, 60))]},
}

# ---- 合理性闸门（先筛"像不像一个物体"，再判"是什么"）----
GATE_FILL_MIN = 0.45      # 填充率太低 = 碎块/电缆
GATE_ASP_MIN = 0.35
GATE_ASP_MAX = 2.50
GATE_AREA_FRAC_MIN = 0.006    # 占全图比例；比赛现场需按实际距离重调
GATE_AREA_FRAC_MAX = 0.35
BLACK_ASP_MAX = 1.70      # 黑色额外限制：电缆又细又长


def build_mask(hsv, ranges):
    m = None
    for lo, hi in ranges:
        t = cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
        m = t if m is None else cv2.bitwise_or(m, t)
    k = np.ones((5, 5), np.uint8)
    return cv2.morphologyEx(cv2.morphologyEx(m, cv2.MORPH_OPEN, k),
                            cv2.MORPH_CLOSE, k)


def find_platform(hsv):
    """白色平台 ROI；找不到返回 None"""
    white = cv2.inRange(hsv, np.array((0, 0, 140), np.uint8),
                        np.array((180, 70, 255), np.uint8))
    k = np.ones((11, 11), np.uint8)
    white = cv2.morphologyEx(white, cv2.MORPH_CLOSE, k)
    white = cv2.morphologyEx(white, cv2.MORPH_OPEN, k)
    cnts, _ = cv2.findContours(white, cv2.RETR_EXTERNAL,
                               cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(c) < 0.05 * hsv.shape[0] * hsv.shape[1]:
        return None
    m = np.zeros(hsv.shape[:2], np.uint8)
    cv2.drawContours(m, [c], -1, 255, -1)
    return m


def row_width(blob, y, x0, x1):
    r = blob[y, x0:x1 + 1]
    c = np.where(r > 0)[0]
    return int(c.max() - c.min() + 1) if len(c) else 0


def features(mask, c):
    x, y, w, h = cv2.boundingRect(c)
    area = cv2.contourArea(c)
    hull = cv2.convexHull(c)
    ha = cv2.contourArea(hull)
    blob = np.zeros(mask.shape, np.uint8)
    cv2.drawContours(blob, [c], -1, 255, -1)
    ys = [min(max(int(y + f * h), y), y + h - 1) for f in (0.2, 0.5, 0.8)]
    w20, w50, w80 = [row_width(blob, t, x, x + w - 1) for t in ys]
    if w20 == 0 or w80 == 0 or w * h == 0:
        return None
    return dict(x=x, y=y, w=w, h=h, cx=int(x + w / 2), cy=int(y + h / 2),
                area=area, asp=w / h, fill=area / (w * h),
                bulge=w50 / ((w20 + w80) / 2),
                solidity=area / ha if ha > 0 else 0, contour=c)


def plausible(d, img_area, color):
    if d["fill"] < GATE_FILL_MIN:
        return False, "fill"
    if not (GATE_ASP_MIN <= d["asp"] <= GATE_ASP_MAX):
        return False, "asp"
    if d["area"] < img_area * GATE_AREA_FRAC_MIN:
        return False, "small"
    if d["area"] > img_area * GATE_AREA_FRAC_MAX:
        return False, "big"
    if color == "black" and d["asp"] > BLACK_ASP_MAX:
        return False, "black-asp"
    return True, ""


def classify(d):
    score = 0
    score += 1 if d["bulge"] >= 1.12 else 0
    score += 1 if d["fill"] >= 0.70 else 0
    score += 1 if d["asp"] >= 0.95 else 0
    return ("ball" if score >= 2 else "frustum"), score


def detect_frame(img, use_platform=False):
    """一帧 BGR → [dict(color, kind, cx, cy, w, h, area, ...)]

    这是本模块的"可复用入口"：不做读写文件，方便被 pi_main / vision.py 调用。
    """
    if img is None:
        return []
    H, W = img.shape[:2]
    img_area = H * W
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    plat = find_platform(hsv) if use_platform else None
    found = []

    for name, cfg in COLORS.items():
        m = build_mask(hsv, cfg["ranges"])
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL,
                                   cv2.CHAIN_APPROX_SIMPLE)
        if not cnts:
            continue
        c = max(cnts, key=cv2.contourArea)
        d = features(m, c)
        if d is None:
            continue
        if plat is not None and plat[min(d["cy"], H - 1), min(d["cx"], W - 1)] == 0:
            continue
        ok, why = plausible(d, img_area, name)
        if not ok:
            continue
        kind, score = classify(d)
        d.update(color=name, kind=kind, score=score)
        found.append(d)
    return found


def process(path, outdir, use_platform):
    img = cv2.imread(path)
    if img is None:
        return []
    found = detect_frame(img, use_platform)
    vis = img.copy()

    for d in found:
        cfg = COLORS.get(d["color"], {"draw": (0, 255, 0)})
        if d["kind"] == "ball":
            cv2.circle(vis, (d["cx"], d["cy"]), int(max(d["w"], d["h"]) / 2),
                       cfg["draw"], 3)
        else:
            cv2.rectangle(vis, (d["x"], d["y"]),
                          (d["x"] + d["w"], d["y"] + d["h"]), cfg["draw"], 3)
        cv2.putText(vis, "%s:%s" % (d["color"], d["kind"]),
                    (d["x"], max(d["y"] - 8, 20)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.62, cfg["draw"], 2)

    cv2.imwrite(os.path.join(outdir, os.path.basename(path)), vis)
    return found


# ================================================================ 实时
DRAW = {
    "ball":    (0, 255, 0),       # 球：绿圈
    "frustum": (255, 255, 0),     # 圆台：青框
}
BUCKET_DRAW = (0, 200, 255)       # 排爆桶：橙圈


def draw_scene(frame, scene, show_bucket=True):
    """把 vision.detect_scene 的结果画到图上：球画圈、圆台画框"""
    vis = frame.copy()
    for it in scene.get("items", []):
        col = DRAW.get(it["kind"], (200, 200, 200))
        if it["kind"] == "ball":
            cv2.circle(vis, (it["cx"], it["cy"]), it["r"], col, 2)
        else:
            w = it.get("w") or it["r"] * 2
            h = it.get("h") or it["r"] * 2
            x0 = int(it["cx"] - w / 2)
            y0 = int(it["cy"] - h / 2)
            cv2.rectangle(vis, (x0, y0), (x0 + w, y0 + h), col, 2)
        label = "%s %s" % (it["color"], it["kind"])
        cv2.putText(vis, label, (max(it["cx"] - 40, 2),
                                 max(it["cy"] - it["r"] - 6, 16)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, col, 2)

    b = scene.get("bucket")
    if show_bucket and b:
        cv2.circle(vis, (b["cx"], b["cy"]), b["r"], BUCKET_DRAW, 2)
        cv2.putText(vis, "BUCKET %d" % b["conf"],
                    (max(b["cx"] - 40, 2), max(b["cy"] - b["r"] - 6, 16)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, BUCKET_DRAW, 2)
    return vis


def run_live(args):
    """实时识别：摄像头 → 框出圆台（顺便标球和桶）"""
    import threading
    import time
    from http.server import ThreadingHTTPServer

    from ball_color import Handler, STATE          # 复用同一个 MJPEG 服务
    import camera_conf as cc
    from camera_conf import PROFILES, apply_profile, flip_frame, warn_if_size
    from vision import detect_scene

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
    print("实时识别中（Ctrl+C 退出）\n")

    from stabilizer import Stabilizer
    stab = Stabilizer(min_hits=2, hold=5, alpha=0.45) if not args.no_smooth else None
    if stab:
        print("已开启稳定器：连续 2 帧才显示、丢 5 帧内保持、位置做平滑")
    print()

    t0 = time.time()
    n = 0
    last_report = t0
    last_scene = {"items": [], "bucket": None}
    last_vis = None
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.01)
                continue
            frame = flip_frame(frame, args.flip)
            scene = detect_scene(frame)
            if stab is not None:
                scene["items"] = stab.update(scene["items"])
            vis = draw_scene(frame, scene)
            last_vis = vis
            n += 1
            last_scene = scene

            if args.serve:
                ok2, buf = cv2.imencode(".jpg", vis,
                                        [cv2.IMWRITE_JPEG_QUALITY, 80])
                if ok2:
                    STATE["jpg"] = buf.tobytes()
                    STATE["seq"] += 1

            now = time.time()
            if now - last_report >= 1.0:
                items = scene["items"]
                fr = [it for it in items if it["kind"] == "frustum"]
                bl = [it for it in items if it["kind"] == "ball"]
                print("颜色相机 %5.1f fps  圆台 %d  球 %d  桶 %s"
                      % (n / max(now - t0, 1e-6), len(fr), len(bl),
                         ("(%d,%d)" % (scene["bucket"]["cx"],
                                       scene["bucket"]["cy"]))
                         if scene["bucket"] else "-"), flush=True)
                last_report = now

            if args.duration and now - t0 >= args.duration:
                break
    except KeyboardInterrupt:
        pass
    finally:
        cap.release()

    print("\n=== 最后一帧 ===")
    for it in last_scene["items"]:
        print("  %-9s %-7s (%3d,%3d) w=%d h=%d conf=%d"
              % (it["color"], it["kind"], it["cx"], it["cy"],
                 it.get("w", 0), it.get("h", 0), it["conf"]))
    if last_scene["bucket"]:
        b = last_scene["bucket"]
        print("  排爆桶 (%d,%d) r=%d conf=%d" % (b["cx"], b["cy"], b["r"], b["conf"]))
    if args.save and last_vis is not None:
        cv2.imwrite(args.save, last_vis)
        print("标注图:", args.save)
    return 0


def main():
    ap = argparse.ArgumentParser(description="球/圆台识别（文件模式 或 实时模式）")
    ap.add_argument("target", nargs="?", default=None, help="图片目录（文件模式）")
    ap.add_argument("--out", default="out_v3")
    ap.add_argument("--platform", action="store_true")
    ap.add_argument("--truth", default=None)
    # 实时模式
    ap.add_argument("--live", action="store_true", help="实时识别（摄像头）")
    ap.add_argument("--serve", action="store_true", help="实时模式下开网页画面")
    ap.add_argument("--src", default=None, help="相机设备（默认 color 角色）")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--port", type=int, default=8093)
    ap.add_argument("--duration", type=float, default=0, help="实时模式跑多久（0=一直）")
    ap.add_argument("--save", default=None, help="实时模式退出时存一张标注图")
    ap.add_argument("--flip", choices=["none", "h", "v", "hv"], default=None,
                    help="画面翻转（相机倒装用 v；不填按 cameras.json）")
    ap.add_argument("--no-smooth", action="store_true",
                    help="关掉稳定器（默认开会去抖/保持/平滑）")
    args = ap.parse_args()

    if args.live:
        return run_live(args)

    if not args.target:
        ap.error("文件模式需要图片目录；实时模式请加 --live")

    os.makedirs(args.out, exist_ok=True)
    files = sorted(glob.glob(os.path.join(args.target, "*.jpg")))
    tot = cor = 0
    for f in files:
        found = process(f, args.out, args.platform)
        s = "  ".join("%s=%s" % (d["color"], d["kind"]) for d in found)
        print("%-18s %s" % (os.path.basename(f)[-17:], s))
        if args.truth:
            for d in found:
                tot += 1
                cor += (d["kind"] == args.truth)
    if args.truth and tot:
        print("\naccuracy: %d/%d = %.1f%%" % (cor, tot, 100.0 * cor / tot))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
