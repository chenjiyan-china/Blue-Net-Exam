#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视觉节点主程序（V1 协议）。

干两件事：
    M1 扫码   STM32 催 → 我们扫 → 回 T_QR（二进制帧）
    M3/M4     STM32 问"这个是不是目标" → 回 YES/NO（ASCII 帧）

用法
----
    python -m pi_vision.node                       # 接真串口 /dev/serial0
    python -m pi_vision.node --port /dev/ttyUSB0
    python -m pi_vision.node --selftest            # 离线自测，不用硬件

参数
----
--port      串口设备，默认 /dev/serial0
--baud      波特率，默认 115200
--qr-dev    二维码相机，默认取 config.CAM_QR
--task-dev  任务相机，默认取 config.CAM_TASK
--selftest  用假串口 + 两张照片跑一遍完整流程
"""
import argparse
import os
import sys
import time

try:
    from . import config, judge, proto, qr
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from pi_vision import config, judge, proto, qr


# ---------------------------------------------------------------- 相机
class ImageCam:
    """拿一张图片当相机，自测用。"""

    def __init__(self, path):
        import cv2
        self.img = cv2.imread(path)
        if self.img is None:
            raise SystemExit("读不到图片: " + path)

    def read(self):
        return self.img.copy(), time.time()

    def close(self):
        pass


class SerialTransport:
    """真串口。需要 pyserial。"""

    def __init__(self, port, baud=115200):
        import serial
        self.s = serial.Serial(port, baud, timeout=0)

    def read(self, n=256):
        try:
            return self.s.read(n)
        except Exception:
            return b""

    def write(self, data):
        try:
            self.s.write(data)
        except Exception:
            pass

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


# ---------------------------------------------------------------- 节点
class VisionNode:
    def __init__(self, link, cam_qr, cam_task, cfg):
        self.link = link
        self.cam_qr = cam_qr
        self.cam_task = cam_task
        self.cfg = cfg

        self.reader = qr.Reader(budget_ms=qr.VIDEO_BUDGET_MS,
                                votes=config.QR["votes"],
                                window=config.QR["window"])
        self.qr_detail = None      # ("1","3","2")
        self.qr_code = None
        self.scanning = False
        self.scan_t0 = 0.0
        self.frames = 0
        self.log = print

    # ---------- 取帧 ----------
    def frame(self, which="task"):
        cam = self.cam_qr if (which == "qr" and self.cam_qr) else self.cam_task
        if cam is None:
            return None
        fr, _ = cam.read()
        if fr is not None:
            self.frames += 1
        return fr

    # ---------- 扫码 ----------
    def do_scan(self):
        """扫一帧二维码。扫到就发 T_QR 并记住。"""
        fr = self.frame("qr")
        if fr is None:
            return False
        code, detail, info = self.reader.read(fr)
        if not detail:
            return False

        self.qr_detail = detail
        self.qr_code = code
        a, b, c = detail
        seq = self.link.send_qr(int(a), int(b), int(c), 100)
        self.scanning = False
        self.log("[扫码] %s → 已发 T_QR seq=%d" % (code, seq))
        return True

    # ---------- 消息处理 ----------
    def on_bin(self, m):
        if m["type"] != proto.T_STATE:
            return
        state, param = proto.BinParser.state(m)
        if state == proto.S_AT_TASK:
            self.log("[板子] 到达任务点，参数=%d" % param)
        elif state == proto.S_SCAN:
            self.scanning = True
            self.scan_t0 = time.time()
            self.log("[板子] 开始扫码")

    def on_ascii(self, m):
        t = m["type"]
        if t == "STOP":
            # 第一步永远是确认收到
            self.link.ack(m["seq"])
            try:
                req = int(m["fields"][0])
                station = int(m["fields"][1])
                index = int(m["fields"][2]) if len(m["fields"]) > 2 else 0
            except (IndexError, ValueError):
                self.log("[STOP] 字段不全：%s" % m["fields"])
                return

            fr = self.frame("task")
            if fr is None:
                self.link.rsp(req, False)
                self.log("[STOP] 没拿到画面，回 NO")
                return

            ok, info = judge.judge_station(fr, station, self.qr_detail, self.cfg, index)
            seq = self.link.rsp(req, ok)
            self.log("[STOP] 任务点%d 球位%d → %s（RSP seq=%d）"
                     % (station, index, judge.describe(ok, info), seq))

        elif t == "DONE":
            self.log("[板子] 动作结束：%s" % (m["fields"][0] if m["fields"] else ""))

        elif t == "ACK":
            pass        # 板子确认收到我们的帧，不用处理

    # ---------- 主循环 ----------
    def step(self):
        for m in self.link.poll():
            if m["kind"] == "bin":
                self.on_bin(m)
            else:
                self.on_ascii(m)
        if self.scanning:
            self.do_scan()

    def run(self, duration=None, idle_sleep=0.02):
        t0 = time.time()
        try:
            while True:
                self.step()
                if duration and time.time() - t0 > duration:
                    break
                time.sleep(idle_sleep)
        except KeyboardInterrupt:
            self.log("\n退出")


# ---------------------------------------------------------------- 自测
def selftest():
    """假串口 + 两张照片，把 M1 和 M3/M4 各跑一遍。"""
    import cv2

    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    shots = os.path.join(here, "shots")

    qr_img = os.path.join(shots, "WIN_20261115_22_13_51_Pro.jpg")
    zone_img = os.path.join(shots, "微信图片_20261120204017_1705_123.jpg")
    if not (os.path.exists(qr_img) and os.path.exists(zone_img)):
        print("缺少测试图片，跳过自测：%s / %s" % (qr_img, zone_img))
        return False

    ok = fail = 0

    def check(name, cond, extra=""):
        nonlocal ok, fail
        if cond:
            ok += 1
            print("  [OK] %s %s" % (name, extra))
        else:
            fail += 1
            print("  [NG] %s %s" % (name, extra))

    pi, mcu = proto.make_fake_link()
    node = VisionNode(pi, ImageCam(qr_img), ImageCam(zone_img), config.__dict__)
    node.log = lambda *a: None

    print("\n[1] M1 扫码")
    mcu.send_raw(proto.build_bin(proto.T_STATE, 1, bytes([proto.S_AT_TASK, 1, 0])))
    mcu.send_raw(proto.build_bin(proto.T_STATE, 2, bytes([proto.S_SCAN, 0, 0])))
    for _ in range(80):
        node.step()
    got = [m for m in mcu.poll() if m.get("type") == proto.T_QR]
    check("板子收到 T_QR", len(got) >= 1, "共 %d 帧" % len(got))
    if got:
        check("载荷是 1,3,2,100", list(got[0]["payload"]) == [1, 3, 2, 100],
              str(list(got[0]["payload"])))
    check("节点记住了扫码结果", node.qr_detail == ("1", "3", "2"), str(node.qr_detail))

    print("\n[2] M3 识别请求")
    mcu.send_raw(proto.build_ascii("STOP", 11, [7, 3, 2]))
    for _ in range(3):
        node.step()
    back = mcu.poll()
    kinds = [m["type"] for m in back]
    check("回了 ACK", "ACK" in kinds, str(kinds))
    check("回了 RSP", "RSP" in kinds, str(kinds))
    if "RSP" in kinds:
        r = [m for m in back if m["type"] == "RSP"][0]
        check("请求号回填", r["fields"][0] == "7", str(r["fields"]))
        check("结果是 YES 或 NO", r["fields"][1] in ("YES", "NO"), r["fields"][1])

    print("\n[3] 没扫过码就收到停在别的任务点")
    node.qr_detail = None
    mcu.send_raw(proto.build_ascii("STOP", 12, [8, 4, 0]))
    for _ in range(3):
        node.step()
    back = mcu.poll()
    r = [m for m in back if m["type"] == "RSP"]
    check("还是回了 RSP（不会卡住）", len(r) == 1, str([x["type"] for x in back]))
    if r:
        check("没有目标色时回 NO", r[0]["fields"][1] == "NO", r[0]["fields"][1])

    print("\n结果：%d 通过 / %d 失败" % (ok, fail))
    return fail == 0


# ---------------------------------------------------------------- 入口
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="/dev/serial0")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--qr-dev", default=None)
    ap.add_argument("--task-dev", default=None)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        sys.exit(0 if selftest() else 1)

    transport = SerialTransport(args.port, args.baud)
    link = proto.Link(transport, verbose=True)

    from .camera import Camera
    cam_qr = Camera(dict(config.CAM_QR, device=args.qr_dev or config.CAM_QR["device"]), "qr")
    cam_task = Camera(dict(config.CAM_TASK,
                           device=args.task_dev or config.CAM_TASK["device"]), "task")

    node = VisionNode(link, cam_qr, cam_task, config.__dict__)
    print("=" * 50)
    print(" 视觉节点已启动")
    print("   串口: %s @ %d" % (args.port, args.baud))
    print("   扫码相机: %s" % (args.qr_dev or config.CAM_QR["device"]))
    print("   任务相机: %s" % (args.task_dev or config.CAM_TASK["device"]))
    print(" Ctrl+C 退出")
    print("=" * 50)
    node.run()


if __name__ == "__main__":
    main()
