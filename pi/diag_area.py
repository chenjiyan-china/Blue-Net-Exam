import sys
import time

BASE = "/home/pi/projects/car"
sys.path.insert(0, BASE + "/pi")

import cv2
import camera_conf as cc
import vision

dev = cc.device_for("color")
cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
for _ in range(20):
    cap.read()

# 每种颜色：记录 (面积, y, x)，取"最靠下（= 最近）"的那次
best = {}
t0 = time.time()
frames = 0
while time.time() - t0 < 25:
    ok, f = cap.read()
    if not ok:
        continue
    f = cc.flip_frame(f)
    frames += 1
    sc = vision.detect_scene(f, want="frustum")
    for it in sc.get("items") or []:
        c = it["color"]
        cur = best.get(c)
        # 用 y 判"谁更近"：y 越大越近
        if cur is None or it["cy"] > cur["cy"]:
            best[c] = {"area": it["area"], "cy": it["cy"], "cx": it["cx"]}
cap.release()

print("采样 %.0f 秒 / %d 帧" % (time.time() - t0, frames))
print("每种颜色：出现在最靠下（最近）位置时的面积")
for c, d in sorted(best.items(), key=lambda kv: -kv[1]["area"]):
    print("  %-10s 面积 %6d  位置 (%3d,%3d)" % (c, d["area"], d["cx"], d["cy"]))
print()
print("说明：转盘转一圈约 20 秒，25 秒基本能覆盖三个圆台各自到最近位置")
