#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M4 "没看到圆台时左右摆一摆找" 的自测

现场：转盘刚好把圆台转到视野外，以前直接回 NO，车就走了。
现在：对中阶段（phase=0）先按 --search-dir / --search-steps 摆动找，
      找到就继续对中；摆完还没有才回 NO。

判色阶段（phase=1）**不能发 ARM**（板子 AimAllowed()=0），所以不摆。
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


def frustum(cx=300, color="darkblue", area=9000):
    return {"color": color, "kind": "frustum", "shape": "F", "cx": cx,
            "cy": 250, "r": 40, "area": area, "conf": 3}


class ScriptCam:
    """按脚本返回：空的若干帧，然后出现圆台"""

    def __init__(self, empty_then=5, cx=300):
        self.i = 0
        self.empty_then = empty_then
        self.cx = cx

    def grab(self):
        f = Frame()
        self.i += 1
        f.items = [] if self.i <= self.empty_then else [frustum(self.cx)]
        return f


def build(cam, **kw):
    a, b = make_fake_pair()
    c = PiController(SerialLink(a), cam, None, verbose=False)
    c._real_detect = False
    c.frames = 1
    c.mode = "servo"
    c.aim_offset_px = 0
    c.m4_center_once = True
    c.m4_centered = False
    c.m4_search = True
    c.m4_skip_spin = False        # 本测试只关心"找不到时有没有摆"
    c.search_dir = "left"
    c.search_steps = 2
    c.search_step_ms = 100
    c.arm_speed = 30
    c.detect = lambda f: {"items": [dict(i) for i in f.items], "bucket": None}
    c._sent = []
    c.link.send_arm = lambda *a2: (c._sent.append(("ARM",) + a2), (True, 1))[1]
    c.link.send_judge = lambda r, ok: (c._sent.append(("RSP", ok)), (True, 1))[1]
    c.link.send_aim = lambda r, ok: (c._sent.append(("AIM", ok)), (True, 1))[1]
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def main():
    print("=" * 60)
    print(" M4 没看到圆台时左右摆一摆找")
    print("=" * 60)

    print("\n[1] 前几帧没有圆台 -> 会摆动去找（发 ARM）")
    c = build(ScriptCam(empty_then=8, cx=520))
    c.on_m4_stop(1, phase=0)
    arms = [s for s in c._sent if s[0] == "ARM"]
    check("摆动过（发了 ARM）", len(arms) >= 1, "%d 条" % len(arms))
    check("回了 AIM（不是直接 NO）",
          any(s[0] == "AIM" for s in c._sent), str(c._sent[-2:]))

    print("\n[2] 一直找不到 -> 摆完还是回 NO")
    c = build(ScriptCam(empty_then=999), m4_search=True)
    c.on_m4_stop(2, phase=0)
    arms = [s for s in c._sent if s[0] == "ARM"]
    rsp = [s for s in c._sent if s[0] == "RSP"]
    check("摆动过", len(arms) >= 1, "%d 条" % len(arms))
    check("最后还是 RSP NO", rsp and rsp[0][1] is False, str(rsp[:1]))

    print("\n[3] 判色阶段（phase=1）不摆动 —— 板子不接 ARM")
    c = build(ScriptCam(empty_then=999))
    c.on_m4_stop(3, phase=1)
    arms = [s for s in c._sent if s[0] == "ARM"]
    check("判色阶段一条 ARM 都没有", len(arms) == 0, str(arms))
    rsp = [s for s in c._sent if s[0] == "RSP"]
    check("直接回 NO", rsp and rsp[0][1] is False, str(rsp[:1]))

    print("\n[4] --m4-no-search：关掉搜索，直接 NO")
    c = build(ScriptCam(empty_then=999), m4_search=False)
    c.on_m4_stop(4, phase=0)
    arms = [s for s in c._sent if s[0] == "ARM"]
    check("一条 ARM 都没有", len(arms) == 0, str(arms))
    rsp = [s for s in c._sent if s[0] == "RSP"]
    check("直接回 NO", rsp and rsp[0][1] is False, str(rsp[:1]))

    print("\n" + "=" * 60)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
