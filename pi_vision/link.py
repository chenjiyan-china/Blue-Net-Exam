"""link.py —— 串口协议 v2：编解码 + 后台收线程

帧格式:  AA 55 | TYPE | SEQ | LEN | PAYLOAD | CRC8(poly=0x07, 覆盖 TYPE..PAYLOAD)
所有多字节整数小端有符号。
"""

import struct
import threading
import time

HEAD = b"\xAA\x55"
MAX_PAYLOAD = 64

# 主控 -> 视觉
T_STATE, T_TIME_SYNC, T_SET_PARAM = 0x20, 0x21, 0x22
# 视觉 -> 主控
T_READY, T_TRACK, T_DETECT, T_EVENT, T_HB, T_QR = 0x01, 0x02, 0x03, 0x04, 0x05, 0x06

S_AT_TASK, S_STOPPED, S_SCAN, S_RESCAN = 0x01, 0x02, 0x03, 0x04
S_ARM_MOVING, S_GRAB_DONE, S_RESET, S_ESTOP = 0x05, 0x06, 0x07, 0x08

TASK_QR, TASK_BOMB, TASK_TURNTABLE, TASK_PLACE, TASK_RAMP, TASK_FINISH = 1, 2, 3, 4, 5, 6

# DETECT.status
ST_OK, ST_NOT_FOUND, ST_LOW_CONF, ST_MULTI, ST_OUT_RANGE = 0, 1, 2, 3, 4

# EVENT
EV_QR_OK, EV_QR_FAIL, EV_TARGET_LOST, EV_CALIB_STALE = 0, 1, 2, 3


def crc8(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def build(ttype: int, seq: int, payload: bytes = b"") -> bytes:
    body = bytes([ttype, seq, len(payload)]) + payload
    return HEAD + body + bytes([crc8(body)])


class Parser:
    """流式解析，自动跳过垃圾字节"""

    def __init__(self):
        self.buf = bytearray()
        self.bad = 0

    def feed(self, data: bytes):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(HEAD)
            if i < 0:
                del self.buf[: max(0, len(self.buf) - 1)]
                break
            if i:
                del self.buf[:i]
            if len(self.buf) < 5:
                break
            ln = self.buf[4]
            if ln > MAX_PAYLOAD:
                del self.buf[0]
                self.bad += 1
                continue
            total = 6 + ln
            if len(self.buf) < total:
                break
            body = bytes(self.buf[2:5 + ln])
            if crc8(body) != self.buf[5 + ln]:
                del self.buf[0]
                self.bad += 1
                continue
            out.append((self.buf[2], self.buf[3], bytes(self.buf[5:5 + ln])))
            del self.buf[:total]
        return out


class SerialLink:
    """后台线程收数据，回调形式交给上层；发送是同步写（帧很短，不会阻塞）"""

    def __init__(self, port, baud=115200, timeout=0.02):
        import serial  # 延迟导入，便于无串口环境跑自测
        self.ser = serial.Serial(port, baud, timeout=timeout)
        self.parser = Parser()
        self.seq = 0
        self._alive = True
        self.on_state = None       # fn(state, arg)
        self.on_param = None       # fn(param_id, value)
        self.on_sync = None        # fn(master_ms)
        self._t = threading.Thread(target=self._rx_loop, daemon=True)
        self._t.start()

    # ---------------- 接收 ----------------
    def _rx_loop(self):
        while self._alive:
            try:
                data = self.ser.read(256)
            except Exception:
                time.sleep(0.05)
                continue
            if not data:
                continue
            for ttype, _seq, payload in self.parser.feed(data):
                try:
                    self._dispatch(ttype, payload)
                except Exception as e:      # 解析出错不能弄死线程
                    print("[link] dispatch error:", e)

    def _dispatch(self, ttype, p):
        if ttype == T_STATE and len(p) >= 3:
            state = p[0]
            arg = struct.unpack_from("<h", p, 1)[0]
            if self.on_state:
                self.on_state(state, arg)
        elif ttype == T_SET_PARAM and len(p) >= 3:
            if self.on_param:
                self.on_param(p[0], struct.unpack_from("<h", p, 1)[0])
        elif ttype == T_TIME_SYNC and len(p) >= 4:
            if self.on_sync:
                self.on_sync(struct.unpack_from("<I", p)[0])

    # ---------------- 发送 ----------------
    def _send(self, ttype, payload=b""):
        self.seq = (self.seq + 1) & 0xFF
        try:
            self.ser.write(build(ttype, self.seq, payload))
        except Exception as e:
            print("[link] write error:", e)

    def send_ready(self, ver=2, calib=1, caps=0x07, boot_ms=0):
        self._send(T_READY, struct.pack("<BBBH", ver, calib, caps, boot_ms & 0xFFFF))

    def send_hb(self, fps=0, temp=0, calib_ok=True):
        self._send(T_HB, struct.pack("<BbB", 1 if calib_ok else 0, int(temp), int(fps)))

    def send_track(self, e_mm, theta_deg, q):
        self._send(T_TRACK, struct.pack("<hhB", int(e_mm), int(theta_deg * 10), int(max(0, min(100, q)))))

    def send_detect(self, task, idx, color, dx, dy, dist, conf, status=ST_OK):
        self._send(T_DETECT, struct.pack("<BBBhhhBB", task, idx, color,
                                         int(dx), int(dy), int(dist), int(conf), int(status)))

    def send_qr(self, a, b, c, conf=100):
        """任务码三位数：a=排爆物 b=优先目标 c=安置区"""
        self._send(T_QR, struct.pack("<BBBB", int(a), int(b), int(c), int(conf)))

    def send_event(self, evt, arg=0):
        self._send(T_EVENT, bytes([evt, arg]))

    def close(self):
        self._alive = False
        try:
            self.ser.close()
        except Exception:
            pass

