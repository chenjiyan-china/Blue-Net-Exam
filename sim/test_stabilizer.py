#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""目标稳定器自测（不需要相机）

运行: python test_stabilizer.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "pi"))

from stabilizer import Stabilizer        # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, extra))


def item(cx, cy, w=100, h=140, color="black", kind="frustum", r=70):
    return {"color": color, "kind": kind, "cx": cx, "cy": cy,
            "w": w, "h": h, "r": r, "area": w * h, "conf": 1, "hsv": (0, 0, 0)}


def test_debounce():
    print("\n[1] 去抖：连续 2 帧才显示")
    s = Stabilizer(min_hits=2)
    out = s.update([item(300, 200)])
    check("第 1 帧不输出", len(out) == 0, str(len(out)))
    out = s.update([item(302, 201)])
    check("第 2 帧输出", len(out) == 1, str(len(out)))


def test_hold():
    print("\n[2] 保持：偶尔丢一帧不消失")
    s = Stabilizer(min_hits=1, hold=3)
    s.update([item(300, 200)])
    for _ in range(3):
        out = s.update([])          # 连续 3 帧没检测到
        check("丢帧仍保持", len(out) == 1, str(len(out)))
    out = s.update([])              # 第 4 帧
    check("超过 hold 后消失", len(out) == 0, str(len(out)))


def test_smooth():
    print("\n[3] 平滑：抖动被压住")
    s = Stabilizer(min_hits=1, alpha=0.4)
    s.update([item(300, 200)])
    out = s.update([item(320, 200)])     # 突然跳 20px
    check("中心被平滑", out[0]["cx"] < 320, "cx=%d" % out[0]["cx"])
    check("但仍朝目标移动", out[0]["cx"] > 300, "cx=%d" % out[0]["cx"])


def test_two_same_color():
    print("\n[4] 同色两个目标不会互相抢")
    s = Stabilizer(min_hits=2, max_dist=80)
    s.update([item(100, 200), item(400, 200)])
    out = s.update([item(104, 202), item(404, 198)])
    check("两个都在", len(out) == 2, str([d["cx"] for d in out]))
    if len(out) == 2:
        check("左右顺序正确", out[0]["cx"] < out[1]["cx"],
              str([d["cx"] for d in out]))


def test_swap_resistant():
    print("\n[5] 目标消失后不串到别的目标")
    s = Stabilizer(min_hits=1, max_dist=50)
    s.update([item(100, 200)])
    out = s.update([item(400, 200, color="green")])   # 完全不同的位置+颜色
    check("旧目标被保持、新目标另起", len(out) == 2,
          str([(d["color"], d["cx"]) for d in out]))


def main():
    print("=" * 52)
    print(" 目标稳定器自测（纯软件）")
    print("=" * 52)
    test_debounce()
    test_hold()
    test_smooth()
    test_two_same_color()
    test_swap_resistant()
    print("\n" + "=" * 52)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 52)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
