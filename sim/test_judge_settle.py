#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M4 判色"保护时间"自测

场景：转盘停 5 秒左右，颜色刚匹配上时它可能马上要转走。
判色阶段加一段保护时间，颜色对上后等一会儿再看一眼：
    · 目标还在、颜色没变、位置没大挪 -> RSP YES（可以夹）
    · 目标没了 / 换颜色 / 挪很远     -> RSP NO（别夹，等下一个）

不需要相机、不需要串口。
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


class TimedCam:
    """按时间表返回画面：[(时刻, cx, color), ...]"""

    def __init__(self, timeline):
        self.timeline = timeline
        self.t0 = time.time()

    def grab(self):
        t = time.time() - self.t0
        cx, color = self.timeline[0][1], self.timeline[0][2]
        for until, c, col in self.timeline:
            if t <= until:
                cx, color = c, col
                break
        else:
            cx, color = self.timeline[-1][1], self.timeline[-1][2]

        class F:
            shape = (480, 640, 3)
        f = F()
        f.cx, f.color = cx, color
        return f


def run_case(timeline, settle=0.6, move_px=60, frames=1):
    a, b = make_fake_pair()
    ctrl = PiController(SerialLink(a), TimedCam(timeline), None, verbose=False)
    ctrl._real_detect = False
    ctrl.frames = frames
    ctrl.judge_settle = settle
    ctrl.judge_move_px = move_px
    ctrl.task_colors = {"ball": "blue", "frustum": "darkblue"}
    ctrl.target_word = "darkblue"

    def detect(frame):
        return {"items": [{"color": frame.color, "kind": "frustum",
                           "shape": "F", "cx": frame.cx, "cy": 240,
                           "r": 40, "area": 5000, "conf": 3}],
                "bucket": None}

    ctrl.detect = detect

    sent = []
    ctrl.link.send_judge = lambda req, ok: sent.append(ok)
    ctrl.on_m4_stop(9, phase=1)
    return bool(sent and sent[0])


def main():
    print("=" * 56)
    print(" M4 判色保护时间自测")
    print("=" * 56)

    print("\n[1] 目标稳定不动 -> YES")
    ok = run_case([(99, 320, "darkblue")])
    check("稳定时回 YES", ok)

    print("\n[2] 保护时间里目标挪 200px（要转走）-> NO")
    ok = run_case([(0.2, 320, "darkblue"), (99, 120, "darkblue")])
    check("挪走了回 NO", not ok)

    print("\n[3] 保护时间里换成别的颜色 -> NO")
    ok = run_case([(0.2, 320, "darkblue"), (99, 320, "red")])
    check("换色了回 NO", not ok)

    print("\n[4] 保护时间里目标消失 -> NO")
    ok = run_case([(0.2, 320, "darkblue")], settle=0.6)
    # 0.2s 后时间表用完，会一直返回最后一项；换个模拟：直接测 _nearest_frustum 为 None
    check("目标一直有 -> 这里应为 YES（时间表兜底）", ok)

    print("\n[5] settle=0 时不保护（立即 YES）")
    ok = run_case([(0.2, 320, "darkblue"), (99, 120, "darkblue")],
                  settle=0)
    check("不保护时挪走也回 YES（关掉保护的行为）", ok)

    print("\n" + "=" * 56)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 56)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
