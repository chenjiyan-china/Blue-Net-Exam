import sys

BASE = "/home/pi/projects/car"
sys.path.insert(0, BASE + "/pi")

import cv2
import numpy as np
import camera_conf as cc
import vision
import ball_color as bc


def pct(v, lo, hi):
    if v < lo:
        return "低"
    if v > hi:
        return "高"
    return "✓"


def main():
    dev = cc.device_for("color")
    print("dev:", dev)
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    for _ in range(20):
        cap.read()

    hits = 0
    for i in range(8):
        ok, f = cap.read()
        if not ok:
            print("frame %d read fail" % i)
            continue
        f = cc.flip_frame(f)
        sc = vision.detect_scene(f, want="ball")
        items = [(it["color"], it["cx"], it["cy"], it["area"],
                  round(it.get("taper") or 0, 2)) for it in sc["items"]]
        print("frame %d: %s" % (i, items))
        if any(it[0] == "green" for it in items):
            hits += 1
        if i < 2:
            cv2.imwrite("/tmp/live_%d.jpg" % i, f)

        # 绿像素统计
        hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV)
        m = cv2.inRange(hsv, np.array((35, 40, 30), np.uint8),
                        np.array((90, 255, 255), np.uint8))
        n = int((m > 0).sum())
        if n > 0:
            ys, xs = np.where(m > 0)
            hs = hsv[ys, xs]
            print("         greenish=%d  H_med=%d S_med=%d V_med=%d"
                  % (n, int(np.median(hs[:, 0])), int(np.median(hs[:, 1])),
                     int(np.median(hs[:, 2]))))
        else:
            print("         greenish=0 （整帧几乎没有绿色）")

        # v2 / v3 分别看
        v2 = bc.detect_balls_v2(f, 300, sat_min=55, val_min=50)
        v3 = vision._from_v3(f, None)
        print("         v2=%d %s" % (len(v2),
              [(d[0], d[1], d[2]) for d in v2][:3]))
        print("         v3=%d %s" % (len(v3),
              [(it["color"], it["kind"], it["cx"], it["cy"]) for it in v3][:3]))

    cap.release()
    print("green hits: %d/8" % hits)
    print("saved /tmp/live_0.jpg /tmp/live_1.jpg")


if __name__ == "__main__":
    main()
