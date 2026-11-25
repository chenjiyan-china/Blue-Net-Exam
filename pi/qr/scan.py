#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""二维码扫码工具（用于标定相机 / 现场扫码）

不需要任何扫码硬件，纯软件解码（规则允许）。

用法
----
实时摄像头:
    python qr_scan.py
    python qr_scan.py --src 1                 # 第二个摄像头
    python qr_scan.py --width 1280 --height 720

单张图片（车还没装好时先用这个测）:
    python qr_scan.py --image qr.jpg
    python qr_scan.py --image qr.jpg --save out.jpg

只用一次（脚本调用）:
    python qr_scan.py --once                  # 解到就退出，打印结果

参数
----
--hfov      水平视场角(度)，官方 100° 镜头约等于 92°，默认 92
--stop-dist 提示"可以停车"的距离(米)，默认 0.45
--save-dir  保存标注图的目录

屏幕上的字用英文（OpenCV 不支持中文），终端里打印中文。
"""
import argparse
import math
import os
import sys
import time

import cv2
import numpy as np

# 允许 `python3 qr/scan.py` 直接跑（把上一级目录加进路径，才能 import qr.*）
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qr.task import parse_qr, describe, to_message_fields   # noqa: E402

# 相机参数/角色解析是"车上工程"的东西，单独拷出去用时可以没有 —— 没有就退化
try:
    from camera_conf import apply_profile, device_for, role_hint   # noqa: E402
except ImportError:                                                # pragma: no cover
    def apply_profile(dev, preset, verbose=False):
        return True

    def device_for(role):
        return 1

    def role_hint(role):
        return "独立版本没有相机角色配置，请用 --src /dev/videoN 指定设备"

QR_SIZE = 0.08          # 二维码边长 80mm

STATUS_NO = "NO QR"
STATUS_FAR = "QR %.2fm -> move closer"
STATUS_READY = "READY %.2fm -> decoding"
STATUS_FAIL = "CANNOT DECODE (focus / glare?)"
STATUS_OK = "OK  %s"


class QRReader:
    """封装 cv2.QRCodeDetector，兼容不同版本的返回值"""

    def __init__(self):
        self.det = cv2.QRCodeDetector()

    def detect(self, img):
        try:
            ok, pts = self.det.detect(img)
        except Exception:
            return None
        if not ok or pts is None or len(pts) == 0:
            return None
        return np.array(pts).reshape(-1, 2)

    def decode(self, img):
        try:
            data, pts, _ = self.det.detectAndDecode(img)
        except Exception:
            return None, None
        if not data:
            return None, None
        p = np.array(pts).reshape(-1, 2) if pts is not None else None
        return data, p

    def decode_multi(self, img):
        """一帧里可能有多个码，取第一个解出来的"""
        try:
            ok, datas, pts, _ = self.det.detectAndDecodeMulti(img)
        except Exception:
            return None, None
        if not ok or not datas:
            return None, None
        for d, p in zip(datas, pts):
            if d:
                return d, np.array(p).reshape(-1, 2)
        return None, None


def decode_any(img, engine="auto", budget_ms=500):
    """统一解码入口：auto（先定位再放大）/ classic（老链路）

    返回 (data|None, info)；info 里带 stage / ms / qr_px
    """
    if engine == "auto":
        try:
            from qr.auto import decode_frame
            data, info = decode_frame(img, max_ms=budget_ms)
            if data:
                return data, info
        except Exception as e:
            info = {"stage": "auto-error: %s" % e, "ms": 0.0, "qr_px": 0}

    r = QRReader()
    t0 = time.time()
    data, _ = r.decode(img)
    if data is None:
        data, _ = r.decode_multi(img)
    return data, {"stage": "classic" if data else "classic-miss",
                  "ms": (time.time() - t0) * 1000.0, "qr_px": 0}


# 扫码相机的专用档位（从 webcam 搬过来的：扫码只看对比度，不看颜色）
QR_PROFILE = dict(
    auto_exposure=True,     # 自动曝光
    exposure=250,
    auto_wb=True,           # 自动白平衡
    wb_temp=6500,
    power_line=1,           # 50Hz 抗频闪
    backlight=0,
    brightness=4,           # 稍微提亮，让黑白对比更硬
    contrast=62,            # 对比度拉高
    saturation=55,          # 降饱和，避免彩边干扰解码
    gamma=320,
    sharpness=90,           # 实测：75→90 边缘对比明显变强（拉普拉斯方差 82→157）
)


def apply_camera_profile(dev, profile_name="qr"):
    """给扫码相机套参数（实现统一在 camera_conf）"""
    try:
        from camera_conf import apply_profile
        apply_profile(dev, QR_PROFILE, verbose=False)
    except Exception as e:
        print("套用扫码相机档位失败（用当前参数继续）: %s" % e)


def _discard_frames(cap, n):
    for _ in range(max(int(n), 0)):
        cap.read()


def take_one(dev=None, width=1280, height=720, settle=40, tries=8,
             max_ms=600, verbose=True):
    """开一次相机，尽力解出一张二维码，然后**立刻释放相机**

    给 pi_main 的"开局扫码"用：扫完就把相机让出来，后面不用它了。

    返回 (text, info)：解出来 text 是字符串；没解出来 text=None，info 里有原因
    """
    import time
    from qr.auto import decode_frame

    if dev is None:
        try:
            from camera_conf import device_for
            dev = device_for("qr")
        except Exception:
            dev = None
    if dev is None:
        return None, {"stage": "no-camera", "ms": 0}

    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        return None, {"stage": "open-fail", "ms": 0}
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    apply_camera_profile(dev)
    _discard_frames(cap, settle)

    last = {"stage": "no-frame", "ms": 0}
    try:
        for _ in range(max(int(tries), 1)):
            ok, frame = cap.read()
            if not ok:
                continue
            try:
                from camera_conf import flip_frame
                frame = flip_frame(frame)
            except Exception:
                pass
            text, info = decode_frame(frame, max_ms=max_ms)
            last = info
            if text:
                if verbose:
                    print("[QR] 解出来了：%s（%s, %dms）"
                          % (text, info.get("stage"), info.get("ms", 0)))
                return text, info
            time.sleep(0.05)
    finally:
        cap.release()

    if verbose:
        print("[QR] 没解出来（最后阶段 %s）" % last.get("stage"))
    return None, last


def est_distance(ratio, hfov_deg):
    """根据二维码宽度占画面的比例估算距离（米）"""
    if ratio <= 1e-6:
        return 99.0
    half = math.radians(hfov_deg / 2.0)
    return QR_SIZE / (2.0 * math.tan(half) * ratio)


def bbox_of(pts):
    xs, ys = pts[:, 0], pts[:, 1]
    return xs.min(), ys.min(), xs.max(), ys.max()


def draw(frame, pts, status, color, dist=None):
    h, w = frame.shape[:2]
    if pts is not None:
        p = pts.astype(np.int32).reshape(-1, 1, 2)
        cv2.polylines(frame, [p], True, color, 3)

    cv2.rectangle(frame, (0, 0), (w, 64), (0, 0, 0), -1)
    cv2.putText(frame, status, (12, 44), cv2.FONT_HERSHEY_SIMPLEX,
                0.9, color, 2)

    if dist is not None:
        cv2.putText(frame, "dist~%.2fm" % dist, (w - 210, 44),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (200, 200, 200), 2)
    return frame


def process_image(path, out_path, hfov, stop_dist, engine="auto", budget_ms=500):
    img = cv2.imread(path)
    if img is None:
        print("读不了图片: %s" % path)
        return None
    r = QRReader()
    data, info = decode_any(img, engine, budget_ms)
    print("解码引擎: %s  阶段=%s  %.0fms"
          % (engine, info.get("stage"), info.get("ms", 0.0)))

    pts = None
    if data is None:
        # 只检测，看能不能找到码
        pts = r.detect(img)
        print("未解码" + ("（检测到码但读不出）" if pts is not None else "（没找到二维码）"))
        if pts is not None:
            cv2.imwrite(out_path, draw(img.copy(), pts, "DETECTED BUT NO DECODE",
                                       (0, 255, 255)))
            print("标注图: %s" % out_path)
        return None

    parsed = parse_qr(data)
    print("解码内容: %s" % data)
    print("解析结果: %s" % (describe(data) or "格式不匹配 A+B+C"))
    if parsed:
        print("串口参数: %s" % ",".join(parsed))

    pts = r.detect(img)
    if pts is not None:
        x0, y0, x1, y1 = bbox_of(pts)
        ratio = (x1 - x0) / img.shape[1]
        print("画面占比: %.1f%%  估算距离: %.2fm"
              % (100 * ratio, est_distance(ratio, hfov)))

    cv2.imwrite(out_path, draw(img.copy(), pts, "OK %s" % data, (0, 255, 0)))
    print("标注图: %s" % out_path)
    return parsed


def run_camera(args):
    cap = cv2.VideoCapture(args.src, cv2.CAP_V4L2)
    if not cap.isOpened():
        print("摄像头打不开: %s" % args.src)
        print("用 python3 cam_devices.py --list 看当前插着哪几台")
        print("或者先拍张照片用 --image 测")
        return None
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)

    if not args.no_preset:
        apply_camera_profile(args.src, args.profile)
        _discard_frames(cap, args.settle)

    r = QRReader()
    last_status = ""
    last_data = None
    last_parsed = None
    t0 = time.time()
    fps = 0.0

    if args.save_dir:
        os.makedirs(args.save_dir, exist_ok=True)

    print("按 q 退出")
    while True:
        ok, frame = cap.read()
        if not ok:
            print("取帧失败")
            break

        h, w = frame.shape[:2]
        small = cv2.resize(frame, (w // 2, h // 2))
        pts_small = r.detect(small)

        status, color = STATUS_NO, (120, 120, 120)
        dist = None

        if pts_small is not None:
            pts = pts_small * 2.0            # 还原到原图坐标
            x0, y0, x1, y1 = bbox_of(pts)
            ratio = (x1 - x0) / w
            dist = est_distance(ratio, args.hfov)

            if dist <= args.stop_dist:
                data, info = decode_any(frame, args.engine, args.budget_ms)
                pts_full = None
                if data:
                    parsed = parse_qr(data)
                    status = STATUS_OK % data
                    color = (0, 255, 0)
                    if parsed and parsed != last_parsed:
                        print("\n>>> 解码成功: %s（%s, %.0fms）"
                              % (data, info.get("stage"), info.get("ms", 0.0)))
                        print(">>> %s" % describe(data))
                        print(">>> 串口参数: %s" % ",".join(parsed))
                        last_parsed = parsed
                        last_data = data
                else:
                    status, color = STATUS_FAIL, (0, 165, 255)
            else:
                status = STATUS_FAR % dist
                color = (0, 255, 255)

        if status != last_status:
            print(status)
            last_status = status

        if args.save_dir and pts_small is not None:
            cv2.imwrite(os.path.join(args.save_dir, "qr_%d.jpg" % int(time.time() * 10)),
                        frame)

        vis = draw(frame, pts_small * 2.0 if pts_small is not None else None,
                   status, color, dist)
        cv2.imshow("QR Scan", vis)
        key = cv2.waitKey(1) & 0xFF
        if key == ord("q"):
            break
        if args.once and last_data:
            break

        fps = 0.9 * fps + 0.1 / max(time.time() - t0, 1e-6)
        t0 = time.time()

    cap.release()
    cv2.destroyAllWindows()

    if args.once:
        if last_data:
            print("\n结果: %s" % last_data)
            fields = to_message_fields(last_data)
            print("TASK 消息参数: %s" % (",".join(fields) if fields else "解析失败"))
        return last_data
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=None,
                    help="扫码相机设备（默认按角色 qr 自动取）")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--hfov", type=float, default=92.0)
    ap.add_argument("--stop-dist", type=float, default=0.40,
                    help="提示可解码的距离(米)；相机高25cm时约0.35~0.40")
    ap.add_argument("--image", help="处理单张图片")
    ap.add_argument("--save", default="qr_annotated.jpg", help="单图模式的输出")
    ap.add_argument("--save-dir", help="实时模式下保存检测到的帧")
    ap.add_argument("--once", action="store_true", help="解到一次就退出")
    ap.add_argument("--engine", choices=["auto", "classic"], default="auto",
                    help="auto=先定位再放大（默认）；classic=老链路")
    ap.add_argument("--budget-ms", type=int, default=500,
                    help="单帧解码预算(毫秒)，默认 500")
    ap.add_argument("--settle", type=int, default=40,
                    help="开相机后丢多少帧等自动曝光收敛")
    ap.add_argument("--no-preset", action="store_true", help="不改相机参数")
    args = ap.parse_args()

    if args.src is None:
        try:
            from camera_conf import device_for, role_hint
            args.src = device_for("qr")
            if args.src is None:
                print(role_hint("qr"))
                print("插好扫码相机后先跑一次: python3 cam_devices.py --map")
                return
        except Exception:
            args.src = 1

    if args.image:
        process_image(args.image, args.save, args.hfov, args.stop_dist,
                      args.engine, args.budget_ms)
        return

    run_camera(args)


if __name__ == "__main__":
    main()
