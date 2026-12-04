import sys
sys.path.insert(0, "/home/pi/projects/car/pi")

import cv2
import numpy as np
import camera_conf as cc
import detect_scene_v3 as v3
import vision

print("BLUE_SPLIT_H =", v3.BLUE_SPLIT_H, " BLUE_SPLIT_V =", v3.BLUE_SPLIT_V)

dev = cc.device_for("color")
cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
for _ in range(20):
    cap.read()

for i in range(3):
    ok, f = cap.read()
    if not ok:
        continue
    f = cc.flip_frame(f)
    hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV)
    found = v3.detect_frame(f, want="frustum")
    print("\nframe", i, "detect_frame 返回", len(found), "个")
    for d in found:
        print("   color=%s x=%d y=%d area=%d  hue=%s v=%s" %
              (d.get("color"), d.get("x", -1), d.get("y", -1),
               d.get("area", -1), d.get("hue"), d.get("v")))
    sc = vision.detect_scene(f, want="frustum")
    for it in sc["items"]:
        print("   after vision:", it["color"], it["cx"], it["cy"],
              "hsv=", it["hsv"])
cap.release()
