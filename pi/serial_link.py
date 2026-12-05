#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""树莓派 ⇄ 控制板 串口协议实现（ASCII + 二进制两套，同一根线）

一根线跑两种帧，靠**帧头**区分（和板子 TaskLink.c 的做法完全一致）：

    $......\r\n       ASCII 帧：识别、对中、动作回报
    AA 55 ......       二进制帧：扫码那一路（CRC8 校验）

ASCII 帧长这样
--------------
    $STOP,11,7,3,1*2D\r\n
     │    │ │ │ │  └── 校验：$ 之后、* 之前所有字节 XOR，两位大写十六进制
     │    │ │ │ └───── 业务字段（这里：球位）
     │    │ │ └─────── 业务字段（这里：工位号 3）
     │    │ └───────── 业务字段（这里：请求号，Pi 原样回填）
     │    └─────────── 帧序号 1~999，每发一帧 +1
     └──────────────── 帧类型

二进制帧长这样
--------------
    AA 55 | TYPE | SEQ | LEN | PAYLOAD | CRC8
    · CRC8：多项式 0x07、初值 0，覆盖 TYPE..PAYLOAD
    · 例：AA 55 06 03 04 01 05 02 64 FF  = T_QR(a=1,b=5,c=2,conf=100)

本文件里的类
------------
    Message        一条解析好的 ASCII 帧（type / seq / fields）
    SerialTransport 真串口（包 pyserial），只有 write/read/close
    FakeTransport   内存管道，测试和 --demo 用
    SerialLink      链路层：分帧、校验、ACK、重发、心跳、去重

用法::

    link = SerialLink(SerialTransport("/dev/ttyUSB0", 115200))
    link.send_judge(req, True)          # $RSP,seq,req,YES
    for msg in link.poll():             # 收帧（二进制那路走 on_state 回调）
        print(msg.type, msg.seq, msg.fields)
"""
import threading
import time
from collections import OrderedDict

# ---------------- 帧编解码 ----------------

START = "$"
END = "\r\n"
MAX_LEN = 128
PROTO_VER = 1

# 结果码（RSP 帧的 code 字段）
RSP_CODES = ("OK", "PARTIAL", "EMPTY", "TIMEOUT", "CAM", "ABORT")

# ---------------- 二进制协议（V1 扫码那一路，和 ASCII 共用一根线）----------------
# 帧: AA 55 | TYPE | SEQ | LEN | PAYLOAD | CRC8(poly=0x07, 覆盖 TYPE..PAYLOAD)
QR_HEAD = b"\xAA\x55"
QR_MAX_PAYLOAD = 64
T_STATE = 0x20          # 板 → Pi：状态（参数是任务号）
T_QR = 0x06             # Pi → 板：扫码结果，载荷 4 字节 a,b,c,conf

S_AT_TASK = 0x01
S_STOPPED = 0x02
S_SCAN = 0x03
S_RESCAN = 0x04


def crc8(data: bytes) -> int:
    """CRC-8/ATM：多项式 0x07，初值 0"""
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def build_qr_frame(mtype, seq, payload=b""):
    """二进制帧：AA 55 TYPE SEQ LEN PAYLOAD CRC8"""
    body = bytes([mtype & 0xFF, seq & 0xFF, len(payload)]) + bytes(payload)
    return QR_HEAD + body + bytes([crc8(body)])


def build_qr_payload(a, b, c, conf=100):
    """T_QR 的 4 字节载荷：排爆物、救援目标、安置区、置信度"""
    return bytes([int(a) & 0xFF, int(b) & 0xFF, int(c) & 0xFF,
                  int(conf) & 0xFF])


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


def clamp_int(v, lo=-32768, hi=32767):
    """浮点/字符串 → 夹取后的整数（串口不允许 NaN/超范围）"""
    try:
        v = int(round(float(v)))
    except (TypeError, ValueError):
        return 0
    return max(lo, min(hi, v))


def build_result_fields(req_seq, code, items, ver=PROTO_VER):
    """RSP 多点结果帧的字段

    帧: $RSP,<seq>,<req_seq>,<ver>,<code>,<count>,<color>,<x>,<y>,<z>,<conf>...

    items: [(color, x_mm, y_mm, z_mm[, conf])]；坐标按 0.1mm 整数打包
    """
    if code not in RSP_CODES:
        raise ValueError("未知结果码: %s" % code)
    items = list(items or [])
    out = [clamp_int(req_seq, 0, 99999), ver, code, len(items)]
    for it in items:
        color = str(it[0])
        x = it[1] if len(it) > 1 else 0
        y = it[2] if len(it) > 2 else 0
        z = it[3] if len(it) > 3 else 0
        conf = it[4] if len(it) > 4 else 100
        out += [color, clamp_int(x * 10), clamp_int(y * 10),
                clamp_int(z * 10), clamp_int(conf, 0, 100)]
    return out


class Message:
    """一条解析好的 ASCII 帧

    属性
    ----
    type   : 帧类型，如 "STOP" / "RSP" / "DONE"
    seq    : 本帧序号（1~999）
    fields : 业务字段列表（字符串，按逗号切开）
    raw    : 原始文本，调试用

    ``field(i, default)`` 取第 i 个字段，越界返回 default。
    """
    __slots__ = ("type", "seq", "fields", "raw")

    def __init__(self, mtype, seq, fields, raw=""):
        self.type = mtype
        self.seq = seq
        self.fields = fields
        self.raw = raw

    def __repr__(self):
        return "Message(%s, %s, %s)" % (self.type, self.seq, self.fields)

    def field(self, i, default=None):
        """取第 i 个业务字段（字符串）。越界或为空时返回 default。"""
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
    """真串口：pyserial 外面包一层，只暴露 write/read/close。
    
    主循环用 ``read()`` 一次性把缓冲区里的字节全取出来（非阻塞，timeout=0.02），
    交给 SerialLink 去做分帧。"""
    """真实串口"""

    def __init__(self, port, baud=115200, timeout=0.02):
        import serial  # 延迟导入，纯协议测试时不需要 pyserial
        self.port = port
        self.baud = baud
        self.timeout = timeout
        self.ser = serial.Serial(port, baud, timeout=timeout)
        self.reopen_count = 0

    def reopen(self, wait=2.0):
        """串口掉线后重开：USB 拔插/复位后设备会消失几秒，先等它回来。

        返回 True/False。失败不抛异常 —— 由上层决定要不要继续等。
        """
        import serial
        try:
            try:
                self.ser.close()
            except Exception:
                pass
            deadline = time.time() + max(float(wait), 0.0)
            last_err = None
            while True:
                try:
                    self.ser = serial.Serial(self.port, self.baud,
                                             timeout=self.timeout)
                    self.reopen_count += 1
                    return True
                except Exception as e:      # 设备还没回来 / 被别的进程占着
                    last_err = e
                    if time.time() >= deadline:
                        break
                    time.sleep(0.2)
            self.last_error = "重开失败: %s" % last_err
            return False
        except Exception as e:
            self.last_error = "重开异常: %s" % e
            return False

    def write(self, data):
        """写进对端能读到的缓冲区。"""
        """往串口写原始字节。"""
        return self.ser.write(data)

    def read(self, n=4096):
        """把缓冲区里的字节取走（取完就空）。"""
        """读最多 n 字节（非阻塞，没数据返回空）。"""
        return self.ser.read(n)

    def close(self):
        """假串口没有资源要释放，占位而已。"""
        """关串口。"""
        self.ser.close()


class FakeTransport:
    """内存里的假串口：一端写、另一端读（测试 / --demo 用）

    ``make_fake_pair()`` 直接给你一对，A 写的 B 能读到，反过来也一样。
    """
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
    """链路层：把"发一条消息"变成"发一帧 + 等 ACK + 失败重发"

    参数
    ----
    transport    : SerialTransport 或 FakeTransport
    ack_timeout  : 等 ACK 的超时（秒），默认 0.2
    retries      : 没等到 ACK 重发几次，默认 3
    hb_period    : 心跳间隔（秒），默认 0.5
    dead_timeout : 多久没收到任何帧算断链（秒），默认 1.5
    dedup_size   : 去重表大小（对端重发的帧只 ACK 不重复执行）

    对外主要方法
    ------------
    send_judge(req, ok)      回识别结果  → $RSP,seq,req,YES|NO
    send_aim(req, ok)        回对中结果  → $AIM,seq,req,OK|FAIL
    send_arm(axis, spd, ms)  让机械臂转  → $ARM,seq,Y,30,120（5 字段）
    send_qr(a, b, c, conf)   回扫码结果  → 二进制 T_QR
    poll()                   收帧；二进制帧走 on_state 回调
    wait_done(timeout)       等一条 DONE
    start_heartbeat()        起心跳线程
    """
    """收发封装：自动分帧、校验、ACK 重传、心跳"""

    def __init__(self, transport, ack_timeout=0.2, retries=3,
                 hb_period=0.5, dead_timeout=1.5, dedup_size=64):
        self.tr = transport
        self.ack_timeout = ack_timeout
        self.retries = retries
        self.hb_period = hb_period
        self.dead_timeout = dead_timeout
        self.dedup_size = dedup_size

        self.buf = bytearray()
        self.seq = 0
        self.last_rx = time.time()
        self.last_hb = 0.0
        self._pending = []

        # 心跳线程：绝不和 send_reliable 的阻塞绑在一起
        self._tx_lock = threading.Lock()
        self._hb_thread = None
        self._hb_stop = threading.Event()

        # 去重表：重传的帧只 ACK、不重复执行
        self._seen = OrderedDict()
        self.dedup_hits = 0

        # 帧级实时打印（现场看对话用；--trace 打开）
        self.trace = False

        # 收到业务帧就自动回 ACK（V1 板子的 HELLO 握手依赖这个）。
        # 模拟器（stm32_sim）会关掉它，自己决定什么时候 ACK。
        self.auto_ack = True

        self.stats = {"tx": 0, "rx": 0, "crc_err": 0,
                      "timeout": 0, "retry": 0, "dup": 0, "resync": 0,
                      "qr_rx": 0}

        # 二进制那一路（V1 扫码）
        self.qr_seq = 0
        self.on_state = None        # fn(state, arg)：收到 T_STATE 时回调

        # 链路健康：串口掉线（USB 松动/供电跌落）时置位，由主循环处理重连
        self.link_down = False
        self.link_error = ""
        self.reopen_count = 0

    # ---------- 底层 ----------
    def _next_seq(self):
        """下一个 ASCII 帧序号（1~999 循环）。"""
        self.seq = self.seq % 999 + 1
        return self.seq

    def link_is_down(self):
        return self.link_down

    def try_reopen(self, wait=2.0):
        """串口掉线后尝试重开（USB 拔插后设备要几秒才回来）"""
        fn = getattr(self.tr, "reopen", None)
        if fn is None:
            self.link_error = "这个 transport 不支持重开"
            return False
        ok = fn(wait=wait)
        if ok:
            self.buf.clear()
            self._pending = []
            self.last_rx = time.time()
            self.link_down = False
            self.reopen_count += 1
            self.link_error = ""
        else:
            self.link_error = getattr(self.tr, "last_error", "重开失败")
        return ok

    def _drain(self):
        """把串口里现有的字节全部读进 self.buf（不做解析）。"""
        try:
            data = self.tr.read()
        except Exception as e:
            # 串口掉线：不能把异常抛给主循环，标记后由上层重连
            if not self.link_down:
                self.link_error = "%s: %s" % (type(e).__name__, e)
            self.link_down = True
            return
        if data:
            self.buf.extend(data)

    def poll(self):
        """取出所有完整帧，返回 Message 列表（含等待 ACK 期间暂存的）

        同一根线上混着两种帧，**按帧头分发**（和板子 TaskLink.c 的做法一致）：
            AA 55 ...  → 二进制（扫码那一路），走 self.on_state 回调
            $...\\n     → ASCII（STOP / DONE / ACK），返回 Message
        """
        self._drain()
        out = []
        while self.buf:
            # ---- 二进制帧 ----
            if self.buf.startswith(QR_HEAD):
                if len(self.buf) < 5:
                    break
                ln = self.buf[4]
                if ln > QR_MAX_PAYLOAD:
                    del self.buf[0]
                    self.stats["crc_err"] += 1
                    continue
                total = 6 + ln
                if len(self.buf) < total:
                    break
                frame = bytes(self.buf[:total])
                del self.buf[:total]
                if crc8(frame[2:5 + ln]) != frame[5 + ln]:
                    self.stats["crc_err"] += 1
                    continue
                self.stats["rx"] += 1
                self.stats["qr_rx"] += 1
                self.last_rx = time.time()
                self._trace("RX", frame.hex(" ").upper())
                self._on_binary(frame[2], frame[3], frame[5:5 + ln])
                continue

            # ---- ASCII 帧 ----
            if self.buf[0:1] == b"$":
                idx = self.buf.find(b"\n")
                if idx < 0:
                    if len(self.buf) > MAX_LEN * 2:
                        self.buf.clear()
                    break
                line = bytes(self.buf[:idx + 1])
                del self.buf[:idx + 1]

                # 重同步：行里出现第二个 '$' 说明前面是垃圾，从最后一个 '$' 重解
                if line.count(b"$") > 1:
                    line = line[line.rfind(b"$"):]
                    self.stats["resync"] += 1

                if len(line) > MAX_LEN:
                    continue
                msg = parse_line(line)
                if msg is None:
                    if line.strip():
                        self.stats["crc_err"] += 1
                    continue
                self.stats["rx"] += 1
                self.last_rx = time.time()
                if msg.type in ("HB", "ACK", "NAK"):
                    continue
                # 重传的帧：回 ACK 让对端停止重发，但不再交给业务层
                if self._is_dup(msg):
                    self.stats["dup"] += 1
                    self.ack(msg.seq)
                    continue
                # 业务帧：**第一帧就要 ACK**（V1 的 HELLO 握手靠这个）
                if self.auto_ack:
                    self.ack(msg.seq)
                out.append(msg)
                continue

            # ---- 垃圾字节：跳到下一个可能的帧头 ----
            cands = [x for x in (self.buf.find(QR_HEAD), self.buf.find(b"$"))
                     if x >= 0]
            if cands:
                del self.buf[:min(cands)]
            else:
                if len(self.buf) > MAX_LEN * 2:
                    self.buf.clear()
                break
            self.stats["resync"] += 1

        if self._pending:
            out = self._pending + out
            self._pending = []
        return out

    def _on_binary(self, mtype, seq, payload):
        """二进制帧分发：目前只有 T_STATE（板子开始扫码）"""
        if mtype == T_STATE and len(payload) >= 2:
            state = payload[0]
            arg = payload[1] | ((payload[2] << 8) if len(payload) >= 3 else 0)
            if state & 0x80:            # 有符号就转回来（正常用不到）
                arg -= 0x10000
            if self.on_state is not None:
                try:
                    self.on_state(state, arg)
                except Exception as e:
                    print("[link] on_state 回调出错:", e)

    def _is_dup(self, msg):
        """判断这是不是对端重发的帧。
        
        对端没收到 ACK 会重发同一条（type+seq 相同）；
        重发的帧只再 ACK 一次，不重复执行（否则会重复夹取）。"""
        key = (msg.type, msg.seq)
        if key in self._seen:
            return True
        self._seen[key] = True
        while len(self._seen) > self.dedup_size:
            self._seen.popitem(last=False)
        return False

    def clear_dedup(self):
        """清空去重表（重启一轮任务、或对端换了序号时调用）。"""
        self._seen.clear()

    # ---------- 实时打印 ----------
    def _trace(self, direction, text):
        """把一帧原样打到终端（trace 打开时）

        形如::

            12:34:56.789  TX  $RSP,51,7,YES*01
            12:34:56.812  RX  $STOP,12,7,3,1*2D
            12:34:57.001  RX  AA 55 20 04 03 03 00 00 78
        """
        if not self.trace:
            return
        stamp = time.strftime("%H:%M:%S")
        ms = int((time.time() % 1) * 1000)
        print("%s.%03d  %s  %s" % (stamp, ms, direction, text))

    # ---------- 发送 ----------
    def send(self, mtype, *fields):
        """发一条 ASCII 帧（不等 ACK），返回本帧序号。
        
        要保证送达就用 ``send_reliable()``；心跳这种丢了也无所谓的用这个。"""
        seq = self._next_seq()
        frame = build_frame(mtype, seq, fields)
        with self._tx_lock:
            try:
                self.tr.write(frame)
            except Exception as e:
                # 串口掉线：标记后返回，由主循环重连（不能把异常抛给业务层）
                if not self.link_down:
                    self.link_error = "写失败: %s: %s" % (type(e).__name__, e)
                self.link_down = True
                return seq
            self.stats["tx"] += 1
        text = frame.decode("ascii", "replace").strip()
        if not text.startswith("$HB"):
            self._trace("TX", text)
        return seq

    def send_result(self, req_seq, code, items):
        """发 RSP 多点结果帧（带请求号，板子能对上号）"""
        fields = build_result_fields(req_seq, code, items)
        return self.send_reliable("RSP", *fields)

    def send_judge(self, req_seq, ok):
        """识别结果：目标匹配吗（**只表示匹配，不表示对中**）

        帧: $RSP,<seq>,<req_seq>,YES|NO*CC
        """
        return self.send_reliable("RSP", clamp_int(req_seq, 0, 99999),
                                  "YES" if ok else "NO")

    def send_aim(self, req_seq, ok):
        """对中结果：视觉对中完成了吗（和识别结果分开）

        帧: $AIM,<seq>,<req_seq>,OK|FAIL*CC
        板子收到 AIM OK 才去夹；收到 RSP YES 只是"是目标，可以开始对中"。
        """
        return self.send_reliable("AIM", clamp_int(req_seq, 0, 99999),
                                  "OK" if ok else "FAIL")

    def send_arm(self, axis, speed, ms):
        """让板子转一下机械臂（视觉对中用）

        帧: $ARM,<seq>,<轴>,<速度>,<时长ms>*CC
        轴: Y=云台左右 / R=伸缩 / G=夹爪 / L=升降
        速度: -100~100（和板子 Servo 的速度单位一致）
        时长: ms，0 = 立即停
        """
        return self.send_reliable("ARM", str(axis).upper()[:1],
                                  clamp_int(speed, -100, 100),
                                  clamp_int(ms, 0, 20000))

    def wait_done(self, timeout=2.0):
        """等一条 DONE（板子动作做完会发 DONE,seq,OK|FAIL）

        返回 True/False = 成功/失败或超时
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            for msg in self.poll():
                if msg.type == "DONE":
                    return msg.field(0, "").upper() != "FAIL"
            time.sleep(0.005)
        return False

    def send_qr(self, a, b, c, conf=100):
        """V1 用：回扫码结果（二进制 T_QR，载荷 4 字节）

        a=排爆物编号 b=救援目标编号 c=安置区编号 conf=置信度
        """
        self.qr_seq = (self.qr_seq + 1) & 0xFF
        frame = build_qr_frame(T_QR, self.qr_seq,
                               build_qr_payload(a, b, c, conf))
        with self._tx_lock:
            self.tr.write(frame)
            self.stats["tx"] += 1
        return self.qr_seq

    def send_place(self, req_seq, x, y, z, conf=100):
        """发放置坐标（排爆桶位置）—— 桶是容器，不是抓取目标

        帧: $PLACE,<seq>,<req_seq>,<x>,<y>,<z>,<conf>  坐标单位 0.1mm
        """
        fields = [clamp_int(req_seq, 0, 99999),
                  clamp_int(x * 10), clamp_int(y * 10), clamp_int(z * 10),
                  clamp_int(conf, 0, 100)]
        return self.send_reliable("PLACE", *fields)

    def send_clear(self, req_seq, x, y, z, conf=100):
        """发"清场"坐标：安置区环里那颗小球，先拱出去再放圆台

        帧: $CLEAR,<seq>,<req_seq>,<x>,<y>,<z>,<conf>  坐标单位 0.1mm
        """
        fields = [clamp_int(req_seq, 0, 99999),
                  clamp_int(x * 10), clamp_int(y * 10), clamp_int(z * 10),
                  clamp_int(conf, 0, 100)]
        return self.send_reliable("CLEAR", *fields)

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
                    # 等自己 ACK 的这段时间里，对端发来的业务帧也要回 ACK
                    # （V1 板子的 HELLO 每秒重发，不能拖到握手结束才理它）
                    if self.auto_ack:
                        self.ack(msg.seq)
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
        """发一次心跳（$HB,seq）。心跳线程每 hb_period 秒调一次。"""
        now = time.time()
        if now - self.last_hb >= self.hb_period:
            self.send("HB")
            self.last_hb = now

    def start_heartbeat(self):
        """心跳独立线程：send_reliable 阻塞 800ms 时也不会停发"""
        if self._hb_thread is not None:
            return
        self._hb_stop.clear()

        def loop():
            while not self._hb_stop.is_set():
                try:
                    self.heartbeat()
                except Exception:
                    pass
                self._hb_stop.wait(0.05)

        self._hb_thread = threading.Thread(target=loop, daemon=True,
                                           name="hb")
        self._hb_thread.start()

    def stop_heartbeat(self):
        """停掉心跳线程（断开前调用）。"""
        self._hb_stop.set()
        if self._hb_thread is not None:
            self._hb_thread.join(timeout=0.3)
            self._hb_thread = None

    def link_alive(self):
        """最近 dead_timeout 秒内有没有收到过任何帧（判断链路是否还活着）。"""
        return (time.time() - self.last_rx) < self.dead_timeout

    def ack(self, seq):
        """回 ACK：确认收到了对方的第 seq 帧。"""
        self.send("ACK", seq)

    def nak(self, seq, reason="ERR"):
        """明确拒绝（目前 Pi 侧不用，留给板子/调试）"""
        self.send("NAK", seq, reason)
