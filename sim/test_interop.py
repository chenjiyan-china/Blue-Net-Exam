#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对接验收：模拟一块**按 TaskLink.c 行为**的板子，跟我们的 Pi 对话

板和 Pi 都跑真实代码路径（poll / ACK / 重传 / on_message），
只是板子这边用**电控文档里的原样字节**发请求，
再用**电控的解析规则**检查我们的回包。

跑法（在派上）：  python3 test_interop.py
"""
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PI = os.path.abspath(os.path.join(HERE, "..", "pi"))
sys.path.insert(0, PI)
sys.path.insert(0, HERE)

from serial_link import SerialLink, make_fake_pair, checksum, QR_HEAD  # noqa: E402
from pi_main import PiController                                      # noqa: E402

PASS = FAIL = 0
_BOARDS = []


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, extra))


def crc8(b):
    c = 0
    for x in b:
        c ^= x
        for _ in range(8):
            c = ((c << 1) ^ 0x07) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def build_ascii(body):
    """直接用 body 造帧：$body*CC\\r\\n（body 里已经含类型和帧序号）"""
    return ("$%s*%02X\r\n" % (body, checksum(body.encode()))).encode()


def build_bin(ttype, seq, payload=b""):
    body = bytes([ttype, seq, len(payload)]) + payload
    return QR_HEAD + body + bytes([crc8(body)])


class MiniBoard:
    """按 TaskLink.c 的行为模拟板子：收到的业务帧就 ACK"""

    def __init__(self, transport, verbose=False):
        self.tr = transport
        self.verbose = verbose
        self.buf = bytearray()
        self.rx = []          # [(type, seq, fields)]
        self.bin = []         # [(type, seq, payload)]
        self.seq = 0
        self.acks = []
        self._stop = threading.Event()
        self._thread = None

    # ---- 后台线程：像真板子一样，收到就 ACK、收到 ARM 就回 DONE ----
    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)

    def _loop(self):
        import time as _t
        while not self._stop.is_set():
            n0 = len(self.got("ARM"))
            self.pump()
            if len(self.got("ARM")) > n0:      # 转完了
                self.seq += 1
                self.tr.write(build_ascii("DONE,%d,OK" % self.seq))
            _t.sleep(0.002)

    def send(self, body):
        """发一条 ASCII，body 形如 "STOP,11,7,3,1" """
        self.tr.write(build_ascii(body))

    def send_bin(self, ttype, seq, payload=b""):
        self.tr.write(build_bin(ttype, seq, payload))

    def _ack(self, seq):
        self.seq += 1
        self.tr.write(build_ascii("ACK,%d,%d" % (self.seq, seq)))
        self.acks.append(seq)

    def pump(self):
        data = self.tr.read()
        if not data:
            return
        self.buf += data
        while self.buf:
            if self.buf.startswith(QR_HEAD):
                if len(self.buf) < 5:
                    return
                ln = self.buf[4]
                if len(self.buf) < 6 + ln:
                    return
                f = bytes(self.buf[:6 + ln])
                del self.buf[:6 + ln]
                if crc8(f[2:5 + ln]) != f[5 + ln]:
                    continue
                self.bin.append((f[2], f[3], f[5:5 + ln]))
                continue
            if self.buf[0:1] == b"$":
                i = self.buf.find(b"\n")
                if i < 0:
                    return
                line = bytes(self.buf[:i + 1]).decode("ascii", "replace")
                del self.buf[:i + 1]
                s = line.strip()
                star = s.rfind("*")
                if not s.startswith("$") or star < 0:
                    continue
                body = s[1:star]
                try:
                    want = int(s[star + 1:], 16)
                except ValueError:
                    continue
                if checksum(body.encode()) != want:
                    continue
                parts = body.split(",")
                flds = parts[2:]
                ty = parts[0]
                seq = int(parts[1])
                self.rx.append((ty, seq, flds))
                if ty not in ("ACK", "NAK", "HB"):
                    self._ack(seq)          # 板子行为：业务帧立刻 ACK
                continue
            del self.buf[0]

    def got(self, mtype):
        return [r for r in self.rx if r[0] == mtype]


# ---------------- 假相机 / 假识别 ----------------
class FakeFrame:
    def __init__(self, w=640, h=480):
        self.shape = (h, w, 3)


class FakeCam:
    def grab(self):
        return FakeFrame()


def make_ctrl(color="red", cx=320, mode="judge"):
    a, b = make_fake_pair()
    pi = SerialLink(a, ack_timeout=0.15)
    ctrl = PiController(pi, FakeCam(), lambda f: {
        "items": [{"color": color, "kind": "ball", "shape": "B",
                   "cx": cx, "cy": 240, "r": 40, "area": 5000, "conf": 3}],
        "bucket": None})
    ctrl.task_colors = {"ball": "red", "frustum": "darkblue"}
    ctrl.target_word = "red"
    ctrl.mode = mode
    ctrl.frames = 1
    ctrl.verbose = False
    board = MiniBoard(b).start()
    _BOARDS.append(board)
    return ctrl, board


def run(ctrl, board, seconds=0.6):
    t = time.time()
    while time.time() - t < seconds:
        ctrl.step()
        time.sleep(0.005)


# ---------------- 用例 ----------------
def test_stop_yes():
    print("\n[1] 电控原样发 $STOP,11,7,3,1*2D（红球=目标）")
    ctrl, board = make_ctrl("red")
    board.send("STOP,11,7,3,1")
    run(ctrl, board)

    # 板子的帧序号是 11，Pi 应该回 ACK 且第一个字段就是 11
    pi_acks = [r for r in board.rx if r[0] == "ACK" and r[2] == ["11"]]
    check("Pi 回了 ACK(11)", len(pi_acks) >= 1,
          str([r for r in board.rx if r[0] == "ACK"]))
    rsp = board.got("RSP")
    check("收到 RSP", len(rsp) >= 1, str(rsp[:1]))
    if rsp:
        _t, _s, f = rsp[0]
        check("RSP 4 个字段", len(f) == 2, str(f))
        check("请求号回填 7", f[0] == "7", str(f))
        check("结果 YES", f[1] == "YES", str(f))
    aim = board.got("AIM")
    check("收到 AIM", len(aim) >= 1, str(aim[:1]))
    if aim:
        check("AIM 4 个字段", len(aim[0][2]) == 2, str(aim[0][2]))
        check("AIM 请求号 7 / OK", aim[0][2] == ["7", "OK"], str(aim[0][2]))


def test_stop_no():
    print("\n[2] 眼前是蓝球（目标红）→ RSP NO，无 AIM、无 ARM")
    ctrl, board = make_ctrl("blue")
    board.send("STOP,14,9,3,2")
    run(ctrl, board)

    rsp = board.got("RSP")
    check("RSP 是 NO", rsp and rsp[0][2] == ["9", "NO"], str(rsp[:1]))
    check("没有 AIM", not board.got("AIM"), str(board.got("AIM")))
    check("没有 ARM", not board.got("ARM"), str(board.got("ARM")))


def test_arm_fields():
    print("\n[3] servo 模式：目标偏右 300px → ARM 必须是 5 字段")
    ctrl, board = make_ctrl("red", cx=620)
    ctrl.mode = "servo"
    ctrl.ms_per_px = 1.2
    ctrl.tol_px = 20
    ctrl.fine_ms = 120
    ctrl.align_steps = 3
    board.send("STOP,15,10,3,1")
    run(ctrl, board, 1.2)

    arms = board.got("ARM")
    check("发过 ARM", len(arms) >= 1, "%d 条" % len(arms))
    if arms:
        f = arms[0][2]
        check("ARM 5 个字段", len(f) == 3, str(f))
        check("轴 Y", f[0] == "Y", str(f))
        check("速度带符号且非零", f[1].lstrip("-").isdigit() and int(f[1]) != 0, str(f))
        check("时长 <= 400ms 上限", int(f[2]) <= 400, str(f[2]))
        check("方向为正（目标在右）", int(f[1]) > 0, str(f[1]))


def test_binary_qr():
    print("\n[4] 电控原样发扫码请求（二进制）→ 我们回 T_QR")
    # 模拟队友的 pi_vision.qr（真机上由 --qr-path 指过去）
    import types
    fake = types.SimpleNamespace()

    class _Reader:
        def __init__(self, **kw):
            pass

        def read(self, frame):
            return "153", ("1", "5", "3"), {"stage": "test"}

    fake.Reader = _Reader
    fake.decode = lambda img, ms=0: "153"

    ctrl, board = make_ctrl("red")
    ctrl._qr_module = lambda: fake
    ctrl._qr_frames = lambda n: [FakeFrame()]
    if True:
        board.send_bin(0x20, 1, bytes([0x01, 1, 0]))     # S_AT_TASK
        board.send_bin(0x20, 2, bytes([0x03, 0, 0]))     # S_SCAN
        run(ctrl, board, 0.5)
        bins = [x for x in board.bin if x[0] == 0x06]
        check("收到 T_QR(0x06)", len(bins) >= 1, "%d 帧" % len(bins))
        if bins:
            check("载荷 4 字节", len(bins[0][2]) == 4, str(list(bins[0][2])))
            check("a/b/c/conf = 1/5/3/100",
                  list(bins[0][2]) == [1, 5, 3, 100], str(list(bins[0][2])))
        check("颜色表已更新（1=蓝）", ctrl.task_colors.get("ball") == "blue",
              str(ctrl.task_colors))
        check("安置区颜色（3=黑）", ctrl.palette[-1] == "black", str(ctrl.palette))



def _fake_zone_module(ring_id=3, cx=320, has_ball=True, exists=True):
    """造一个假的 pi_vision.zone"""
    import types

    z = types.SimpleNamespace()
    cfg = types.SimpleNamespace()
    cfg.ZONE = {"row_tol_px": 20}

    def detect(frame, c):
        if not exists:
            return {"zones": []}
        return {"zones": [{"id": ring_id, "name": "black", "cx": cx,
                           "cy": 240, "r": 50, "has_ball": has_ball,
                           "conf": 85}]}

    def pick(res, want):
        for zz in res.get("zones", []):
            if zz["id"] == want:
                return zz
        return None

    z.detect = detect
    z.pick = pick
    return z, cfg


def test_zone_stop():
    print("\n[5] 任务点 5（安置区）：找到 C 号环 → RSP YES + AIM OK")
    ctrl, board = make_ctrl("red")
    ctrl.zone_code = 3
    ctrl.mode = "judge"
    ctrl._zone_module = lambda: _fake_zone_module(ring_id=3)
    ctrl._frames = lambda n: [FakeFrame() for _ in range(n)]
    board.send("STOP,20,12,5,0")
    run(ctrl, board)

    rsp = board.got("RSP")
    check("RSP 是 YES", rsp and rsp[0][2] == ["12", "YES"], str(rsp[:1]))
    aim = board.got("AIM")
    check("AIM 是 OK", aim and aim[0][2] == ["12", "OK"], str(aim[:1]))


def test_zone_not_found():
    print("\n[6] 安置区没有 C 号环 → RSP NO，不发 AIM")
    ctrl, board = make_ctrl("red")
    ctrl.zone_code = 2
    ctrl.mode = "judge"
    ctrl._zone_module = lambda: _fake_zone_module(ring_id=3)   # 只有 3 号
    ctrl._frames = lambda n: [FakeFrame() for _ in range(n)]
    board.send("STOP,21,13,5,0")
    run(ctrl, board)

    rsp = board.got("RSP")
    check("RSP 是 NO", rsp and rsp[0][2] == ["13", "NO"], str(rsp[:1]))
    check("没有 AIM", not board.got("AIM"), str(board.got("AIM")))


def test_zone_center():
    print("\n[7] 安置区 servo 模式：环偏右 → 发 ARM，对中后 AIM OK")
    ctrl, board = make_ctrl("red")
    ctrl.zone_code = 1
    ctrl.mode = "servo"
    ctrl.ms_per_px = 1.2
    ctrl.tol_px = 20
    ctrl.fine_ms = 120
    ctrl.align_steps = 6
    ctrl._frames = lambda n: [FakeFrame() for _ in range(n)]

    # 假环会跟着收到的 ARM 移动（速度为正 = 往右转 = 目标向左移）
    def cx_now():
        moved = 0.0
        for _ty, _sq, f in board.got("ARM"):
            try:
                speed, ms = int(f[1]), int(f[2])
            except (IndexError, ValueError):
                continue
            moved += ms * (1 if speed > 0 else -1) / ctrl.ms_per_px
        return 620 - moved

    import types
    z = types.SimpleNamespace()
    cfg = types.SimpleNamespace()
    cfg.ZONE = {"row_tol_px": 20}

    def detect(frame, c):
        return {"zones": [{"id": 1, "name": "red", "cx": int(cx_now()),
                           "cy": 240, "r": 50, "has_ball": True,
                           "conf": 85}]}

    def pick(res, want):
        for zz in res.get("zones", []):
            if zz["id"] == want:
                return zz
        return None

    z.detect = detect
    z.pick = pick
    ctrl._zone_module = lambda: (z, cfg)

    board.send("STOP,22,14,5,0")
    run(ctrl, board, 1.0)

    arms = board.got("ARM")
    check("发过 ARM", len(arms) >= 1, "%d 条" % len(arms))
    aim = board.got("AIM")
    check("AIM 是 OK", aim and aim[0][2] == ["14", "OK"], str(aim[:1]))



def _frustum_ctrl(color="red", cx=320):
    ctrl, board = make_ctrl(color, cx=cx)
    ctrl.task_colors = {"ball": "red", "frustum": "darkblue"}
    # M4 看到的是圆台，不是球
    ctrl.detect = lambda f: {
        "items": [{"color": color, "kind": "frustum", "shape": "F",
                   "cx": cx, "cy": 240, "r": 40, "area": 5000, "conf": 3}],
        "bucket": None}
    return ctrl, board



def test_m4_center_once():
    print("\n[8b] M4 只对中一次：转盘转来的新圆台不再跟着转")
    ctrl, board = _frustum_ctrl("darkblue")
    ctrl.mode = "servo"
    ctrl.m4_center_once = True
    ctrl.m4_centered = False

    calls = []

    def fake_center(finder=None):
        calls.append(1)
        ctrl.link.send_arm("Y", 30, 100)
        return True

    ctrl.visual_center = fake_center

    # 第一次 M4_TARGET：会真的去对中
    board.send("STOP,50,40,4,0")
    run(ctrl, board, 0.5)
    check("第一次调用对中", len(calls) == 1, str(len(calls)))
    aim = board.got("AIM")
    check("回 AIM OK", bool(aim) and aim[0][2] == ["40", "OK"], str(aim[:1]))
    check("标记为已对中", ctrl.m4_centered, str(ctrl.m4_centered))

    # 第二次 M4_TARGET（新圆台转进来）：不该再动
    n = len(board.rx)
    board.send("STOP,52,41,4,0")
    run(ctrl, board, 0.5)
    check("第二次不再调用对中", len(calls) == 1, str(len(calls)))
    arms = [r for r in board.rx[n:] if r[0] == "ARM"]
    check("第二次没有 ARM", not arms, str(arms))
    aims = [r for r in board.rx[n:] if r[0] == "AIM"]
    check("第二次仍回 AIM OK", bool(aims) and aims[0][2] == ["41", "OK"],
          str(aims[:1]))

    # 走到别的工位（M3 球）后复位
    ctrl.on_stop(60, 3, 1)
    check("离开 M4 后复位", not ctrl.m4_centered, str(ctrl.m4_centered))

    # --m4-recenter：每次都动（关掉这个优化的行为）
    ctrl.m4_center_once = False
    ctrl.m4_centered = False
    board.send("STOP,54,42,4,0")
    run(ctrl, board, 0.5)
    check("recenter 模式下每次都调用对中", len(calls) == 2, str(len(calls)))


def test_m4_align():
    print("\n[8] M4 第一段（idx=0）：只对中，不看颜色")
    # 眼前是红圆台，目标色是深蓝 —— 第一段也不该回 NO
    ctrl, board = _frustum_ctrl("red", cx=620)
    ctrl.mode = "judge"          # 先测判定，不测 ARM
    board.send("STOP,30,20,4,0")
    run(ctrl, board)

    rsp = board.got("RSP")
    check("RSP 是 YES（对中阶段不看颜色）",
          rsp and rsp[0][2] == ["20", "YES"], str(rsp[:1]))
    aim = board.got("AIM")
    check("AIM 是 OK", aim and aim[0][2] == ["20", "OK"], str(aim[:1]))


def test_m4_color_match():
    print("\n[9] M4 第二段（idx=1）：深蓝圆台 = 目标 → YES")
    ctrl, board = _frustum_ctrl("darkblue")
    ctrl.mode = "judge"
    board.send("STOP,31,21,4,1")
    run(ctrl, board)

    rsp = board.got("RSP")
    check("RSP 是 YES", rsp and rsp[0][2] == ["21", "YES"], str(rsp[:1]))
    # 板子这一段 AimAllowed()=0：不接受 ARM，也不收 AIM，所以我们只回 RSP
    check("不发 ARM（板子判色阶段不接微调）",
          not board.got("ARM"), str(board.got("ARM")))
    check("不发 AIM（同上）", not board.got("AIM"), str(board.got("AIM")))


def test_m4_color_miss():
    print("\n[10] M4 第二段：黄圆台 ≠ 目标(深蓝) → NO，且静止（不发 ARM/AIM）")
    ctrl, board = _frustum_ctrl("yellow")
    ctrl.mode = "servo"
    board.send("STOP,32,22,4,1")
    run(ctrl, board, 0.8)

    rsp = board.got("RSP")
    check("RSP 是 NO", rsp and rsp[0][2] == ["22", "NO"], str(rsp[:1]))
    check("没有 AIM", not board.got("AIM"), str(board.got("AIM")))
    check("没有 ARM（保持静止）", not board.got("ARM"), str(board.got("ARM")))


def test_m4_no_frustum():
    print("\n[11] M4：画面里没有圆台 → NO")
    ctrl, board = _frustum_ctrl("red")
    ctrl.mode = "judge"
    # 识别器只返回球，没有圆台
    ctrl.detect = lambda f: {"items": [], "bucket": None}
    board.send("STOP,33,23,4,0")
    run(ctrl, board)

    rsp = board.got("RSP")
    check("RSP 是 NO", rsp and rsp[0][2] == ["23", "NO"], str(rsp[:1]))
    check("没有 AIM", not board.got("AIM"), str(board.got("AIM")))



def _bucket_ctrl(cx=620, has_bucket=True):
    ctrl, board = make_ctrl("red")
    ctrl.task_colors = {"ball": "red", "frustum": "darkblue"}
    ctrl.detect = lambda f: {
        "items": [],
        "bucket": ({"cx": cx, "cy": 300, "r": 40, "conf": 80}
                   if has_bucket else None)}
    return ctrl, board


def test_bucket_center():
    print("\n[12] M3 桶口（station=3, idx=0）：只对中，不发 RSP")
    ctrl, board = _bucket_ctrl(cx=620)
    ctrl.mode = "servo"
    ctrl.ms_per_px = 1.2
    ctrl.tol_px = 20
    ctrl.fine_ms = 120
    ctrl.align_steps = 6

    def cx_now():
        moved = 0.0
        for _ty, _sq, f in board.got("ARM"):
            try:
                speed, ms = int(f[1]), int(f[2])
            except (IndexError, ValueError):
                continue
            moved += ms * (1 if speed > 0 else -1) / ctrl.ms_per_px
        return 620 - moved

    ctrl.detect = lambda f: {
        "items": [],
        "bucket": {"cx": int(cx_now()), "cy": 300, "r": 40, "conf": 80}}

    board.send("STOP,40,30,3,0")
    run(ctrl, board, 1.2)

    check("不发 RSP（板子这段不消费）", not board.got("RSP"), str(board.got("RSP")))
    check("发过 ARM", len(board.got("ARM")) >= 1, "%d 条" % len(board.got("ARM")))
    aim = board.got("AIM")
    check("AIM 是 OK", aim and aim[0][2] == ["30", "OK"], str(aim[:1]))


def test_bucket_missing():
    print("\n[13] M3 桶口：找不到桶 -> 默认盲放（AIM OK），--bucket-fallback fail 才 FAIL")
    ctrl, board = _bucket_ctrl(has_bucket=False)
    ctrl.mode = "servo"
    ctrl.bucket_sweep_ms = 250
    ctrl.bucket_sweep_rounds = 1          # 一轮 = 4 下，跑得快
    ctrl.bucket_fallback_ok = True         # 默认：不让整车停在任务点
    board.send("STOP,41,31,3,0")
    run(ctrl, board, 3.0)

    arms = board.got("ARM")
    check("不发 RSP", not board.got("RSP"), str(board.got("RSP")))
    check("摆动搜索过（>=4 条 ARM）", len(arms) >= 4, "%d 条" % len(arms))
    total = sum(int(f[1]) * int(f[2]) for _t, _s, f in arms)
    check("摆完回到原位（净位移 0）", total == 0, str(total))
    aim = board.got("AIM")
    check("兜底：还是回 AIM OK（盲放）",
          aim and aim[0][2] == ["31", "OK"], str(aim[:1]))

    # 关掉兜底 -> 老行为：AIM FAIL
    ctrl2, board2 = _bucket_ctrl(has_bucket=False)
    ctrl2.mode = "servo"
    ctrl2.bucket_sweep_ms = 250
    ctrl2.bucket_sweep_rounds = 1
    ctrl2.bucket_fallback_ok = False
    board2.send("STOP,42,32,3,0")
    run(ctrl2, board2, 3.0)
    aim2 = board2.got("AIM")
    check("--bucket-fallback fail 时回 AIM FAIL",
          aim2 and aim2[0][2] == ["32", "FAIL"], str(aim2[:1]))


def test_bucket_found_by_sweep():
    print("\n[14] M3 桶口：一开始没看到桶，摆动中看到了 → 继续对中 → AIM OK")
    ctrl, board = _bucket_ctrl(has_bucket=False)
    ctrl.mode = "servo"
    ctrl.bucket_sweep_ms = 250
    ctrl.bucket_sweep_rounds = 1
    counter = {"n": 0}

    def detect(f):
        counter["n"] += 1
        has = counter["n"] > 5          # 前几帧没有，摆动中途出现
        return {"items": [],
                "bucket": ({"cx": 320, "cy": 300, "r": 40, "conf": 80}
                           if has else None)}

    ctrl.detect = detect
    board.send("STOP,42,32,3,0")
    run(ctrl, board, 3.0)

    aim = board.got("AIM")
    check("摆动中找到桶后回 AIM OK",
          aim and aim[0][2] == ["32", "OK"], str(aim[:1]))
    check("确实摆动过", len(board.got("ARM")) >= 1,
          "%d 条" % len(board.got("ARM")))


def main():
    print("=" * 60)
    print(" 与电控协议的对接验收（模拟板子跑真实代码路径）")
    print("=" * 60)
    test_stop_yes()
    test_stop_no()
    test_arm_fields()
    test_binary_qr()
    test_zone_stop()
    test_zone_not_found()
    test_zone_center()
    test_m4_center_once()
    test_m4_align()
    test_m4_color_match()
    test_m4_color_miss()
    test_m4_no_frustum()
    test_bucket_center()
    test_bucket_missing()
    test_bucket_found_by_sweep()
    for b in _BOARDS:
        b.stop()
    print("\n" + "=" * 60)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
