import sys
import time

BASE = "/home/pi/projects/car"
sys.path.insert(0, BASE + "/pi")

import cv2
import numpy as np
import camera_conf as cc
import vision
import detect_scene_v3 as v3

dev = cc.device_for("color")
print("dev:", dev, " BLUE_SPLIT_V =", v3.BLUE_SPLIT_V)
cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
for _ in range(20):
    cap.read()

t0 = time.time()
n = 0
saved = 0
while time.time() - t0 < 8:
    ok, f = cap.read()
    if not ok:
        continue
    f = cc.flip_frame(f)
    n += 1
    sc = vision.detect_scene(f, want="frustum")
    items = [it for it in (sc.get("items") or []) if it["kind"] == "frustum"]
    if not items:
        continue
    # 每帧打印所有圆台（按面积排序）
    items.sort(key=lambda t: -t["area"])
    line = []
    for it in items[:4]:
        hsv = it.get("hsv") or (0, 0, 0)
        line.append("%s x=%3d y=%3d a=%5d H=%3d S=%3d V=%3d"
                    % (it["color"], it["cx"], it["cy"], it["area"],
                       hsv[0], hsv[1], hsv[2]))
    print("t=%4.1fs | %s" % (time.time() - t0, " | ".join(line)))

    # 存 3 张不同时刻的图（含蓝色圆台时）
    if saved < 3 and any(it["color"] in ("darkblue", "lightblue") for it in items):
        cv2.imwrite("/tmp/blue_%d.jpg" % saved, f)
        saved += 1

cap.release()
print("共读 %d 帧，存了 %d 张蓝图" % (n, saved))
