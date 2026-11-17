#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""树莓派端主控：串口状态机 + 视觉决策

真机运行:
    python pi_main.py /dev/serial0 --target R --shape F

仿真运行（不需要硬件）:
    python pi_main.py --demo
"""
import argparse
import sys
import time

from serial_link import SerialLink, SerialTransport, make_fake_pair


# ---------------- 视觉接口 ----------------
class CameraStub:
    """占位相机：真机上换成 cv2.VideoCapture"""

    def __init__(self):
        self.n = 0

    def grab(self):
        self.n += 1
        return "frame%d" % self.n


def detect_stub(frame):
    """占位识别：真机上换成颜色+形状检测"""
    return None


# ---------------- 主控 ----------------
class PiController:
    def __init__(self, link, camera, detect, target=("R", "F"),
                 verbose=True):
        self.link = link
        self.camera = camera
        self.detect = detect
        self.target_color = target[0]
        self.target_shape = target[1]
        self.verbose = verbose
        self.state = "IDLE"
        self.task_done = 0
        self.task_fail = 0

    def log(self, *a):
        if self.verbose:
            print("[Pi]", *a)

    # ---------- 单步 ----------
    def step(self, timeout=0.02):
        for m in self.link.poll():
            if m.type not in ("ACK", "NAK"):
                self.link.ack(m.seq)
            self.on_message(m)
        self.link.heartbeat()
        time.sleep(timeout)

    def on_message(self, m):
        self.log("收到 %-7s seq=%-3s %s" % (m.type, m.seq, ",".join(m.fields)))

        if m.type == "ARRIVED":
            self.state = "MOVING"
            ok, _ = self.link.send_reliable("TGT", self.target_color,
                                            self.target_shape)
            self.log("上报目标 %s/%s -> %s" %
                     (self.target_color, self.target_shape,
                      "ACK" if ok else "无响应"))
            self.state = "WAIT_STOP"

        elif m.type == "STOP":
            self.on_stop(m.field(0))

        elif m.type == "DONE":
            result = m.field(0, "")
            if result == "OK":
                self.task_done += 1
                self.state = "IDLE"
            else:
                self.task_fail += 1
                self.state = "IDLE"

    def on_stop(self, idx):
        """圆盘停稳：拍一帧 -> 判定 -> GRAB / PASS"""
        self.state = "DETECT"
        frame = self.camera.grab()
        det = self.detect(frame)

        if det is None:
            self.log("工位 %s：没检测到物体 -> PASS" % idx)
            self.link.send_reliable("PASS")
            self.state = "WAIT_STOP"
            return

        color, shape, cx, cy = det
        if color != self.target_color:
            self.log("工位 %s：看到 %s/%s，不是目标 -> PASS"
                     % (idx, color, shape))
            self.link.send_reliable("PASS")
            self.state = "WAIT_STOP"
            return

        x, y = pixel_to_mm(cx, cy)
        self.log("工位 %s：命中 %s/%s -> GRAB (%.1f, %.1f)"
                 % (idx, color, shape, x, y))
        ok, _ = self.link.send_reliable("GRAB", "%.1f" % x, "%.1f" % y,
                                        "30.0", color)
        self.state = "WAIT_DONE" if ok else "WAIT_STOP"

    def run(self, duration=None):
        t0 = time.time()
        try:
            while True:
                self.step()
                if duration and time.time() - t0 > duration:
                    break
        except KeyboardInterrupt:
            pass


# ---------------- 坐标转换（占位）----------------
def pixel_to_mm(cx, cy):
    """真机上换成单应矩阵变换"""
    return cx * 0.5, cy * 0.5


# ---------------- 演示 ----------------
def demo():
    from stm32_sim import McuSim

    a, b = make_fake_pair()
    pi = SerialLink(a, ack_timeout=0.2)
    mcu = McuSim(b, verbose=False)
    mcu.start()

    # 造一个假识别器：奇数帧看到红圆台，偶数帧看到绿圆台
    seq = {"n": 0}

    def fake_detect(frame):
        seq["n"] += 1
        if seq["n"] % 2 == 1:
            return ("R", "F", 640, 360)
        return ("G", "F", 640, 360)

    ctrl = PiController(pi, CameraStub(), fake_detect, target=("R", "F"))
    ctrl.log("=== 场景开始 ===")

    def pump(seconds=0.4):
        t = time.time()
        while time.time() - t < seconds:
            ctrl.step()

    # 1) 小车到位
    mcu.arrived()
    pump()
    # 2) 圆盘停：工位1 是红圆台 -> 应该抓
    mcu.stop_disc(1)
    pump(0.6)
    # 3) 机械臂完成
    mcu.done("OK")
    pump()
    # 4) 圆盘停：工位2 是绿圆台 -> 应该 PASS
    mcu.stop_disc(2)
    pump(0.6)

    ctrl.log("=== 场景结束 ===")
    ctrl.log("成功 %d 次，失败 %d 次" % (ctrl.task_done, ctrl.task_fail))
    mcu.stop()

    assert ctrl.task_done == 1, "期望成功 1 次"
    assert ctrl.task_fail == 0, "期望失败 0 次"
    print("\n演示通过 ✅")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port", nargs="?", default=None)
    ap.add_argument("--target", default="R")
    ap.add_argument("--shape", default="F")
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args()

    if args.demo:
        demo()
        return

    if not args.port:
        ap.error("需要串口设备，或使用 --demo")

    link = SerialLink(SerialTransport(args.port, 115200))
    ctrl = PiController(link, CameraStub(), detect_stub,
                        target=(args.target, args.shape))
    print("主控启动，目标 %s/%s" % (args.target, args.shape))
    ctrl.run()


if __name__ == "__main__":
    main()
