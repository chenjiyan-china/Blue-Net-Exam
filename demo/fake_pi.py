#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""假树莓派 v1.5 —— 插上 USB 转串口就能测板子的串口代码

它扮演 Pi，按 v1.5 协议跟板子对话：

    板子发 T_STATE(S_SCAN)  → 它回二进制 T_QR
    板子发 STOP             → 它回 ACK + RSP,YES/NO（不再发坐标）
    板子发 ARM              → 它等 DONE，然后再发下一步

用法
----
    pip install pyserial

    python fake_pi.py --list                 看串口
    python fake_pi.py --port COM5            被动应答（推荐）
    python fake_pi.py --port COM5 --yes      不管画面，STOP 一律回 YES
    python fake_pi.py --port COM5 --center   回 YES 之前先发两次 ARM（测对中流程）

三种模式的区别
--------------
    默认      ：前两次 STOP 回 YES，之后回 NO（模拟"第 2 颗才匹配"）
    --yes     ：一律 YES
    --center  ：回 YES 之前先发 ARM → 等 DONE → 再发一次 ARM → 等 DONE → 再回 YES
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

# ---------------- 协议常量 ----------------
QR_HEAD = b"\xAA\x55"
T_STATE, T_QR = 0x20, 0x06
S_AT_TASK, S_SCAN = 0x01, 0x03


def crc8(data):
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def xor_cs(body):
    c = 0
    for ch in body.encode("ascii", "ignore"):
        c ^= ch
    return c


def build_ascii(mtype, seq, fields=()):
    parts = [mtype, str(seq)] + [str(f) for f in fields]
    body = ",".join(parts)
    return ("$%s*%02X\r\n" % (body, xor_cs(body))).encode("ascii")


def build_bin(mtype, seq, payload=b""):
    body = bytes([mtype & 0xFF, seq & 0xFF, len(payload)]) + bytes(payload)
    return QR_HEAD + body + bytes([crc8(body)])


class FakePi:
    def __init__(self, ser, mode="normal", verbose=True):
        self.ser = ser
        self.mode = mode
        self.verbose = verbose
        self.seq = 0
        self.qr_seq = 0
        self.buf = bytearray()
        self.stops = 0
        self.qr_sent = 0

    # ---------- 底层 ----------
    def log(self, *a):
        if self.verbose:
            print("[Pi]", *a)

    def write(self, data):
        self.ser.write(data)
        if self.verbose:
            print("[Pi] ->", " ".join("%02X" % b for b in data)
                  if data[:2] == QR_HEAD else data.decode("ascii", "replace").strip())

    def next_seq(self):
        self.seq = self.seq % 999 + 1
        return self.seq

    def send(self, mtype, *fields):
        seq = self.next_seq()
        self.write(build_ascii(mtype, seq, fields))
        return seq

    def send_qr(self, a, b, c, conf=100):
        self.qr_seq = (self.qr_seq + 1) & 0xFF
        self.write(build_bin(T_QR, self.qr_seq, bytes([a, b, c, conf])))
        self.qr_sent += 1

    # ---------- 收帧（两种帧头都认）----------
    def feed(self, data):
        self.buf += data
        frames = []
        while self.buf:
            if self.buf.startswith(QR_HEAD):
                if len(self.buf) < 5:
                    break
                ln = self.buf[4]
                if len(self.buf) < 6 + ln:
                    break
                frame = bytes(self.buf[:6 + ln])
                del self.buf[:6 + ln]
                if crc8(frame[2:5 + ln]) != frame[5 + ln]:
                    self.log("二进制帧 CRC 错")
                    continue
                frames.append(("BIN", frame[2], frame[3], frame[5:5 + ln]))
                continue
            if self.buf[0:1] == b"$":
                idx = self.buf.find(b"\n")
                if idx < 0:
                    break
                line = bytes(self.buf[:idx + 1]).decode("ascii", "replace")
                del self.buf[:idx + 1]
                frames.append(("ASCII", line.strip(), None, None))
                continue
            del self.buf[0]
        return frames

    @staticmethod
    def parse_ascii(line):
        """$TYPE,seq,f1,f2*CC -> (type, seq, [fields]) 或 None"""
        if not line.startswith("$"):
            return None
        star = line.rfind("*")
        if star < 0:
            return None
        body = line[1:star]
        try:
            want = int(line[star + 1:], 16)
        except ValueError:
            return None
        if xor_cs(body) != want:
            return None
        parts = body.split(",")
        if len(parts) < 2:
            return None
        try:
            seq = int(parts[1])
        except ValueError:
            return None
        return parts[0], seq, parts[2:]

    # ---------- 业务 ----------
    def handle(self, kind, a, b, c):
        if kind == "BIN":
            ttype, _seq, payload = a, b, c
            if ttype == T_STATE and len(payload) >= 2:
                state = payload[0]
                self.log("收到 T_STATE state=0x%02X arg=%d"
                         % (state, payload[1] | (payload[2] << 8 if len(payload) > 2 else 0)))
                if state == S_SCAN:
                    self.log("→ 回 T_QR（模拟扫到 1+5+2）")
                    self.send_qr(1, 5, 2, 100)
            return

        m = self.parse_ascii(a)
        if m is None:
            self.log("坏帧:", a)
            return
        mtype, seq, fields = m
        self.log("收到 %-5s seq=%s %s" % (mtype, seq, ",".join(fields)))

        if mtype in ("ACK", "NAK", "HB"):
            return

        # 板子发来的业务帧先 ACK
        self.send("ACK", seq)

        if mtype == "DONE":
            return

        if mtype == "STOP":
            self.stops += 1
            req = int(fields[0]) if fields else 0
            station = int(fields[1]) if len(fields) > 1 else 3
            want_yes = (self.mode == "yes") or (self.mode == "normal" and self.stops <= 2)
            self.log("→ RSP %s（只表示是不是目标）"
                     % ("YES" if want_yes else "NO"))
            self.send("RSP", req, "YES" if want_yes else "NO")
            if not want_yes:
                return                      # 不是目标就不对中，也不发 AIM

            aimed = True
            if self.mode == "center":
                aimed = self.center_steps()
            self.log("→ AIM %s（对中结果）" % ("OK" if aimed else "FAIL"))
            self.send("AIM", req, "OK" if aimed else "FAIL")

    def center_steps(self):
        for ms in (120, 60):
            self.log("→ ARM 云台 %dms（等 DONE）" % ms)
            self.send("ARM", "Y", 30, ms)
            if not self.wait_done(2.0):
                self.log("  没等到 DONE（板子可能还没实现 ARM）")

    def wait_done(self, timeout=2.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            data = self.ser.read(256)
            if not data:
                continue
            for kind, a, b, c in self.feed(data):
                if kind == "ASCII":
                    m = self.parse_ascii(a)
                    if m and m[0] == "DONE":
                        self.log("  <- DONE %s" % (m[2][0] if m[2] else ""))
                        return m[2][0].upper() != "FAIL"
                else:
                    self.handle(kind, a, b, c)
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=None)
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--yes", action="store_true", help="STOP 一律回 YES")
    ap.add_argument("--center", action="store_true",
                    help="回 YES 前先发两次 ARM（测对中流程）")
    args = ap.parse_args()

    if args.list:
        for p in list_ports.comports():
            print("%-20s %s" % (p.device, p.description))
        return 0
    if not args.port:
        ap.error("需要 --port（先用 --list 看有哪些）")

    mode = "yes" if args.yes else ("center" if args.center else "normal")
    ser = serial.Serial(args.port, args.baud, timeout=0.05)
    pi = FakePi(ser, mode=mode)
    print("串口已打开 %s @ %d，模式=%s，Ctrl+C 退出\n" % (args.port, args.baud, mode))
    print("等板子发 T_STATE（扫码）或 STOP（识别）…\n")

    try:
        while True:
            data = ser.read(256)
            if not data:
                continue
            for kind, a, b, c in pi.feed(data):
                pi.handle(kind, a, b, c)
    except KeyboardInterrupt:
        pass
    finally:
        ser.close()
        print("\n关闭。共回复 STOP %d 次，发出 T_QR %d 帧" % (pi.stops, pi.qr_sent))
    return 0


if __name__ == "__main__":
    sys.exit(main())
