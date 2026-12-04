#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M4 多帧一致判色的自测

现场：眼前不是红圆台，却回了 YES —— 因为转盘把红圆台转到后面时，
某一帧它在画面里偏大/偏中，单帧判色就通过了。

现在要求：连看 N 帧，**每帧都得是目标色、而且位置一致（同一颗）**才算数。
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


def fr(color, cx=300, cy=250, area=9000):
    return {"color": color, "kind": "frustum", "shape": "F", "cx": cx,
            "cy": cy, "r": 40, "area": area, "conf": 3}


class SeqCam:
    def __init__(self, seq):
        self.seq = seq
        self.i = 0

    def grab(self):
        f = Frame()
        f.items = list(self.seq[min(self.i, len(self.seq) - 1)])
        self.i += 1
        return f


def build(judge_frames, **kw):
    """judge_frames 是"判色那几帧"要看到的内容；前面补 2 帧给初次扫描"""
    seq = [judge_frames[0], judge_frames[0]] + list(judge_frames)
    a, b = make_fake_pair()
    c = PiController(SerialLink(a), SeqCam(seq), None, verbose=False)
    c._real_detect = False
    c.frames = 1
    c.mode = "servo"
    c.aim_offset_px = 0
    c.m4_centered = True
    c.judge_settle = 0.0            # 本测试只看"多帧一致"，不看保护时间
    c.judge_frames = 3
    c.task_colors = {"ball": "green", "frustum": "red"}
    c.target_word = "red"
    c.detect = lambda f: {"items": [dict(i) for i in f.items], "bucket": None}
    c._sent = []
    c.link.send_judge = lambda r, ok: (c._sent.append(("RSP", ok)), (True, 1))[1]
    c.link.send_aim = lambda r, ok: (c._sent.append(("AIM", ok)), (True, 1))[1]
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def judge(c):
    c._sent = []
    c.on_m4_stop(1, phase=1)
    rsp = [s for s in c._sent if s[0] == "RSP"]
    return rsp[0][1] if rsp else None


def main():
    print("=" * 62)
    print(" M4 多帧一致判色")
    print("=" * 62)

    print("\n[1] 3 帧都是红、位置几乎不动 -> YES")
    c = build([[fr("red", 300)], [fr("red", 305)], [fr("red", 298)]])
    check("YES", judge(c) is True, str(c._sent[:1]))

    print("\n[2] 只有 1 帧红，其它是蓝 -> NO（现场那个 bug）")
    c = build([[fr("darkblue", 300)], [fr("red", 300)], [fr("darkblue", 302)]])
    check("NO", judge(c) is False, str(c._sent[:1]))

    print("\n[3] 3 帧都是红，但位置跳了 200 px（换了颗）-> NO")
    c = build([[fr("red", 300)], [fr("red", 500)], [fr("red", 300)]])
    check("NO", judge(c) is False, str(c._sent[:1]))

    print("\n[4] --judge-votes 2：2/3 帧红就够 -> YES")
    c = build([[fr("red", 300)], [fr("red", 302)], [fr("darkblue", 300)]],
              judge_votes=2)
    check("YES", judge(c) is True, str(c._sent[:1]))

    print("\n[5] 一帧都没看到 -> NO")
    c = build([[], [], []])
    check("NO", judge(c) is False, str(c._sent[:1]))

    print("\n[6] --frustum-pick lowest：挑画面最下方那颗（最近）")
    c = build([[fr("red", 300, cy=200, area=20000),
                fr("darkblue", 320, cy=400, area=9000)]],
              frustum_pick_mode="lowest", m4_centered=False,
              judge_settle=0.0)
    picked = c._nearest_frustum(c.camera.grab())
    check("挑到最下方的深蓝", picked and picked["color"] == "darkblue",
          str(picked and (picked["color"], picked["cy"])))

    print("\n[7] 默认 largest：同一画面会挑面积大的红（对照）")
    c = build([[fr("red", 300, cy=200, area=20000),
                fr("darkblue", 320, cy=400, area=9000)]],
              frustum_pick_mode="largest", m4_centered=False)
    picked = c._nearest_frustum(c.camera.grab())
    check("挑到面积大的红", picked and picked["color"] == "red",
          str(picked and (picked["color"], picked["area"])))


    print("\n[8] 只有画面边缘的红色（x=600）-> 带子外，判 NO")
    c = build([[fr("red", 600, cy=40, area=15000)]])
    check("NO（边缘不参与判定）", judge(c) is False, str(c._sent[:1]))

    print("\n[9] 近处红色(y=350) + 边缘红色(y=40) -> 挑近的，YES")
    c = build([[fr("red", 300, cy=350, area=12000),
                fr("red", 600, cy=40, area=25000)]])
    check("YES（挑的是近处那颗）", judge(c) is True, str(c._sent[:1]))

    print("\n[10] 近处是蓝、边缘是红 -> 挑近的蓝 -> NO（不被边缘红骗）")
    c = build([[fr("darkblue", 300, cy=350, area=12000),
                fr("red", 600, cy=40, area=25000)]])
    check("NO", judge(c) is False, str(c._sent[:1]))


    print("\n[11] 开了面积闸（judge_min_area=40000）：面积不够 -> NO")
    c = build([[fr("red", 300, cy=350, area=25000)]] * 3, judge_min_area=40000)
    check("NO（面积不够）", judge(c) is False, str(c._sent[:1]))

    print("\n[12] 开了面积闸：面积够 -> YES")
    c = build([[fr("red", 300, cy=350, area=45000)]] * 3, judge_min_area=40000)
    check("YES", judge(c) is True, str(c._sent[:1]))

    print("\n[13] 面积闸默认关闭（0）：25000 也能过")
    c = build([[fr("red", 300, cy=350, area=25000)]] * 3)
    check("YES", judge(c) is True, str(c._sent[:1]))

    print("\n" + "=" * 62)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 62)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
