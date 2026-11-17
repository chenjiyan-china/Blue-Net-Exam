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


class McuSim:
    def __init__(self, transport, verbose=True):
        self.link = SerialLink(transport)
        self.verbose = verbose
        self.received = []
        self.drop_next = 0          # 模拟丢包：>0 时下一条不 ACK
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
                if self.drop_next > 0 and m.type != "HB":
                    self.drop_next -= 1
                    if self.verbose:
                        print("[MCU] 模拟丢包，不 ACK:", m.type, m.seq)
                    continue
                if m.type not in ("ACK", "NAK"):
                    self.link.ack(m.seq)
                self.received.append(m)
                if self.verbose:
                    print("[MCU] 收到 %-6s seq=%-3s %s"
                          % (m.type, m.seq, ",".join(m.fields)))
            self.link.heartbeat()
            time.sleep(0.002)

    # ---------- 主动发送 ----------
    def send(self, mtype, *fields):
        seq = self.link.send(mtype, *fields)
        if self.verbose:
            print("[MCU] 发送 %-6s seq=%s %s"
                  % (mtype, seq, ",".join(str(f) for f in fields)))
        return seq

    def stop_disc(self, idx):
        """圆盘停稳"""
        return self.send("STOP", idx)

    def arrived(self):
        return self.send("ARRIVED")

    def done(self, result="OK"):
        return self.send("DONE", result)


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
