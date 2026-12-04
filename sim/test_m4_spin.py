#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M4 转盘在转时"不追"的自测

现场问题：对中时转盘还在转，圆台一跑云台就跟着追，
追着追着就对着旁边那个圆台了。

现在的规则（phase=0 对中阶段）：
    连拍几帧 -> 最近圆台每帧挪 > --m4-spin-px 就认为"在转"
    -> 先等 --m4-wait-stop 秒（默认 1.5）
    -> 还在转：不追，直接回 RSP YES + AIM OK
    -> 停了：正常对中

判色阶段（phase=1）**绝不发 ARM**（板子那一段 AimAllowed()=0）。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "pi")))

from serial_link import SerialLink, make_fake_pair  # noqa: E402
from pi_main import PiController                    # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, extra))


class Frame:
    shape = (480, 640, 3)


def frustum(cx, color="yellow", area=9000):
    return {"color": color, "kind": "frustum", "shape": "F", "cx": cx,
            "cy": 250, "r": 40, "area": area, "conf": 3}


class SeqCam:
    """第 i 次 grab 返回 items_seq[i]（用完重复最后一个）"""

    def __init__(self, seq):
        self.seq = seq
        self.i = 0

    def grab(self):
        f = Frame()
        k = min(self.i, len(self.seq) - 1)
        self.i += 1
        f.items = self.seq[k]
        return f


def build(seq, **kw):
    a, b = make_fake_pair()
    c = PiController(SerialLink(a), SeqCam(seq), None, verbose=False)
    c._real_detect = False
    c.frames = 1
    c.mode = "servo"
    c.aim_offset_px = 0
    c.m4_center_once = True
    c.m4_centered = False
    c.detect = lambda f: {"items": [dict(i) for i in f.items], "bucket": None}
    c._sent = []
    c.link.send_arm = lambda *a: (c._sent.append(("ARM",) + a), (True, 1))[1]
    c.link.send_judge = lambda r, ok: (c._sent.append(("RSP", ok)), (True, 1))[1]
    c.link.send_aim = lambda r, ok: (c._sent.append(("AIM", ok)), (True, 1))[1]
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def arms(c):
    return [s for s in c._sent if s[0] == "ARM"]


def main():
    print("=" * 58)
    print(" M4 转盘在转时不对中")
    print("=" * 58)

    print("\n[1] 转盘在转（每帧挪 40px）-> 一条 ARM 都不发")

    class DriftCam:
        """每次 grab 圆台都往右挪 40px（模拟转盘一直转）"""

        def __init__(self):
            self.cx = 200

        def grab(self):
            f = Frame()
            self.cx = 200 + (self.cx - 200 + 40) % 300
            f.items = [frustum(self.cx)]
            return f

    a, b = make_fake_pair()
    c = PiController(SerialLink(a), DriftCam(), None, verbose=False)
    c._real_detect = False
    c.frames = 1
    c.mode = "servo"
    c.aim_offset_px = 0
    c.m4_center_once = True
    c.m4_centered = False
    c.m4_wait_stop = 0.2
    c.m4_spin_px_s = 80.0
    c.detect = lambda f: {"items": [dict(i) for i in f.items], "bucket": None}
    c._sent = []
    c.link.send_arm = lambda *a2: (c._sent.append(("ARM",) + a2), (True, 1))[1]
    c.link.send_judge = lambda r, ok: (c._sent.append(("RSP", ok)), (True, 1))[1]
    c.link.send_aim = lambda r, ok: (c._sent.append(("AIM", ok)), (True, 1))[1]
    c.on_m4_stop(1, phase=0)
    check("不发 ARM", len(arms(c)) == 0, str(len(arms(c))))
    check("仍然回 RSP YES", any(s == ("RSP", True) for s in c._sent),
          str(c._sent[:2]))
    check("仍然回 AIM OK", any(s == ("AIM", True) for s in c._sent),
          str(c._sent[:2]))
    check("没标记成已对中", not c.m4_centered)

    print("\n[2] 转盘停着（cx 不动）-> 正常对中")
    c = build([[frustum(420)]] * 12, m4_wait_stop=0.2, m4_spin_px_s=80.0)
    c.on_m4_stop(2, phase=0)
    check("会发 ARM", len(arms(c)) >= 1, str(len(arms(c))))

    print("\n[3] 判色阶段（phase=1）永远不发 ARM")
    c = build([[frustum(300, "yellow")]] * 6, m4_wait_stop=0.2)
    c.task_colors = {"ball": "red", "frustum": "darkblue"}
    c.target_word = "darkblue"
    c.m4_centered = False
    c.on_m4_stop(3, phase=1)
    check("判色阶段不发 ARM", len(arms(c)) == 0, str(arms(c)))
    check("回了 RSP", any(s[0] == "RSP" for s in c._sent), str(c._sent[:2]))

    print("\n[4] --m4-no-skip-spin：退回老行为（照追）")
    c = build([[frustum(300)], [frustum(340)], [frustum(380)],
               [frustum(420)]] * 3, m4_wait_stop=0.1, m4_spin_px_s=80.0)
    c.m4_skip_spin = False
    c.on_m4_stop(4, phase=0)
    check("会发 ARM（老行为）", len(arms(c)) >= 1, str(len(arms(c))))


    print("\n[5] 慢漂移（约 33 px/s，低于阈值 80）-> 认为停着，正常对中")

    class SlowDrift:
        """每次 grab 圆台都往右挪 2px，间隔 60ms -> 约 33 px/s"""

        def __init__(self):
            self.cx = 520

        def grab(self):
            f = Frame()
            self.cx += 2
            f.items = [frustum(self.cx)]
            return f

    a5, b5 = make_fake_pair()
    c5 = PiController(SerialLink(a5), SlowDrift(), None, verbose=False)
    c5._real_detect = False
    c5.frames = 1
    c5.mode = "servo"
    c5.aim_offset_px = 0
    c5.m4_center_once = True
    c5.m4_centered = False
    c5.m4_wait_stop = 0.3
    c5.m4_spin_px_s = 80.0
    c5.m4_spin_gap = 0.06
    c5.detect = lambda f: {"items": [dict(i) for i in f.items], "bucket": None}
    c5._sent = []
    c5.link.send_arm = lambda *a: (c5._sent.append(("ARM",) + a), (True, 1))[1]
    c5.link.send_judge = lambda r, ok: (c5._sent.append(("RSP", ok)), (True, 1))[1]
    c5.link.send_aim = lambda r, ok: (c5._sent.append(("AIM", ok)), (True, 1))[1]
    c5.on_m4_stop(5, phase=0)
    check("慢漂移时仍会对中",
          len([s for s in c5._sent if s[0] == "ARM"]) >= 1,
          str(len([s for s in c5._sent if s[0] == "ARM"])))

    print("\n[6] 阈值调高到 2000 px/s -> 快漂移也当没在转（对照）")
    c6 = build([[frustum(520)]] * 12, m4_wait_stop=0.2)
    c6.m4_spin_px_s = 2000.0
    c6._sent = []
    c6.link.send_arm = lambda *a: (c6._sent.append(("ARM",) + a), (True, 1))[1]
    c6.link.send_judge = lambda r, ok: (c6._sent.append(("RSP", ok)), (True, 1))[1]
    c6.link.send_aim = lambda r, ok: (c6._sent.append(("AIM", ok)), (True, 1))[1]
    c6.on_m4_stop(6, phase=0)
    check("阈值过高时会去追（说明阈值在起作用）",
          len([s for s in c6._sent if s[0] == "ARM"]) >= 1,
          str(len([s for s in c6._sent if s[0] == "ARM"])))

    print("\n" + "=" * 58)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 58)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
