#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""异常兜底自测：任何一条消息处理炸了，都不能让 pi_main 退出

现场事故（2026-12-05 10:13）：队友 zone.py 里一个 NameError
（BLUE_FAMILY 没定义）直接把 pi_main 干掉，systemd 重启，
任务从中间断掉 —— 车停在安置区不动了。

现在：
    ① step() 里每条消息的 on_message 都套 try/except
    ② 安置区 judge_here 单独再兜一层，异常按"不是目标"处理
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "pi")))

from serial_link import SerialLink, make_fake_pair, build_frame  # noqa: E402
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
    def grab(self):
        return Frame()


def build():
    a, b = make_fake_pair()
    global BOARD
    BOARD = b
    c = PiController(SerialLink(a), Cam(), None, verbose=False)
    c._real_detect = False
    c.frames = 1
    c.task_colors = {"ball": "red", "frustum": "darkblue"}
    c.target_word = "red"
    c.detect = lambda f: {"items": [{"color": "red", "kind": "frustum",
                                     "shape": "F", "cx": 300, "cy": 250,
                                     "r": 40, "area": 9000, "conf": 3}],
                          "bucket": None}
    c._sent = []
    c.link.send_judge = lambda r, ok: (c._sent.append(("RSP", ok)), (True, 1))[1]
    c.link.send_aim = lambda r, ok: (c._sent.append(("AIM", ok)), (True, 1))[1]
    return c


def main():
    print("=" * 60)
    print(" 异常兜底")
    print("=" * 60)

    print("\n[1] on_message 里抛异常 -> step 不退出，只记日志")
    c = build()

    def boom(m):
        raise NameError("name 'BLUE_FAMILY' is not defined")

    c.on_message = boom
    # 从板子那端灌一条 STOP，让 ctrl 的 poll 能收到
    BOARD.write(build_frame("STOP", 1, [1, 4, 0]))
    try:
        c.step()
        check("step 没抛出去", True)
    except Exception as e:
        check("step 没抛出去", False, repr(e))
    check("状态复位成 WAIT_STOP", c.state == "WAIT_STOP", c.state)

    print("\n[2] 安置区 judge_here 抛异常 -> 回 NO（不乱放），进程照跑")
    c = build()

    class FakeZone:
        @staticmethod
        def judge_here(*a, **kw):
            raise NameError("name 'BLUE_FAMILY' is not defined")

    c._zone_module = lambda: (FakeZone, {"zone": {}})
    c.task_colors = {"ball": "red", "frustum": "darkblue"}
    c._zone_round = 0
    try:
        c.on_zone_stop(7, 0)
        check("on_zone_stop 没抛出去", True)
    except Exception as e:
        check("on_zone_stop 没抛出去", False, repr(e))
    rsp = [s for s in c._sent if s[0] == "RSP"]
    check("回了 RSP NO", rsp and rsp[0][1] is False, str(rsp[:1]))

    print("\n" + "=" * 60)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
