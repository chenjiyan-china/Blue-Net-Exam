import sys

BASE = "/home/pi/projects/car"
sys.path.insert(0, BASE + "/pi")

import cv2
import numpy as np
import camera_conf as cc
import detect_scene_v3 as v3
import vision

dev = cc.device_for("color")
print("dev:", dev)
cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
for _ in range(25):
    cap.read()

print("BLUE_SPLIT_V =", v3.BLUE_SPLIT_V)
print()
for i in range(6):
    ok, f = cap.read()
    if not ok:
        continue
    f = cc.flip_frame(f)
    hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV)
    # 蓝色掩码（用 v3 的区间）
    m = None
    for lo, hi in v3.COLORS["blue"]["ranges"]:
        t = cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
        m = t if m is None else cv2.bitwise_or(m, t)
    n = int((m > 0).sum())
    if n == 0:
        print("frame %d: 没有蓝色像素" % i)
        continue
    # 最大连通块
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mm = cv2.morphologyEx(cv2.morphologyEx(m, cv2.MORPH_OPEN, k),
                          cv2.MORPH_CLOSE, k)
    cnts, _ = cv2.findContours(mm, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        print("frame %d: 蓝色 %d 像素但没有轮廓" % (i, n))
        continue
    c = max(cnts, key=cv2.contourArea)
    area = int(cv2.contourArea(c))
    sub = np.zeros_like(mm)
    cv2.drawContours(sub, [c], -1, 255, -1)
    ys, xs = np.where(sub > 0)
    px = hsv[ys, xs]
    print("frame %d: 蓝色像素=%d 最大块 area=%d  H=%d~%d(med %d)  "
          "S=%d~%d(med %d)  V=%d~%d(med %d, p10 %d, p90 %d)"
          % (i, n, area,
             px[:, 0].min(), px[:, 0].max(), int(np.median(px[:, 0])),
             px[:, 1].min(), px[:, 1].max(), int(np.median(px[:, 1])),
             px[:, 2].min(), px[:, 2].max(), int(np.median(px[:, 2])),
             int(np.percentile(px[:, 2], 10)), int(np.percentile(px[:, 2], 90))))
    sc = vision.detect_scene(f, want="frustum")
    print("        detect_scene ->", [(it["color"], it["cx"], it["cy"],
                                       it["area"]) for it in sc["items"]])

cap.release()
