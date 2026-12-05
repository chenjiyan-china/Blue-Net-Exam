#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重复 STOP 只识别一次 的自测

现场：板子到任务点后**一直发 STOP**（怕丢包），每条都是新的 req。
我们要：
    · 同一个（工位, 位置）在 stop_repeat_s 窗口内只识别一次
    · 重复帧直接**重发上次的 RSP/AIM**（万一上一条丢了，这样能补上）
    · 绝不因为重复 STOP 再跑一遍识别 / 重新开始任务
"""
import os
import sys
import time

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


class Cam:
    def __init__(self):
        self.n = 0

    def grab(self):
        self.n += 1
        return Frame()


def build(**kw):
    a, b = make_fake_pair()
    cam = Cam()
    c = PiController(SerialLink(a), cam, None, verbose=False)
    c._real_detect = False
    c.frames = 1
    c.task_colors = {"ball": "red", "frustum": "darkblue"}
    c.target_word = "red"
    c.stop_repeat_s = 2.0
    c.aim_offset_px = 0
    c.detect = lambda f: {"items": [{"color": "red", "kind": "ball",
                                     "shape": "B", "cx": 300, "cy": 240,
                                     "r": 40, "area": 9000, "conf": 3}],
                          "bucket": None}
    c._sent = []
    c.link.send_judge = lambda r, ok: (c._sent.append(("RSP", ok)), (True, 1))[1]
    c.link.send_aim = lambda r, ok: (c._sent.append(("AIM", ok)), (True, 1))[1]
    for k, v in kw.items():
        setattr(c, k, v)
    return c, cam


def main():
    print("=" * 62)
    print(" 重复 STOP 只识别一次")
    print("=" * 62)

    print("\n[1] 第一次 STOP：正常识别（会取帧）")
    c, cam = build()
    c.on_stop(1, 3, 1)
    n1 = cam.n
    check("取了帧（真的识别了）", n1 > 0, "%d 帧" % n1)
    check("回了 RSP", any(s[0] == "RSP" for s in c._sent), str(c._sent[:2]))

    print("\n[2] 紧接着又一条 STOP（同工位同位置，req 不同）-> 不识别，直接重发")
    c._sent = []
    before = cam.n
    c.on_stop(2, 3, 1)
    check("没有再取帧", cam.n == before, "%d -> %d" % (before, cam.n))
    check("重发了 RSP", any(s[0] == "RSP" for s in c._sent), str(c._sent[:2]))

    print("\n[3] 再来一条（还是同一位置）-> 仍然不识别")
    c._sent = []
    before = cam.n
    c.on_stop(3, 3, 1)
    check("没有再取帧", cam.n == before, "%d -> %d" % (before, cam.n))

    print("\n[4] 不同位置（idx 变了）-> 应该重新识别")
    c._sent = []
    before = cam.n
    c.on_stop(4, 3, 2)
    check("重新取了帧", cam.n > before, "%d -> %d" % (before, cam.n))

    print("\n[5] 超过时间窗口后，同位置会重新识别")
    c, cam = build(stop_repeat_s=0.2)
    c.on_stop(10, 3, 2)
    before = cam.n
    time.sleep(0.35)
    c.on_stop(11, 3, 2)
    check("窗口过了会重新识别", cam.n > before, "%d -> %d" % (before, cam.n))

    print("\n[6] 窗口设 0 = 不去重（老行为）")
    c, cam = build(stop_repeat_s=0.0)
    c.on_stop(20, 3, 1)
    before = cam.n
    c.on_stop(21, 3, 1)
    check("重复 STOP 也会重新识别", cam.n > before, "%d -> %d" % (before, cam.n))

    print("\n[7] 重复 STOP 的重发内容 = 上次的 RSP/AIM")
    c, cam = build()
    c.task_colors = {"ball": "green", "frustum": "darkblue"}   # 目标绿，但眼前是红
    c.target_word = "green"
    c.on_stop(30, 3, 1)
    first = list(c._sent)
    c._sent = []
    c.on_stop(31, 3, 1)
    check("重发的是 RSP NO", c._sent and c._sent[0][1] is False,
          "第一次 %s / 重发 %s" % (first, c._sent))

    print("\n" + "=" * 62)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 62)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
