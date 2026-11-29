#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""控制板模拟器（STM32 侧替身）

用途:
  1. 没有硬件时，在电脑/树莓派上模拟控制板，联调树莓派端代码
  2. 作为 STM32 实现的参考行为

单独运行（接真实串口）:
    python stm32_sim.py /dev/ttyUSB0
"""
import sys
import threading
import time

from serial_link import SerialLink, SerialTransport, make_fake_pair


def parse_result(m):
    """解析 RSP 帧 → dict

    两种格式都认：
      V1 短包：  RSP,seq,req_seq,YES|NO          → {"answer": "YES"/"NO"}
      旧的长包： RSP,seq,req_seq,ver,code,count,[color,x,y,z,conf]×count
    """
    try:
        req = int(m.field(0))
        if len(m.fields) == 2:
            ans = m.field(1, "")
            if ans not in ("YES", "NO"):
                return None
            return {"req_seq": req, "answer": ans}

        ver = int(m.field(1))
        code = m.field(2)
        n = int(m.field(3))
        rest = m.fields[4:]
        if len(rest) < n * 5:
            return None
        items = []
        for i in range(n):
            c, x, y, z, conf = rest[i * 5:i * 5 + 5]
            items.append((c, int(x) / 10.0, int(y) / 10.0,
                          int(z) / 10.0, int(conf)))
        return {"req_seq": req, "ver": ver, "code": code, "items": items}
    except (TypeError, ValueError):
        return None


def parse_place(m):
    """解析 PLACE 帧 → dict(req_seq, x, y, z, conf)

    PLACE 字段: req_seq, x, y, z, conf（坐标单位 0.1mm）
    """
    try:
        return {"req_seq": int(m.field(0)),
                "x": int(m.field(1)) / 10.0,
                "y": int(m.field(2)) / 10.0,
                "z": int(m.field(3)) / 10.0,
                "conf": int(m.field(4))}
    except (TypeError, ValueError):
        return None


class McuSim:
    def __init__(self, transport, verbose=True):
        self.link = SerialLink(transport)
        self.verbose = verbose
        self.received = []
        self.results = []           # 解析后的 RSP 结果
        self.places = []            # 解析后的 PLACE（放球点）
        self.clears = []            # 解析后的 CLEAR（安置区清场点）
        self.pi_ready = False       # 收到过 Pi 的 HELLO
        self.arms = []              # 收到的 ARM 指令
        self.aims = []              # 收到的 AIM（对中结果）
        self._arm_done_at = 0.0     # 模拟"动作做完"的时刻
        self.drop_next = 0          # 模拟丢包：>0 时下一条不 ACK
        # 板子自己决定 ACK 时机（要能模拟丢包），所以关掉链路层的自动 ACK
        try:
            self.link.auto_ack = False
        except AttributeError:
            pass
        self.running = False
        self._thread = None

    # ---------- 线程 ----------
    def start(self):
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self.running = False
        if self._thread:
            self._thread.join(timeout=1.0)

    def _loop(self):
        while self.running:
            for m in self.link.poll():
                # 只丢"业务帧"：ACK/NAK/HB 不算（Pi 回给我们的 ACK 不该吃掉丢包次数）
                if self.drop_next > 0 and m.type not in ("HB", "ACK", "NAK"):
                    self.drop_next -= 1
                    if self.verbose:
                        print("[MCU] 模拟丢包，不 ACK:", m.type, m.seq)
                    continue
                if m.type not in ("ACK", "NAK"):
                    self.link.ack(m.seq)
                self.received.append(m)
                if m.type == "HELLO":
                    self.pi_ready = True
                    if self.verbose:
                        print("[MCU] Pi 已就绪（HELLO ver=%s）" % m.field(0))
                if m.type == "PLACE":
                    p = parse_place(m)
                    if p is not None:
                        self.places.append(p)
                        if self.verbose:
                            print("[MCU] PLACE req=%s 放球点 (%.1f, %.1f, %.1f) "
                                  "conf=%d" % (p["req_seq"], p["x"], p["y"],
                                               p["z"], p["conf"]))
                if m.type == "CLEAR":
                    p = parse_place(m)
                    if p is not None:
                        self.clears.append(p)
                        if self.verbose:
                            print("[MCU] CLEAR req=%s 清场点 (%.1f, %.1f, %.1f) "
                                  "conf=%d" % (p["req_seq"], p["x"], p["y"],
                                               p["z"], p["conf"]))
                if m.type == "AIM":
                    aim = {"req_seq": int(m.field(0, 0)),
                           "result": (m.field(1, "") or "").upper()}
                    self.aims.append(aim)
                    if self.verbose:
                        print("[MCU] AIM req=%s -> %s"
                              % (aim["req_seq"], aim["result"]))
                if m.type == "RSP":
                    r = parse_result(m)
                    if r is not None:
                        self.results.append(r)
                        if self.verbose:
                            if "answer" in r:
                                print("[MCU] RSP req=%s -> %s"
                                      % (r["req_seq"], r["answer"]))
                            else:
                                print("[MCU] RSP req=%s code=%s 目标 %d 个: %s"
                                      % (r["req_seq"], r["code"], len(r["items"]),
                                         r["items"]))
                if m.type == "ARM":
                    try:
                        axis = m.field(0, "Y")
                        speed = int(m.field(1, 0))
                        ms = int(m.field(2, 0))
                    except (TypeError, ValueError):
                        axis, speed, ms = "Y", 0, 0
                    self.do_arm(axis, speed, ms)
                if self.verbose:
                    print("[MCU] 收到 %-6s seq=%-3s %s"
                          % (m.type, m.seq, ",".join(m.fields)))
            # 模拟动作做完 -> 回 DONE
            if self._arm_done_at and time.time() >= self._arm_done_at:
                self._arm_done_at = 0.0
                self.send("DONE", "OK")
            self.link.heartbeat()
            time.sleep(0.002)

    # ---------- 主动发送 ----------
    def send(self, mtype, *fields):
        seq = self.link.send(mtype, *fields)
        if self.verbose:
            print("[MCU] 发送 %-6s seq=%s %s"
                  % (mtype, seq, ",".join(str(f) for f in fields)))
        return seq

    def stop_disc(self, req, station=3, obj=0):
        """V1：STOP,seq,请求号,任务点,球位"""
        return self.send("STOP", req, station, obj)

    def request_scan(self):
        """V1：板子要到扫码任务了（二进制 T_STATE）"""
        from serial_link import S_AT_TASK, S_SCAN, build_qr_frame, T_STATE
        f1 = build_qr_frame(T_STATE, 1, bytes([S_AT_TASK, 1, 0]))
        f2 = build_qr_frame(T_STATE, 2, bytes([S_SCAN, 0, 0]))
        self.link.tr.write(f1 + f2)
        if self.verbose:
            print("[MCU] 发送 T_STATE 扫码请求（二进制）")
        return 2

    def do_arm(self, axis, speed, ms):
        """模拟板子执行 ARM 指令（只记时间，不真转）"""
        self.arms.append({"axis": axis, "speed": speed, "ms": ms})
        # 真板子要转 ms 毫秒；仿真里封顶 0.05s，免得测试等 9 秒
        self._arm_done_at = time.time() + min(ms / 1000.0, 0.05)
        if self.verbose:
            print("[MCU] ARM %s %+d %dms" % (axis, speed, ms))
        return len(self.arms)

    def arrived(self):
        return self.send("ARRIVED")

    def done(self, result="OK"):
        return self.send("DONE", result)

    def prep(self, cam="M", uses=1, profile="main"):
        """预热相机（板子应在车移动空档提前发）"""
        return self.send("PREP", cam, uses, profile)


def main():
    if len(sys.argv) < 2:
        print("用法: python stm32_sim.py <串口设备>")
        print("  例: python stm32_sim.py /dev/ttyUSB0")
        return
    sim = McuSim(SerialTransport(sys.argv[1], 115200))
    sim.start()
    print("控制板模拟器已启动，Ctrl+C 退出")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        sim.stop()


if __name__ == "__main__":
    main()
