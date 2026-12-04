#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M4 "第几次识别成功才夹" 的自测

现场想法：第一次颜色对上时先不夹（回 NO），让目标转走一圈，
等第二次识别成功再让板子夹。

    --m4-grab-on 1       第一次就夹（默认，老行为）
    --m4-grab-on 2       跳过第一轮
    --m4-skip-silence S  跳过之后静默 S 秒（期间一律回 NO）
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


class Cam:
    def __init__(self, items):
        self.items = items

    def grab(self):
        f = Frame()
        f.items = self.items
        return f


def build(item_list, **kw):
    a, b = make_fake_pair()
    c = PiController(SerialLink(a), Cam(item_list), None, verbose=False)
    c._real_detect = False
    c.frames = 1
    c.mode = "servo"
    c.judge_frames = 1
    c.judge_settle = 0.0          # 免得测试等待
    c.aim_offset_px = 0
    c.task_colors = {"ball": "red", "frustum": "darkblue"}
    c.target_word = "darkblue"
    c.m4_centered = True          # 假装已经对好中
    c.detect = lambda f: {"items": [dict(i) for i in f.items], "bucket": None}
    c._sent = []
    c.link.send_judge = lambda r, ok: (c._sent.append(("RSP", ok)), (True, 1))[1]
    c.link.send_aim = lambda r, ok: (c._sent.append(("AIM", ok)), (True, 1))[1]
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def main():
    print("=" * 60)
    print(" M4 第几次识别成功才夹")
    print("=" * 60)

    print("\n[1] 默认 --m4-grab-on 1：第一次就回 YES")
    c = build([frustum()])
    c.on_m4_stop(1, phase=1)
    check("第一次就 YES", c._sent and c._sent[0] == ("RSP", True), str(c._sent))

    print("\n[2] --m4-grab-on 2：第一次 NO，第二次才 YES")
    c = build([frustum()], m4_grab_on=2)
    c.on_m4_stop(2, phase=1)
    check("第一次回 NO", c._sent and c._sent[0] == ("RSP", False), str(c._sent))
    check("计数=1", c.m4_success_count == 1, str(c.m4_success_count))
    c._sent = []
    c.on_m4_stop(3, phase=1)
    check("第二次回 YES", c._sent and c._sent[0] == ("RSP", True), str(c._sent))
    check("夹完计数清零", c.m4_success_count == 0, str(c.m4_success_count))

    print("\n[3] 颜色不对时不计数（NO 不算“识别成功”）")
    c = build([frustum(color="yellow")], m4_grab_on=2)
    c.on_m4_stop(4, phase=1)
    check("回 NO", c._sent and c._sent[0] == ("RSP", False), str(c._sent))
    check("计数仍是 0", c.m4_success_count == 0, str(c.m4_success_count))

    print("\n[4] 静默期：跳过之后 S 秒内再对上也不夹")
    c = build([frustum()], m4_grab_on=2, m4_skip_silence=0.3)
    c.on_m4_stop(5, phase=1)          # 第一次成功 -> NO，进入静默
    check("第一次 NO", c._sent and c._sent[0] == ("RSP", False), str(c._sent))
    c._sent = []
    c.on_m4_stop(6, phase=1)          # 静默期内
    check("静默期内仍 NO", c._sent and c._sent[0] == ("RSP", False),
          str(c._sent))

    print("\n[5] 静默过后再对上 -> YES")
    c.m4_skip_until = 0.0             # 手动把静默结束
    c._sent = []
    c.on_m4_stop(7, phase=1)
    check("静默结束回 YES", c._sent and c._sent[0] == ("RSP", True),
          str(c._sent))

    print("\n[6] 换个工位（离开 M4）计数清零")
    c = build([frustum()], m4_grab_on=2)
    c.on_m4_stop(8, phase=1)
    check("M4 内计数=1", c.m4_success_count == 1, str(c.m4_success_count))
    c.on_stop(9, 3, 1)                # 假造一次别的工位
    check("离开 M4 后计数归零", c.m4_success_count == 0,
          str(c.m4_success_count))

    print("\n" + "=" * 60)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
