import sys
import time

BASE = "/home/pi/projects/car"
sys.path.insert(0, BASE + "/pi")

import cv2
import camera_conf as cc
import vision
from serial_link import SerialLink, make_fake_pair
from pi_main import PiController

dev = cc.device_for("color")
cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
for _ in range(20):
    cap.read()


class LiveCam:
    def __init__(self, cap):
        self.cap = cap

    def grab(self):
        ok, f = self.cap.read()
        if not ok:
            return None
        return cc.flip_frame(f)


a, b = make_fake_pair()
ctrl = PiController(SerialLink(a), LiveCam(cap), None, verbose=True)
ctrl.frames = 1
ctrl.judge_frames = 3
ctrl.judge_settle = 0.0
ctrl.aim_offset_px = -38
ctrl.task_colors = {"ball": "green", "frustum": "red"}
ctrl.target_word = "red"
ctrl.m4_centered = True
ctrl.m4_grab_on = 1
ctrl._sent = []
ctrl.link.send_judge = lambda r, ok: (ctrl._sent.append(("RSP", ok)), (True, 1))[1]
ctrl.link.send_aim = lambda r, ok: (ctrl._sent.append(("AIM", ok)), (True, 1))[1]

print("=== 连做 4 次判色（目标色 red），看会不会被边缘圆台骗 ===")
for i in range(4):
    ctrl._sent = []
    ctrl.on_m4_stop(i, phase=1)
    rsp = [s for s in ctrl._sent if s[0] == "RSP"]
    print(">>> 第 %d 次结论: %s" % (i + 1, rsp[0][1] if rsp else "?"))
    print()
cap.release()
