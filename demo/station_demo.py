#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工位串口 Demo：用**预设的扫码结果**把 M3 / M4 / M5 各跑一遍

干什么
------
不需要相机、不需要板子。它自己假装成控制板，按真实的串口时序给树莓派
发帧，让 **真正的 pi_main / serial_link** 处理，然后把整段对话打印出来。

可以拿去干什么
--------------
· 给电控看："你这个工位，板子该发什么、我会回什么" —— 一帧不差
· 自己改代码之后，先跑这个确认逻辑没坏
· 现场板子没调好时，先用它验证派这一侧是好的

用法
----
    python3 station_demo.py                  # 三个工位全跑
    python3 station_demo.py --station m3     # 只跑 M3
    python3 station_demo.py --qr 2,1,1       # 换一个预设扫码结果（a,b,c）
    python3 station_demo.py --quiet          # 不打 [Pi] 内部日志，只看帧

预设扫码结果
------------
默认 **a=1 b=5 c=3** ：
    a=1 排爆物 = 蓝球
    b=5 救援目标 = 深蓝圆台
    c=3 安置区 = 黑环（3 号）
"""
import argparse
import os
import sys
import threading
import time

VERBOSE = True

HERE = os.path.dirname(os.path.abspath(__file__))
PI_DIR = os.path.abspath(os.path.join(HERE, "..", "pi"))
sys.path.insert(0, PI_DIR)

from serial_link import SerialLink, make_fake_pair, checksum, QR_HEAD  # noqa: E402
from pi_main import PiController                                        # noqa: E402


# ============================================================
# 假相机 / 假识别
# ============================================================
class FakeFrame:
    def __init__(self, w=640, h=480):
        self.shape = (h, w, 3)


class FakeCam:
    def __init__(self):
        self.n = 0

    def grab(self):
        self.n += 1
        return FakeFrame()


def scene_of(color, kind="ball", cx=320, bucket=None):
    """造一帧的识别结果"""
    item = {"color": color, "kind": kind,
            "shape": "B" if kind == "ball" else "F",
            "cx": cx, "cy": 240, "r": 40, "area": 5000, "conf": 3}
    return {"items": [item], "bucket": bucket}


# ============================================================
# 假装成控制板（按 TaskLink.c 的行为）
# ============================================================
def build_ascii(body):
    return ("$%s*%02X\r\n" % (body, checksum(body.encode()))).encode()


class FakeBoard:
    """板子那一侧：发 STOP、收 ACK/RSP/AIM/ARM、回 ACK/DONE

    跑在后台线程里，因为 Pi 在对中时会阻塞等 DONE。
    """

    def __init__(self, transport, verbose=True):
        self.tr = transport
        self.verbose = verbose
        self.buf = bytearray()
        self.seq = 0
        self.rx = []
        self.dialogue = []
        self._stop = threading.Event()
        self._thread = None

    # ---------- 发 ----------
    def send_stop(self, request_id, station, index):
        self.seq = (self.seq % 999) + 1
        body = "STOP,%d,%d,%d,%d" % (self.seq, request_id, station, index)
        self.tr.write(build_ascii(body))
        self._log("板 → 派", "$" + body + "*%02X" % checksum(body.encode()),
                  "工位 %d，第 %d 位" % (station, index))
        return self.seq

    def _ack(self, seq):
        self.seq = (self.seq % 999) + 1
        body = "ACK,%d,%d" % (self.seq, seq)
        self.tr.write(build_ascii(body))

    def _done(self, ok=True):
        self.seq = (self.seq % 999) + 1
        body = "DONE,%d,%s" % (self.seq, "OK" if ok else "FAIL")
        self.tr.write(build_ascii(body))

    # ---------- 收 ----------
    def _log(self, who, text, note=""):
        self.dialogue.append((who, text, note))
        if self.verbose:
            tail = ("   ← " + note) if note else ""
            print("  %-6s %-34s%s" % (who, text, tail))

    def _parse(self):
        while self.buf:
            if self.buf[0:1] == b"$":
                i = self.buf.find(b"\n")
                if i < 0:
                    return
                line = bytes(self.buf[:i + 1]).decode("ascii", "replace").strip()
                del self.buf[:i + 1]
                star = line.rfind("*")
                if star < 0:
                    continue
                body = line[1:star]
                try:
                    if checksum(body.encode()) != int(line[star + 1:], 16):
                        continue
                except ValueError:
                    continue
                parts = body.split(",")
                ty, seq, flds = parts[0], int(parts[1]), parts[2:]
                if ty == "HB":          # 心跳不打印、也不用回
                    continue
                self.rx.append((ty, seq, flds))
                note = ""
                if ty == "RSP":
                    note = "识别结果 req=%s %s" % (flds[0], flds[1])
                elif ty == "AIM":
                    note = "对中结果 req=%s %s" % (flds[0], flds[1])
                elif ty == "ARM":
                    note = "微调 轴%s 速度%s %sms" % (flds[0], flds[1], flds[2])
                self._log("派 → 板", line, note)
                if ty not in ("ACK", "NAK", "HB"):
                    self._ack(seq)
                if ty == "ARM":
                    # 板子转完 -> DONE OK
                    time.sleep(0.05)
                    self._done(True)
                continue
            del self.buf[0]

    def _loop(self):
        while not self._stop.is_set():
            data = self.tr.read()
            if data:
                self.buf += data
                self._parse()
            time.sleep(0.002)

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)

    # ---------- 查询 ----------
    def got(self, mtype):
        return [r for r in self.rx if r[0] == mtype]

    def clear(self):
        self.rx.clear()
        self.dialogue.clear()


# ============================================================
# 造一个 PiController（用假相机 + 假识别）
# ============================================================
class Scenario:
    """一帧"看到什么"，而且目标会**跟着微调移动**（和真车一样）

    每次板子收到 ARM，目标就按 ms_per_px 往反方向挪一点，
    这样对中循环会真的收敛，日志里能看到"偏差 +200 -> +80 -> +8"。
    """

    def __init__(self, color="blue", kind="ball", cx=320, bucket=None):
        self.color = color
        self.kind = kind
        self.base_cx = cx
        self.bucket = bucket
        self.board = None
        self.ms_per_px = 1.2

    def set(self, color=None, kind=None, cx=None, bucket=None):
        if color is not None:
            self.color = color
        if kind is not None:
            self.kind = kind
        if cx is not None:
            self.base_cx = cx
        if bucket is not None:
            self.bucket = bucket

    def _moved_px(self):
        """已经转过去的像素数（ARM 速度>0 = 右转 = 目标左移）"""
        moved = 0.0
        if self.board is None:
            return moved
        for _ty, _sq, f in self.board.got("ARM"):
            try:
                speed, ms = int(f[1]), int(f[2])
            except (IndexError, ValueError):
                continue
            moved += ms * (1 if speed > 0 else -1) / self.ms_per_px
        return moved

    def detect(self, frame):
        moved = self._moved_px()
        cx = int(self.base_cx - moved)
        item = {"color": self.color, "kind": self.kind,
                "shape": "B" if self.kind == "ball" else "F",
                "cx": cx, "cy": 240, "r": 40, "area": 5000, "conf": 3}
        bucket = None
        if self.bucket:
            bucket = dict(self.bucket)
            bucket["cx"] = int(bucket["cx"] - moved)
        return {"items": [item], "bucket": bucket}


def make_ctrl(qr=(1, 5, 3), verbose=True):  # noqa: F811
    a, b = make_fake_pair()
    link = SerialLink(a)
    link.trace = False          # 对话由 FakeBoard 统一打印，别重复
    scen = Scenario()
    ctrl = PiController(link, FakeCam(), scen.detect, verbose=verbose)
    ctrl.frames = 1
    ctrl.mode = "servo"
    ctrl.ms_per_px = 1.2
    ctrl.tol_px = 20
    ctrl.fine_ms = 120
    ctrl.align_steps = 6
    ctrl.coarse_ms = 0          # demo 里不做粗转
    # 预设扫码结果（真实流程里来自 T_QR）
    from colors import from_codes
    ball, frustum, zone = from_codes(*qr)
    ctrl.task_colors = {"ball": ball, "frustum": frustum}
    ctrl.zone_code = int(qr[2])
    ctrl.target_word = ball
    board = FakeBoard(b, verbose=True).start()
    scen.board = board          # 目标跟着 ARM 移动
    return ctrl, board, scen


def pump(ctrl, board, seconds=1.2):
    end = time.time() + seconds
    while time.time() < end:
        ctrl.step()
        time.sleep(0.005)


# ============================================================
# 三个工位
# ============================================================
def demo_m3(qr):
    print("\n" + "=" * 66)
    print(" M3 排爆球（工位 3）：判色 → 对中 → 放桶口对中")
    print("=" * 66)
    ctrl, board, scen = make_ctrl(qr, verbose=VERBOSE)

    # ① 眼前是目标球（蓝）-> YES + ARM + AIM OK
    scen.set(color="blue", kind="ball", cx=520)   # 偏右 200px，演示对中
    print("\n[1] 第 1 位：目标球（蓝），在画面偏右 200px")
    board.send_stop(7, 3, 1)
    pump(ctrl, board, 1.5)
    print("    -> RSP %s / AIM %s / ARM %d 条"
          % (board.got("RSP")[-1][2][1] if board.got("RSP") else "-",
             board.got("AIM")[-1][2][1] if board.got("AIM") else "-",
             len(board.got("ARM"))))
    board.clear()

    # ② 眼前不是目标球（绿）-> 只回 NO
    scen.set(color="green")
    print("\n[2] 第 2 位：不是目标（绿）")
    board.send_stop(8, 3, 2)
    pump(ctrl, board, 0.8)
    print("    -> RSP %s，ARM %d 条（应该是 0）"
          % (board.got("RSP")[-1][2][1] if board.got("RSP") else "-",
             len(board.got("ARM"))))
    board.clear()

    # ③ 夹着球去放：桶口对中（工位 3，第 0 位）
    scen.set(bucket={"cx": 480, "cy": 300, "r": 40, "conf": 80})
    print("\n[3] 放球：桶口对中（工位 3，第 0 位，不判色、不发 RSP）")
    board.send_stop(9, 3, 0)
    pump(ctrl, board, 1.5)
    print("    -> RSP %d 条（应 0），ARM %d 条，AIM %s"
          % (len(board.got("RSP")), len(board.got("ARM")),
             board.got("AIM")[-1][2][1] if board.got("AIM") else "-"))
    board.stop()
    return board


def demo_m4(qr):
    print("\n" + "=" * 66)
    print(" M4 圆台（工位 4）：第一段只对中，停稳后判色")
    print("=" * 66)
    ctrl, board, scen = make_ctrl(qr, verbose=VERBOSE)

    # ① 第一段：不管颜色，只对中
    scen.set(color="red", kind="frustum", cx=560)
    print("\n[1] 刚到点位（q=0）：眼前是红圆台，目标色是深蓝，也要 YES")
    board.send_stop(20, 4, 0)
    pump(ctrl, board, 1.5)
    print("    -> RSP %s（不看颜色）/ AIM %s / ARM %d 条"
          % (board.got("RSP")[-1][2][1] if board.got("RSP") else "-",
             board.got("AIM")[-1][2][1] if board.got("AIM") else "-",
             len(board.got("ARM"))))
    board.clear()

    # ② 第二段：颜色对 -> YES，且**不发 ARM/AIM**（板子这段不接）
    scen.set(color="darkblue", kind="frustum", cx=560)
    print("\n[2] 转盘停稳（q=1）：深蓝 = 目标")
    board.send_stop(21, 4, 1)
    pump(ctrl, board, 1.0)
    print("    -> RSP %s，ARM %d 条、AIM %d 条（都应该是 0）"
          % (board.got("RSP")[-1][2][1] if board.got("RSP") else "-",
             len(board.got("ARM")), len(board.got("AIM"))))
    board.clear()

    # ③ 第二段：颜色不对 -> NO，静止
    scen.set(color="yellow", kind="frustum", cx=560)
    print("\n[3] 转盘停稳（q=1）：黄 ≠ 深蓝")
    board.send_stop(22, 4, 1)
    pump(ctrl, board, 0.8)
    print("    -> RSP %s，ARM %d 条（应该是 0）"
          % (board.got("RSP")[-1][2][1] if board.got("RSP") else "-",
             len(board.got("ARM"))))
    board.stop()
    return board


def _fake_zone_module(ring_id=3, has_ring=True, scen=None):
    """假的 pi_vision.zone（真机上用的是队友的）

    scen 传进来是为了让环也跟着 ARM 移动，对中才能收敛。
    """
    import types

    z = types.SimpleNamespace()
    cfg = types.SimpleNamespace()
    cfg.ZONE = {"row_tol_px": 20}

    def detect(frame, c):
        if not has_ring:
            return {"zones": []}
        moved = scen._moved_px() if scen is not None else 0.0
        return {"zones": [{"id": ring_id, "name": "black",
                           "cx": int(560 - moved),
                           "cy": 240, "r": 50, "has_ball": True,
                           "conf": 85}]}

    def pick(res, want):
        for zz in res.get("zones", []):
            if zz["id"] == want:
                return zz
        return None

    z.detect = detect
    z.pick = pick
    return z, cfg


def demo_m5(qr):
    print("\n" + "=" * 66)
    print(" M5 安置区（工位 5）：按扫码第三位 C 找环 → 对中 → 放")
    print("=" * 66)
    ctrl, board, scen = make_ctrl(qr, verbose=VERBOSE)
    c = int(qr[2])

    # ① 找到 C 号环
    ctrl._zone_module = lambda: _fake_zone_module(ring_id=c, scen=scen)
    ctrl._frames = lambda n: [FakeFrame() for _ in range(n)]
    print("\n[1] 找到 %d 号环（扫码给的是 c=%d）" % (c, c))
    board.send_stop(30, 5, 0)
    pump(ctrl, board, 1.5)
    print("    -> RSP %s / AIM %s / ARM %d 条"
          % (board.got("RSP")[-1][2][1] if board.got("RSP") else "-",
             board.got("AIM")[-1][2][1] if board.got("AIM") else "-",
             len(board.got("ARM"))))
    board.clear()

    # ② 没有 C 号环 -> NO
    ctrl._zone_module = lambda: _fake_zone_module(
        ring_id=1 if c != 1 else 2, has_ring=True, scen=scen)
    print("\n[2] 画面里只有别的环 -> RSP NO")
    board.send_stop(31, 5, 0)
    pump(ctrl, board, 0.8)
    print("    -> RSP %s，AIM %d 条（应该是 0）"
          % (board.got("RSP")[-1][2][1] if board.got("RSP") else "-",
             len(board.got("AIM"))))
    board.stop()
    return board


# ============================================================
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--station", choices=["m3", "m4", "m5", "all"], default="all")
    ap.add_argument("--qr", default="1,5,3", help="预设扫码结果 a,b,c（默认 1,5,3）")
    ap.add_argument("--quiet", action="store_true", help="只打帧，不打 [Pi] 日志")
    args = ap.parse_args()

    try:
        qr = tuple(int(x) for x in args.qr.replace(" ", "").split(","))
        assert len(qr) == 3
    except Exception:
        print("--qr 要写成 a,b,c（三个数字），比如 1,5,3")
        return 1

    from colors import from_codes
    if from_codes(*qr) is None:
        print("--qr 编号越界：a 要 1~3，b 要 1~6，c 要 1~3")
        return 1

    global VERBOSE
    VERBOSE = not args.quiet

    ball, frustum, zone = from_codes(*qr)
    print("=" * 66)
    print(" 工位串口 Demo —— 预设扫码结果 a=%d b=%d c=%d" % qr)
    print("   排爆物=%s   救援目标=%s   安置区=%s" % (ball, frustum, zone))
    print("=" * 66)

    if args.station in ("m3", "all"):
        demo_m3(qr)
    if args.station in ("m4", "all"):
        demo_m4(qr)
    if args.station in ("m5", "all"):
        demo_m5(qr)

    print("\n" + "=" * 66)
    print(" 全部跑完 ✅")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
