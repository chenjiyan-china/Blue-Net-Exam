#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""树莓派端主控：串口状态机 + 视觉决策

真机运行:
    python pi_main.py /dev/serial0 --target R --shape F

仿真运行（不需要硬件）:
    python pi_main.py --demo
"""
import argparse
import os
import sys
import time

from serial_link import SerialLink, SerialTransport, make_fake_pair

# 演示用的控制板模拟器在 ../sim 下，把路径加进来，
# 否则 `python pi_main.py --demo` 会报 No module named 'stm32_sim'
_SIM_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sim"))
if os.path.isdir(_SIM_DIR) and _SIM_DIR not in sys.path:
    sys.path.insert(0, _SIM_DIR)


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
                 verbose=True, lease=None):
        self.link = link
        self.camera = camera
        self.lease = lease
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

        if m.type == "PREP":
            # 预热相机：不阻塞，任务来了直接用热流
            cam = m.field(0, "M")
            uses = m.field(1, "1")
            prof = m.field(2, "main")
            try:
                uses = int(uses)
            except ValueError:
                uses = 1
            self.log("预热相机 cam=%s uses=%d profile=%s" % (cam, uses, prof))
            if self.lease is not None:
                self.lease.warm(uses=uses, profile=prof)
            return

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

    def _grab(self):
        """取一帧：有租约就走热流（省 1.5s 开相机时间），否则用传进来的相机"""
        if self.lease is not None:
            h = self.lease.acquire(wait_s=1.5)
            if h is None:
                self.log("租约没就绪，回退到直连相机")
                return self.camera.grab() if self.camera else None
            ok, frame = h.read()
            h.release()
            return frame if ok else None
        return self.camera.grab() if self.camera else None

    def on_stop(self, idx):
        """圆盘停稳：拍一帧 -> 判定 -> RSP 多点结果帧"""
        self.state = "DETECT"
        frame = self._grab()
        det = self.detect(frame) if frame is not None else None
        req = int(idx) if str(idx).isdigit() else 0

        if det is None:
            self.log("工位 %s：没检测到物体 -> RSP EMPTY" % idx)
            self.link.send_result(req, "EMPTY", [])
            self.state = "WAIT_STOP"
            return

        color, shape, cx, cy = det
        x, y = pixel_to_mm(cx, cy)

        if color != self.target_color:
            # 看到了但不是目标：如实上报，判定交给板子
            self.log("工位 %s：看到 %s/%s，不是目标 -> RSP OK(1 项, conf=0)"
                     % (idx, color, shape))
            self.link.send_result(req, "OK", [(color, x, y, 30.0, 0)])
            self.state = "WAIT_STOP"
            return

        self.log("工位 %s：命中 %s/%s -> RSP (%.1f, %.1f)" %
                 (idx, color, shape, x, y))
        ok, _ = self.link.send_result(req, "OK", [(color, x, y, 30.0, 100)])
        self.state = "WAIT_DONE" if ok else "WAIT_STOP"

    def run(self, duration=None):
        t0 = time.time()
        self.link.start_heartbeat()      # 心跳独立线程
        try:
            while True:
                self.step()
                if duration and time.time() - t0 > duration:
                    break
        except KeyboardInterrupt:
            pass
        finally:
            self.link.stop_heartbeat()


# ---------------- 坐标转换（占位）----------------
def pixel_to_mm(cx, cy):
    """真机上换成单应矩阵变换"""
    return cx * 0.5, cy * 0.5


# ---------------- 演示 ----------------
def demo():
    try:
        # 这个模块在 ../sim 下（运行时已把该目录加进 sys.path，见文件顶部）。
        # 静态检查器按"同目录"找当然找不到，所以显式忽略这条导入告警。
        from stm32_sim import McuSim  # type: ignore[import-not-found]
    except ImportError:
        print("找不到 stm32_sim（应该在 car/sim/ 下）")
        print("检查目录结构，或直接 cd 到 sim/ 里跑 test_protocol.py")
        return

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
    # 1.5) 提前预热相机（模拟板子在移动空档发 PREP）
    mcu.prep("M", 2, "color")
    pump(0.2)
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
    ap.add_argument("--lease", action="store_true",
                    help="启用相机租约（PREP 预热 + 热流复用）")
    ap.add_argument("--cam-dev", default=None,
                    help="相机设备（默认按 --cam-role 从 camera_conf 取）")
    ap.add_argument("--cam-role", default="color", choices=["color", "qr"],
                    help="用哪台相机做识别")
    ap.add_argument("--profile", default="color", help="相机档位 main/color/qr")
    args = ap.parse_args()

    if args.demo:
        demo()
        return

    if not args.port:
        ap.error("需要串口设备，或使用 --demo")

    lease = None
    if args.lease:
        from camera_lease import CameraLease
        cam_dev = args.cam_dev
        if cam_dev is None:
            try:
                from camera_conf import device_for
                cam_dev = device_for(args.cam_role)
            except Exception:
                cam_dev = "/dev/video0"
        lease = CameraLease(cam_dev, profile=args.profile, verbose=True)
        print("相机租约：%s (档位 %s)" % (cam_dev, args.profile))

    link = SerialLink(SerialTransport(args.port, 115200))
    ctrl = PiController(link, CameraStub(), detect_stub,
                        target=(args.target, args.shape), lease=lease)
    print("主控启动，目标 %s/%s，租约 %s"
          % (args.target, args.shape, "开" if lease else "关"))
    ctrl.run()


if __name__ == "__main__":
    main()
