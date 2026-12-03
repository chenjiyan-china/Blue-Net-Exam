#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""M3 画面里有两个球时，该挑哪一个 —— 自测

现场问题：前面一个球不是目标色，目标球在画面边上。
以前"只要画面里有目标色就 YES"，然后对中又挑了面积最大的那个 ->
判色和对中不是同一颗球 -> 夹错。

现在规则：判色和对中都走 vision 里的 _pick：
    1. 只在夹爪竖直线 ±pick_band 的带子里找（带子里没有才放开）
    2. 带子里按 面积 × 靠中 打分取最高
    3. 判色只判这一颗，对中也只对这颗

不需要相机、不需要串口。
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


class Cam:
    def grab(self):
        return Frame()


class Frame:
    shape = (480, 640, 3)


def make(items, **kw):
    a, b = make_fake_pair()
    ctrl = PiController(SerialLink(a), Cam(), None, verbose=False)
    ctrl._real_detect = False
    ctrl.frames = 1
    ctrl.task_colors = {"ball": "green", "frustum": "darkblue"}
    ctrl.target_word = "green"
    ctrl.aim_offset_px = 0
    ctrl.pick_mode = "center"
    ctrl.pick_band = 0.35
    ctrl.detect = lambda f: {"items": [dict(i) for i in items], "bucket": None}
    for k, v in kw.items():
        setattr(ctrl, k, v)
    return ctrl


def ball(color, cx, area=6000):
    return {"color": color, "kind": "ball", "shape": "B", "cx": cx, "cy": 260,
            "r": 40, "area": area, "conf": 3}


def fr(color, cx, area=8000):
    return {"color": color, "kind": "frustum", "shape": "F", "cx": cx,
            "cy": 250, "r": 40, "area": area, "conf": 3}


def main():
    print("=" * 60)
    print(" M3 两个球时挑哪一个")
    print("=" * 60)

    print("\n[1] 正前方是红球，目标绿球在右边边缘（大）")
    items = [ball("red", 320, 7000), ball("green", 60, 9000)]
    c = make(items)
    check("判色 = NO（正前方不是目标）", c._match("ball", "green", 3) is False)
    picked = c._pick(items, 640)
    check("挑中的是正前方那个红球", picked["color"] == "red", str(picked["color"]))

    print("\n[2] 正前方是绿球，红球在左边边缘（更大）")
    items = [ball("green", 320, 6000), ball("red", 40, 12000)]
    c = make(items)
    check("判色 = YES", c._match("ball", "green", 3) is True)
    picked = c._pick(items, 640)
    check("挑中的是绿球", picked["color"] == "green", str(picked["color"]))

    print("\n[3] 两个都在带外（都很偏）：退回全画面，仍按靠中挑")
    items = [ball("red", 40, 9000), ball("green", 200, 5000)]
    c = make(items, pick_band=0.1)
    picked = c._pick(items, 640)
    check("挑更靠中的绿球", picked["color"] == "green", str(picked["color"]))

    print("\n[4] 对中也只对目标色（不会追旁边的红球）")
    items = [ball("red", 500, 20000), ball("green", 300, 6000)]
    c = make(items)
    pos = c._finder_kind("ball", "green")(Frame())
    check("找的是绿球 (300) ", pos and pos[0] == 300, str(pos))

    print("\n[5] pick_mode=any 时退回老行为（谁大算谁）")
    items = [ball("green", 320, 6000), ball("red", 40, 12000)]
    c = make(items, pick_mode="any")
    picked = c._pick(items, 640)
    check("挑了更大的红球", picked["color"] == "red", str(picked["color"]))

    print("\n[6] pick_band 起作用：把目标挤到带外，就不该再挑它")
    items = [ball("red", 320, 7000), ball("green", 100, 9000)]
    c = make(items, pick_band=0.35)     # 带子 = 320 ± 112 -> 绿球 100 在带外
    picked = c._pick(items, 640)
    check("挑的是带内的红球", picked["color"] == "red", str(picked["color"]))


    print("\n[7] M4 转盘：远的小圆台正好在画面中心，近的大圆台在边上")
    items = [fr("darkblue", 282, 4000), fr("red", 60, 20000)]
    c = make(items)
    c.frustum_pick_mode = "largest"
    picked = c._pick(items, 640, mode=c.frustum_pick_mode)
    check("挑的是近的（面积大的）红圆台", picked["color"] == "red",
          str((picked["color"], picked["area"])))
    near = c._nearest_frustum(Frame())
    check("_nearest_frustum 也是它", near["color"] == "red", near["color"])

    print("\n[8] 判色也判这颗近的：目标色在远端（骗不到我们）")
    check("判色 = False（近的是红）", c._match("frustum", "darkblue", 4) is False)

    print("\n[9] 最近那个就是目标色 -> True")
    items = [fr("darkblue", 60, 20000), fr("red", 282, 4000)]
    c = make(items)
    c.frustum_pick_mode = "largest"
    check("判色 = True", c._match("frustum", "darkblue", 4) is True)

    print("\n[10] frustum_pick_mode=center 时才用带子（对照）")
    items = [fr("darkblue", 282, 4000), fr("red", 60, 20000)]
    c = make(items)
    picked = c._pick(items, 640, mode="center")
    check("center 模式挑画面中间的深蓝", picked["color"] == "darkblue",
          str((picked["color"], picked["area"])))


    print("\n[11] 判色认的是中间那颗，对中不许改对边上那颗")
    items = [ball("red", 339), ball("red", 35, area=6000)]
    c = make(items)
    c.aim_offset_px = -38
    c.detect = lambda f: {"items": [dict(i) for i in items], "bucket": None}
    check("判色 YES", c._match("ball", "red", 3) is True)
    check("记住的是中间那颗", c._last_pick and c._last_pick[0] == 339,
          str(c._last_pick))

    # 对中第一帧：中间那颗被"底部忽略线"吃掉，只剩边上的
    only_edge = [ball("red", 35, area=6000)]
    finder = c._finder_kind("ball", "red")
    c.detect = lambda f: {"items": [dict(i) for i in only_edge], "bucket": None}
    pos = finder(Frame())
    check("第一帧丢：先返回 None（不急着改对别的球）", pos is None, str(pos))
    pos = finder(Frame())
    check("第二帧还是丢：改认当前这颗（不再硬找旧位置）",
          pos is not None and pos[0] == 35, str(pos))

    # 改认之后要保持一致：画面里出现两颗时，继续跟"已认下的那颗"
    items = [ball("red", 339), ball("red", 35, area=6000)]
    c.detect = lambda f: {"items": [dict(i) for i in items], "bucket": None}
    pos = finder(Frame())
    check("改认后保持一致（跟 35，不再来回跳）", pos and pos[0] == 35, str(pos))

    print("\n[12] 判色那颗真的走了（超时/跑远）：允许按常规挑")
    c2 = make([ball("red", 320)])
    c2._last_pick = (100, 400, 0)      # 很久以前
    c2.detect = lambda f: {"items": [ball("red", 320)], "bucket": None}
    pos = c2._finder_kind("ball", "red")(Frame())
    check("超时后用当前画面那颗", pos and pos[0] == 320, str(pos))

    print("\n" + "=" * 60)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
