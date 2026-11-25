#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""假树莓派：在电脑上模拟 Pi 的串口行为，给电控测解析用

不用等真车，插上 USB 转串口就能测：
    电脑(本脚本) ──串口── 控制板

用法
----
    pip install pyserial

    python fake_pi.py --list               # 看看有哪些串口
    python fake_pi.py --port COM5          # 板子发 STOP 我回 RSP + PLACE
    python fake_pi.py --port COM5 --auto   # 不等板子，按剧本自己发一遍

    # Linux/Mac
    python fake_pi.py --port /dev/ttyUSB0

它发什么
--------
    开机      HELLO,<ver>,<caps>          （板子收到就该 ACK）
    收到 STOP RSP,<req>,<ver>,<code>,<n>,<color>,<x>,<y>,<z>,<conf>...
              然后再发 PLACE,<req>,<x>,<y>,<z>,<conf>
    收到 HB  回 ACK

所有坐标都是 0.1mm 整数（1205 = 120.5mm）。
"""
import argparse
import sys
import time

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    print("需要 pyserial：pip install pyserial")
    raise SystemExit(1)

PROTO_VER = 1
MAX_LEN = 160


# ---------------------------------------------------------------- 编解码
def xor_cs(body: bytes) -> int:
    c = 0
    for b in body:
        c ^= b
    return c


def build(mtype, seq, fields=()):
    parts = [mtype, str(seq)] + [str(f) for f in fields]
    body = ",".join(parts)
    return ("$%s*%02X\r\n" % (body, xor_cs(body.encode()))).encode()


def parse(line: bytes):
    """返回 (type, seq, [fields]) 或 None"""
    try:
        s = line.decode("ascii", "ignore").strip()
    except Exception:
        return None
    if not s.startswith("$"):
        return None
    star = s.rfind("*")
    if star < 0:
        return None
    body = s[1:star]
    try:
        want = int(s[star + 1:], 16)
    except ValueError:
        return None
    if xor_cs(body.encode()) != want:
        return None
    parts = body.split(",")
    if len(parts) < 2:
        return None
    try:
        seq = int(parts[1])
    except ValueError:
        return None
    return parts[0], seq, parts[2:]


# ---------------------------------------------------------------- 发送
class Pi:
    def __init__(self, ser, verbose=True):
        self.ser = ser
        self.seq = 0
        self.verbose = verbose

    def log(self, *a):
        if self.verbose:
            print("[Pi]", *a)

    def next_seq(self):
        self.seq = self.seq % 999 + 1
        return self.seq

    def send(self, mtype, *fields):
        seq = self.next_seq()
        frame = build(mtype, seq, fields)
        self.ser.write(frame)
        if self.verbose:
            print("[Pi] ->", frame.decode().strip())
        return seq

    def send_reliable(self, mtype, *fields, retries=3, timeout=0.25):
        """发一帧并等 ACK（和不带回复的板子也能继续，不会卡死）"""
        for _ in range(retries + 1):
            seq = self.send(mtype, *fields)
            if self.wait_ack(seq, timeout):
                return True
            self.log("没等到 ACK，重发…")
        return False

    def wait_ack(self, seq, timeout=0.25):
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self.ser.readline()
            if not line:
                continue
            m = parse(line)
            if not m:
                continue
            mtype, mseq, fields = m
            self.log("<-", line.decode().strip())
            if mtype == "ACK" and fields and fields[0] == str(seq):
                return True
        return False


# ---------------------------------------------------------------- 剧本
def make_rsp(req, items, code="OK"):
    """items = [(color, x_mm, y_mm, z_mm, conf)]"""
    f = [req, PROTO_VER, code, len(items)]
    for color, x, y, z, conf in items:
        f += [color, int(x * 10), int(y * 10), int(z * 10), int(conf)]
    return f


BALLS = [("R", 120.5, 45.0, 34.9, 100),
         ("G", 80.0, 50.5, 34.9, 60),
         ("B", 120.0, 51.0, 34.9, 60)]


def handle_stop(pi, req):
    """板子说"停稳了"，我们回识别结果"""
    pi.log("收到 STOP，工位 %s" % req)
    ok = pi.send_reliable("RSP", *make_rsp(req, BALLS))
    pi.log("RSP", "已送达" if ok else "对方没 ACK（也能继续）")
    # 放球点：桶在车另一侧，坐标是常数
    pi.send_reliable("PLACE", req, 2100, -2150, 650, 100)


def run_auto(pi):
    """不等板子，按剧本发一遍（测解析最省事）"""
    print("\n=== 自动剧本 ===")
    pi.send_reliable("HELLO", PROTO_VER, 1)
    time.sleep(0.5)
    pi.send_reliable("RSP", *make_rsp(1, BALLS))
    time.sleep(0.5)
    pi.send_reliable("PLACE", 1, 2100, -2150, 650, 100)
    time.sleep(0.5)
    pi.send_reliable("RSP", *make_rsp(2, [], code="EMPTY"))
    time.sleep(0.5)
    pi.send_reliable("TASK", "G", "D", "K")      # 扫码结果
    print("=== 剧本结束 ===\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=None)
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--auto", action="store_true", help="不等板子，自己发一遍")
    ap.add_argument("--yes", action="store_true", help="自动回复所有 ACK 请求")
    args = ap.parse_args()

    if args.list:
        for p in list_ports.comports():
            print("%-20s %s" % (p.device, p.description))
        return 0

    if not args.port:
        ap.error("需要 --port（或用 --list 看有哪些）")

    ser = serial.Serial(args.port, args.baud, timeout=0.05)
    pi = Pi(ser)
    print("串口已打开：%s @ %d" % (args.port, args.baud))
    print("Ctrl+C 退出\n")

    try:
        if args.auto:
            run_auto(pi)

        pi.send_reliable("HELLO", PROTO_VER, 1)
        print("已发 HELLO，等板子发 STOP …")

        while True:
            line = ser.readline()
            if not line:
                continue
            m = parse(line)
            if not m:
                if line.strip():
                    print("[Pi] 收到坏帧:", line.strip())
                continue
            mtype, mseq, fields = m
            print("[Pi] <-", line.decode().strip())

            if mtype in ("ACK", "NAK"):
                continue
            # 业务帧一律先 ACK
            pi.send("ACK", mseq)
            if mtype == "STOP":
                handle_stop(pi, fields[0] if fields else 0)
            elif mtype == "HB":
                pass
    except KeyboardInterrupt:
        pass
    finally:
        ser.close()
        print("\n串口已关闭")
    return 0


if __name__ == "__main__":
    sys.exit(main())
