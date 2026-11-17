#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""树莓派 ⇄ 控制板 串口协议实现

用法:
    from serial_link import SerialLink, SerialTransport, make_fake_pair

    link = SerialLink(SerialTransport("/dev/serial0", 115200))
    ok, seq = link.send_reliable("GRAB", "120.5", "45.0", "30.0", "R")

    for msg in link.poll():
        print(msg.type, msg.seq, msg.fields)
"""
import time

# ---------------- 帧编解码 ----------------

START = "$"
END = "\r\n"
MAX_LEN = 128


def checksum(payload: bytes) -> int:
    """XOR 校验"""
    c = 0
    for b in payload:
        c ^= b
    return c


def build_frame(mtype, seq, fields=()):
    """$TYPE,seq,f1,f2*CC\\r\\n"""
    parts = [mtype, str(seq)]
    parts.extend(str(f) for f in fields)
    body = ",".join(parts)
    cs = checksum(body.encode("ascii"))
    return ("$%s*%02X%s" % (body, cs, END)).encode("ascii")


class Message:
    __slots__ = ("type", "seq", "fields", "raw")

    def __init__(self, mtype, seq, fields, raw=""):
        self.type = mtype
        self.seq = seq
        self.fields = fields
        self.raw = raw

    def __repr__(self):
        return "Message(%s, %s, %s)" % (self.type, self.seq, self.fields)

    def field(self, i, default=None):
        return self.fields[i] if len(self.fields) > i else default


def parse_line(line):
    """解析一行（含 $ 和 *CC），失败返回 None"""
    try:
        s = line.decode("ascii").strip()
    except UnicodeDecodeError:
        return None

    if not s.startswith(START):
        return None
    star = s.rfind("*")
    if star < 0:
        return None

    body = s[1:star]
    try:
        want = int(s[star + 1:], 16)
    except ValueError:
        return None

    if checksum(body.encode("ascii")) != want:
        return None

    parts = body.split(",")
    if len(parts) < 2:
        return None
    try:
        seq = int(parts[1])
    except ValueError:
        return None

    return Message(parts[0], parts[1], parts[2:], raw=s)


# ---------------- 传输层 ----------------

class SerialTransport:
    """真实串口"""

    def __init__(self, port, baud=115200, timeout=0.02):
        import serial  # 延迟导入，纯协议测试时不需要 pyserial
        self.ser = serial.Serial(port, baud, timeout=timeout)

    def write(self, data):
        return self.ser.write(data)

    def read(self, n=4096):
        return self.ser.read(n)

    def close(self):
        self.ser.close()


class FakeTransport:
    """内存管道，用于自测"""

    def __init__(self, rx, tx):
        self.rx = rx
        self.tx = tx

    def write(self, data):
        self.tx.extend(data)
        return len(data)

    def read(self, n=4096):
        if not self.rx:
            return b""
        n = min(n, len(self.rx))
        out = bytes(self.rx[:n])
        del self.rx[:n]
        return out

    def close(self):
        pass


def make_fake_pair():
    """返回 (A端, B端)，A 发的 B 能读到"""
    a2b = bytearray()
    b2a = bytearray()
    return FakeTransport(a2b, b2a), FakeTransport(b2a, a2b)


# ---------------- 链路层 ----------------

class SerialLink:
    """收发封装：自动分帧、校验、ACK 重传、心跳"""

    def __init__(self, transport, ack_timeout=0.2, retries=3,
                 hb_period=0.5, dead_timeout=1.5):
        self.tr = transport
        self.ack_timeout = ack_timeout
        self.retries = retries
        self.hb_period = hb_period
        self.dead_timeout = dead_timeout

        self.buf = bytearray()
        self.seq = 0
        self.last_rx = time.time()
        self.last_hb = 0.0
        self._pending = []

        self.stats = {"tx": 0, "rx": 0, "crc_err": 0,
                      "timeout": 0, "retry": 0}

    # ---------- 底层 ----------
    def _next_seq(self):
        self.seq = self.seq % 999 + 1
        return self.seq

    def _drain(self):
        data = self.tr.read()
        if data:
            self.buf.extend(data)

    def poll(self):
        """取出所有完整帧，返回 Message 列表（含等待 ACK 期间暂存的）"""
        self._drain()
        out = []
        while True:
            idx = self.buf.find(b"\n")
            if idx < 0:
                if len(self.buf) > MAX_LEN * 2:
                    self.buf.clear()
                break
            line = bytes(self.buf[:idx + 1])
            del self.buf[:idx + 1]
            if len(line) > MAX_LEN:
                continue
            msg = parse_line(line)
            if msg is None:
                if line.strip():
                    self.stats["crc_err"] += 1
                continue
            self.stats["rx"] += 1
            self.last_rx = time.time()
            if msg.type not in ("HB", "ACK", "NAK"):
                out.append(msg)

        if self._pending:
            out = self._pending + out
            self._pending = []
        return out

    # ---------- 发送 ----------
    def send(self, mtype, *fields):
        seq = self._next_seq()
        self.tr.write(build_frame(mtype, seq, fields))
        self.stats["tx"] += 1
        return seq

    def wait_ack(self, seq, timeout=None):
        """等 ACK；True=收到，False=超时，None=收到 NAK"""
        timeout = self.ack_timeout if timeout is None else timeout
        deadline = time.time() + timeout
        while time.time() < deadline:
            self._drain()
            while True:
                idx = self.buf.find(b"\n")
                if idx < 0:
                    break
                line = bytes(self.buf[:idx + 1])
                del self.buf[:idx + 1]
                msg = parse_line(line)
                if msg is None:
                    self.stats["crc_err"] += 1
                    continue
                self.last_rx = time.time()
                if msg.type == "ACK" and msg.field(0) == str(seq):
                    return True
                if msg.type == "NAK" and msg.field(0) == str(seq):
                    return None
                if msg.type not in ("HB",):
                    self._pending.append(msg)
            time.sleep(0.002)
        return False

    def send_reliable(self, mtype, *fields):
        """发一帧并等 ACK，失败重传；返回 (ok, seq)"""
        seq = 0
        for _ in range(self.retries + 1):
            seq = self.send(mtype, *fields)
            r = self.wait_ack(seq)
            if r is True:
                return True, seq
            if r is None:
                return False, seq
            self.stats["retry"] += 1
        self.stats["timeout"] += 1
        return False, seq

    # ---------- 心跳 ----------
    def heartbeat(self):
        now = time.time()
        if now - self.last_hb >= self.hb_period:
            self.send("HB")
            self.last_hb = now

    def link_alive(self):
        return (time.time() - self.last_rx) < self.dead_timeout

    def ack(self, seq):
        self.send("ACK", seq)
