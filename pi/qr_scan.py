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

from qr_task import parse_qr, describe, to_message_fields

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


def process_image(path, out_path, hfov, stop_dist):
    img = cv2.imread(path)
    if img is None:
        print("读不了图片: %s" % path)
        return None
    r = QRReader()
    data, pts = r.decode(img)
    if data is None:
        data, pts = r.decode_multi(img)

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

    if pts is not None:
        x0, y0, x1, y1 = bbox_of(pts)
        ratio = (x1 - x0) / img.shape[1]
        print("画面占比: %.1f%%  估算距离: %.2fm"
              % (100 * ratio, est_distance(ratio, hfov)))

    cv2.imwrite(out_path, draw(img.copy(), pts, "OK %s" % data, (0, 255, 0)))
    print("标注图: %s" % out_path)
    return parsed


def run_camera(args):
    cap = cv2.VideoCapture(args.src)
    if not cap.isOpened():
        print("摄像头打不开: src=%d" % args.src)
        print("试试 --src 1 或 2，或者先拍张照片用 --image 测")
        return None
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)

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
                data, pts_full = r.decode(frame)
                if data is None:
                    data, pts_full = r.decode_multi(frame)
                if data:
                    parsed = parse_qr(data)
                    status = STATUS_OK % data
                    color = (0, 255, 0)
                    if parsed and parsed != last_parsed:
                        print("\n>>> 解码成功: %s" % data)
                        print(">>> %s" % describe(data))
                        print(">>> 串口参数: %s" % ",".join(parsed))
                        last_parsed = parsed
                        last_data = data
                    if pts_full is not None:
                        pts = pts_full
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
    ap.add_argument("--src", type=int, default=0)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--hfov", type=float, default=92.0)
    ap.add_argument("--stop-dist", type=float, default=0.40,
                    help="提示可解码的距离(米)；相机高25cm时约0.35~0.40")
    ap.add_argument("--image", help="处理单张图片")
    ap.add_argument("--save", default="qr_annotated.jpg", help="单图模式的输出")
    ap.add_argument("--save-dir", help="实时模式下保存检测到的帧")
    ap.add_argument("--once", action="store_true", help="解到一次就退出")
    args = ap.parse_args()

    if args.image:
        process_image(args.image, args.save, args.hfov, args.stop_dist)
        return

    run_camera(args)


if __name__ == "__main__":
    main()
