import sys

BASE = "/home/pi/projects/car"
sys.path.insert(0, BASE + "/pi")

import cv2
import numpy as np
import camera_conf as cc
import vision


def green_stats(img, label):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    m = cv2.inRange(hsv, np.array((35, 40, 30), np.uint8),
                    np.array((90, 255, 255), np.uint8))
    n = int((m > 0).sum())
    print("%s greenish px=%d" % (label, n))
    if n == 0:
        return
    ys, xs = np.where(m > 0)
    hs = hsv[ys, xs]
    print("   H median=%d  S median=%d  V median=%d"
          % (int(np.median(hs[:, 0])), int(np.median(hs[:, 1])),
             int(np.median(hs[:, 2]))))
    for sat, val in ((55, 50), (45, 40), (40, 35), (35, 30)):
        mm = cv2.inRange(hsv, np.array((35, sat, val), np.uint8),
                         np.array((90, 255, 255), np.uint8))
        print("   S>=%d V>=%d -> %d px" % (sat, val, int((mm > 0).sum())))


def main():
    dev = cc.device_for("color")
    print("dev:", dev)
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
    for _ in range(20):
        cap.read()

    good = bad = None
    for i in range(30):
        ok, f = cap.read()
        if not ok:
            continue
        f = cc.flip_frame(f)
        items = vision.detect_scene(f, want="ball")["items"]
        hit = any(it["color"] == "green" for it in items)
        if hit and good is None:
            good = (i, f.copy(), items)
        if (not hit) and good is not None and bad is None:
            bad = (i, f.copy(), items)
        if good is not None and bad is not None:
            break
    cap.release()

    print("good frame:", good[0] if good else None,
          good[2] if good else None)
    print("bad  frame:", bad[0] if bad else None,
          bad[2] if bad else None)
    if good:
        cv2.imwrite("/tmp/good.jpg", good[1])
        green_stats(good[1], "GOOD")
    if bad:
        cv2.imwrite("/tmp/bad.jpg", bad[1])
        green_stats(bad[1], "BAD ")


if __name__ == "__main__":
    main()
