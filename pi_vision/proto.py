"""和 STM32 的串口协议（V1，2026-11-27）。

同一个口上跑两种报文，按帧头分：

    二进制（扫码 M1）    AA 55 | TYPE | SEQ | LEN | PAYLOAD | CRC8
    ASCII（识别 M3/M4）  $TYPE,seq,字段...*XOR\\r\\n

二进制那边的常量（来自 STM32 的 TaskLink.c）：
    0x20  T_STATE   STM32 → Pi   载荷 <Bh>：状态 1 字节 + 参数 2 字节小端
    0x06  T_QR      Pi → STM32   载荷 4 字节：a, b, c, conf
    状态码 0x01 = 到达任务，0x03 = 开始扫码

ASCII 那边的消息（来自 README）：
    STOP,seq,请求号,任务点,球位      STM32 → Pi（M3 球位 1~3，M4 固定 0）
    ACK,seq,对方的seq               双向
    RSP,seq,请求号,YES|NO           Pi → STM32
    DONE,seq,OK|FAIL                STM32 → Pi
"""

import time

# ---------------------------------------------------------------- 常量
HEAD = b"\xAA\x55"

T_STATE = 0x20
T_QR = 0x06

S_AT_TASK = 0x01
S_SCAN = 0x03

TASK_QR = 1
TASK_M3 = 3
TASK_M4 = 4

MAX_SEQ_ASCII = 999


# ---------------------------------------------------------------- 校验
def crc8(data):
    """CRC8：多项式 0x07、初值 0，覆盖 TYPE 到载荷末尾。"""
    c = 0
    for b in data:
        c ^= b
        for _ in range(8):
            if c & 0x80:
                c = ((c << 1) ^ 0x07) & 0xFF
            else:
                c = (c << 1) & 0xFF
    return c


def xor_checksum(text):
    """ASCII 帧的校验：`$` 后、`*` 前所有字节异或。"""
    c = 0
    for ch in text:
        c ^= ord(ch)
    return c


# ---------------------------------------------------------------- 组帧
def build_bin(mtype, seq, payload=b""):
    """组一帧二进制报文。"""
    body = bytes([mtype, seq & 0xFF, len(payload)]) + payload
    return HEAD + body + bytes([crc8(body)])


def build_qr(a, b, c, conf=100, seq=0):
    """扫码结果帧：T_QR，载荷 a b c conf。"""
    return build_bin(T_QR, seq, bytes([int(a), int(b), int(c), int(conf)]))


def build_state_ack(seq=0):
    """Pi 侧一般不发 T_STATE，留着方便回放测试。"""
    return build_bin(T_STATE, seq, bytes([S_AT_TASK, 0, 0]))


def build_ascii(mtype, seq, fields=()):
    """组一帧 ASCII 报文：$TYPE,seq,f1,f2*CC\\r\\n"""
    parts = [mtype, str(seq)]
    parts.extend(str(f) for f in fields)
    body = ",".join(parts)
    return ("$%s*%02X\r\n" % (body, xor_checksum(body))).encode("ascii")


# ---------------------------------------------------------------- 解析
class BinParser:
    """二进制帧解析：喂字节，吐出完整的帧。"""

    def __init__(self):
        self.buf = bytearray()
        self.bad = 0

    def feed(self, data):
        self.buf.extend(data)
        out = []
        while True:
            idx = self.buf.find(HEAD)
            if idx < 0:
                # 没找到帧头，留最后一个字节防止 AA|55 被切断
                if len(self.buf) > 1:
                    del self.buf[:-1]
                break
            if idx:
                del self.buf[:idx]
            if len(self.buf) < 6:          # 头2 + 型1 + 序1 + 长1
                break
            length = self.buf[4]
            total = 2 + 3 + length + 1
            if len(self.buf) < total:
                break
            body = bytes(self.buf[2:5 + length])
            got = self.buf[total - 1]
            if crc8(body) != got:
                self.bad += 1
                del self.buf[:1]           # 丢掉一个字节，重新找帧头
                continue
            out.append({"type": body[0], "seq": body[1],
                        "payload": bytes(self.buf[5:5 + length]),
                        "kind": "bin"})
            del self.buf[:total]
        return out

    @staticmethod
    def state(msg):
        """把 T_STATE 的载荷拆成 (状态码, 参数)。"""
        p = msg["payload"]
        if len(p) < 3:
            return None, None
        return p[0], p[1] | (p[2] << 8)


class AsciiParser:
    """ASCII 帧解析：$TYPE,seq,...*CC\\r\\n"""

    def __init__(self):
        self.buf = bytearray()
        self.bad = 0

    def feed(self, data):
        self.buf.extend(data)
        out = []
        while True:
            start = self.buf.find(b"$")
            end = self.buf.find(b"\r\n")
            if start < 0 or end < 0 or end < start:
                if start < 0 and len(self.buf) > 256:
                    del self.buf[:-1]
                break
            line = bytes(self.buf[start + 1:end]).decode("ascii", "ignore")
            del self.buf[:end + 2]

            if "*" not in line:
                self.bad += 1
                continue
            body, _, cks = line.rpartition("*")
            try:
                want = int(cks, 16)
            except ValueError:
                self.bad += 1
                continue
            if xor_checksum(body) != want:
                self.bad += 1
                continue

            parts = body.split(",")
            out.append({"type": parts[0], "seq": parts[1] if len(parts) > 1 else "",
                        "fields": parts[2:], "kind": "ascii"})
        return out


# ---------------------------------------------------------------- 连接
class Link:
    """把两种解析器合到一个入口，负责收发和帧序号。

    传进来的 transport 只要有 read(n) 和 write(bytes) 就行，
    真串口、假串口、回环都能用。
    """

    def __init__(self, transport=None, reader=None, writer=None, verbose=False):
        # reader / writer 分开给，回环测试时收发用两个独立缓冲
        self.t = transport
        self.r = reader if reader is not None else transport
        self.w = writer if writer is not None else transport
        self.bin = BinParser()
        self.ascii = AsciiParser()
        self.seq = 0
        self.verbose = verbose
        self.rx_bin = 0
        self.rx_ascii = 0

    # ---------- 收 ----------
    def poll(self):
        """把缓冲里的数据都读出来，返回解析好的消息列表。"""
        if self.r is None:
            return []
        data = self.r.read(256)
        if not data:
            return []
        msgs = self.bin.feed(data) + self.ascii.feed(data)
        if self.verbose and msgs:
            for m in msgs:
                print("[rx]", m)
        for m in msgs:
            if m["kind"] == "bin":
                self.rx_bin += 1
            else:
                self.rx_ascii += 1
        return msgs

    # ---------- 发 ----------
    def _next_seq(self):
        self.seq = (self.seq + 1) % (MAX_SEQ_ASCII + 1)
        return self.seq

    def send_raw(self, data):
        if self.verbose:
            print("[tx]", data)
        if self.w is not None:
            self.w.write(data)

    def send_qr(self, a, b, c, conf=100):
        """扫码结果，二进制 T_QR。"""
        seq = self._next_seq() & 0xFF
        self.send_raw(build_qr(a, b, c, conf, seq))
        return seq

    def ack(self, their_seq):
        """确认收到对方的某一帧。"""
        seq = self._next_seq()
        self.send_raw(build_ascii("ACK", seq, [their_seq]))
        return seq

    def rsp(self, request_id, yes):
        """回答识别请求：YES 或 NO。"""
        seq = self._next_seq()
        self.send_raw(build_ascii("RSP", seq, [request_id, "YES" if yes else "NO"]))
        return seq

    def done(self, ok=True):
        seq = self._next_seq()
        self.send_raw(build_ascii("DONE", seq, ["OK" if ok else "FAIL"]))
        return seq


# ---------------------------------------------------------------- 测试用
class Loopback:
    """假串口：写进去的马上能读出来，用来离线联调。"""

    def __init__(self):
        self.buf = bytearray()

    def write(self, data):
        self.buf.extend(data)

    def read(self, n=256):
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out


def make_fake_link():
    """造两个连在一起的 Link：一个当 Pi，一个当 STM32。"""
    to_mcu, to_pi = Loopback(), Loopback()
    pi = Link(reader=to_pi, writer=to_mcu)     # Pi 读 to_pi、写 to_mcu
    mcu = Link(reader=to_mcu, writer=to_pi)    # MCU 反过来
    return pi, mcu


# ---------------------------------------------------------------- 自测
def selftest():
    """用 README 里的真实抓包验证 CRC 和解析。"""
    ok = fail = 0

    def check(name, cond, extra=""):
        nonlocal ok, fail
        if cond:
            ok += 1
            print("  [OK] %s %s" % (name, extra))
        else:
            fail += 1
            print("  [NG] %s %s" % (name, extra))

    print("\n[1] CRC8 对照 STM32 抓包")
    # AA 55 20 01 03 01 01 00 1D
    frame1 = bytes.fromhex("AA55200103010100 1D".replace(" ", ""))
    check("T_STATE 帧校验通过",
          crc8(frame1[2:-1]) == frame1[-1], "crc=%02X" % crc8(frame1[2:-1]))
    # AA 55 06 03 04 01 05 02 64 FF
    frame2 = bytes.fromhex("AA5506030401050264FF")
    check("T_QR 帧校验通过",
          crc8(frame2[2:-1]) == frame2[-1], "crc=%02X" % crc8(frame2[2:-1]))

    print("\n[2] 二进制解析")
    p = BinParser()
    msgs = p.feed(frame1 + frame2)
    check("解析出 2 帧", len(msgs) == 2, str(len(msgs)))
    if len(msgs) == 2:
        st, param = BinParser.state(msgs[0])
        check("第一帧是 T_STATE", msgs[0]["type"] == T_STATE)
        check("状态码和参数", (st, param) == (S_AT_TASK, 1), "%s/%s" % (st, param))
        check("第二帧是 T_QR", msgs[1]["type"] == T_QR)
        check("二维码载荷", list(msgs[1]["payload"]) == [1, 5, 2, 100],
              str(list(msgs[1]["payload"])))

    print("\n[3] 分两次喂（模拟串口分片）")
    p2 = BinParser()
    check("喂一半没输出", len(p2.feed(frame1[:4])) == 0)
    check("喂完能解出来", len(p2.feed(frame1[4:])) == 1)

    print("\n[4] CRC 错误要能丢掉")
    bad = bytearray(frame2)
    bad[-1] ^= 0xFF
    p3 = BinParser()
    check("坏帧不产出", len(p3.feed(bytes(bad))) == 0)
    check("记了一次错误", p3.bad == 1)

    print("\n[5] ASCII 对照 README 抓包")
    # $STOP,11,7,3,2*2E
    check("STOP 校验", xor_checksum("STOP,11,7,3,2") == 0x2E,
          "%02X" % xor_checksum("STOP,11,7,3,2"))
    a = AsciiParser()
    got = a.feed(b"$STOP,11,7,3,2*2E\r\n")
    check("解析 STOP", len(got) == 1 and got[0]["type"] == "STOP")
    if got:
        check("字段", got[0]["fields"] == ["7", "3", "2"], str(got[0]["fields"]))

    print("\n[6] 组帧能被自己解析回来")
    a2 = AsciiParser()
    got = a2.feed(build_ascii("RSP", 51, [7, "YES"]))
    check("RSP 往返", got and got[0]["fields"] == ["7", "YES"], str(got))

    print("\n[7] 回环：Pi 发码，MCU 收到")
    pi, mcu = make_fake_link()
    pi.send_qr(1, 5, 2)
    m = mcu.poll()
    check("MCU 收到 T_QR", len(m) == 1 and m[0]["type"] == T_QR,
          str(m[0]["payload"]) if m else "无")

    print("\n[8] 回环：MCU 请求，Pi 回 ACK+RSP")
    mcu.send_raw(build_ascii("STOP", 11, [7, 3, 2]))
    msgs = pi.poll()
    check("Pi 收到 STOP", len(msgs) == 1)
    if msgs:
        req = int(msgs[0]["fields"][0])
        pi.ack(msgs[0]["seq"])
        pi.rsp(req, True)
    back = mcu.poll()
    types = [x["type"] for x in back]
    check("MCU 收到 ACK 和 RSP", types == ["ACK", "RSP"], str(types))
    if len(back) == 2:
        check("RSP 的请求号对得上", back[1]["fields"][0] == "7")
        check("RSP 是 YES", back[1]["fields"][1] == "YES")

    print("\n结果：%d 通过 / %d 失败" % (ok, fail))
    return fail == 0


if __name__ == "__main__":
    import sys
    sys.exit(0 if selftest() else 1)
