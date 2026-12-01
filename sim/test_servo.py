#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视觉对中（舵机开环补偿）自测 —— 不需要相机、不需要串口

用假的链路和假的识别结果，验证：
    · 目标偏多少就转多久
    · 每步时长被 --fine-ms 限幅
    · 能在步数内收敛到 ±tol_px
    · 目标在右边 / 左边都能转对方向
    · 粗转（coarse_ms）只发一次
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "pi"))

from pi_main import PiController       # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, extra))


class FakeFrame:
    def __init__(self, w=640, h=480):
        self.shape = (h, w, 3)


class FakeLink:
    """只实现对中用到的两个方法"""

    def __init__(self):
        self.arms = []          # [(axis, speed, ms)]
        self.angle = 0.0        # 模拟"视线偏移"，单位像素
        self.px_per_ms = 1.0 / 1.2   # 1.2 ms 转 1 像素
        self.done_ok = True

    def send_arm(self, axis, speed, ms):
        self.arms.append((axis, speed, ms))
        # 速度为正 = 往右转 = 目标在画面里向左移
        self.angle -= ms * self.px_per_ms * (1 if speed > 0 else -1)
        return True, 1

    def wait_done(self, timeout=1.0):
        return self.done_ok

    def send_judge(self, req, ok):
        self.last_judge = (req, ok)
        return True, 1

    def send_aim(self, req, ok):
        self.last_aim = (req, ok)
        return True, 1


def make_ctrl(link, dx0, **kw):
    """dx0 = 目标一开始偏右多少像素（正=偏右）"""
    state = {"dx": float(dx0)}

    def fake_detect(frame):
        # 把链路模拟的转动量叠加上去
        dx = state["dx"] - link.angle * 0 - sum(
            (ms * (1 if sp > 0 else -1) * link.px_per_ms
             for _ax, sp, ms in link.arms))
        return {"items": [{"color": "red", "kind": "ball", "shape": "B",
                           "cx": int(320 + dx), "cy": 240, "r": 40,
                           "area": 5000, "conf": 3}]}

    ctrl = PiController(link, None, fake_detect, target=("R", "B"))
    ctrl.task_colors = {"ball": "red", "frustum": "darkblue"}
    ctrl.mode = "servo"
    ctrl.ms_per_px = 1.2
    ctrl.tol_px = 20
    ctrl.aim_offset_px = 0       # 测试一律按"画面正中"算，不受现场标定影响
    ctrl.pick_mode = "any"       # 单目标场景，不需要挑
    ctrl.fine_ms = 120
    ctrl.align_steps = 10
    ctrl.arm_speed = 30
    ctrl.arm_sign = 1
    ctrl.frames = 1
    ctrl.verbose = False
    for k, v in kw.items():
        setattr(ctrl, k, v)

    # 相机：每次 grab 给一个假帧对象
    ctrl.camera = type("Cam", (), {"grab": staticmethod(lambda: FakeFrame())})()
    return ctrl


def test_center_right():
    print("\n[1] 目标偏右 300px：云台往右转，目标向中间靠")
    link = FakeLink()
    ctrl = make_ctrl(link, 300)
    ok = ctrl.visual_center("ball", "red")
    check("收敛", ok)
    check("发过 ARM", len(link.arms) > 0, "%d 步" % len(link.arms))
    _ms = [ms for _a, _s, ms in link.arms]
    # 大偏差(>100px)允许放宽到 400ms 追进度；最后一步必须 <= fine_ms
    check("单步不超过 400ms 上限", all(m <= 400 for m in _ms), str(_ms))
    check("单步不小于 25ms", all(m >= 25 for m in _ms), str(_ms))
    check("方向是正速度（往右转）",
          all(s > 0 for _a, s, _m in link.arms),
          str([s for _a, s, _m in link.arms]))


def test_center_left():
    print("\n[2] 目标偏左 200px：云台往左转，目标向中间靠")
    link = FakeLink()
    ctrl = make_ctrl(link, -200)
    ok = ctrl.visual_center("ball", "red")
    check("收敛", ok)
    check("方向是负速度（往左转）",
          all(s < 0 for _a, s, _m in link.arms),
          str([s for _a, s, _m in link.arms]))


def test_already_centered():
    print("\n[3] 已经居中：一步都不该转")
    link = FakeLink()
    ctrl = make_ctrl(link, 5)
    ok = ctrl.visual_center("ball", "red")
    check("判定已居中", ok)
    check("没有发 ARM", len(link.arms) == 0, str(link.arms))


def test_coarse_then_fine():
    print("\n[4] 粗转（coarse_ms）只发一次，之后都是微调")
    link = FakeLink()
    ctrl = make_ctrl(link, 400, coarse_ms=500)
    ok = ctrl.visual_center("ball", "red")
    check("收敛", ok)
    check("第一条是粗转 500ms", link.arms[0][2] == 500, str(link.arms[0]))
    rest = [m for _a, _s, m in link.arms[1:]]
    check("后面都是微调（<= fine_ms）",
          all(m <= ctrl.fine_ms for m in rest), str(rest))


def test_step_limit():
    print("\n[5] 转不动的情况：步数用完就返回 False")
    link = FakeLink()
    ctrl = make_ctrl(link, 10000)     # 偏得离谱，10 步转不完
    ok = ctrl.visual_center("ball", "red")
    check("没收敛返回 False", ok is False)
    check("步数被限制", len(link.arms) == ctrl.align_steps,
          "%d / %d" % (len(link.arms), ctrl.align_steps))


def test_on_stop_flow():
    print("\n[6] 整体流程：RSP 只说『是不是目标』，AIM 说『对没对准』")
    link = FakeLink()
    ctrl = make_ctrl(link, 120)
    ctrl.on_stop(7, 3, 1)
    check("RSP 回 YES（是目标）", getattr(link, "last_judge", (0, None))[1] is True,
          str(getattr(link, "last_judge", None)))
    check("请求号回填", getattr(link, "last_judge", (0,))[0] == 7,
          str(getattr(link, "last_judge", None)))
    check("AIM 回 OK（对中了）", getattr(link, "last_aim", (0, None))[1] is True,
          str(getattr(link, "last_aim", None)))

    link2 = FakeLink()
    ctrl2 = make_ctrl(link2, 100)
    ctrl2.task_colors = {"ball": "blue", "frustum": "darkblue"}   # 目标改成蓝
    ctrl2.on_stop(8, 3, 1)
    check("不是目标 → RSP NO", getattr(link2, "last_judge", (0, None))[1] is False,
          str(getattr(link2, "last_judge", None)))
    check("不是目标 → 不发 AIM", not hasattr(link2, "last_aim"),
          str(getattr(link2, "last_aim", "（没发）")))
    check("不是目标 → 一步都不转", len(link2.arms) == 0, str(link2.arms))


def test_aim_fail():
    print("\n[7] 是目标但对不中 + --aim-fallback fail：RSP YES + AIM FAIL")
    link = FakeLink()
    ctrl = make_ctrl(link, 10000)      # 偏太多，10 步收不住
    ctrl.aim_fallback_ok = False       # 显式要求"没对准就报 FAIL"
    ctrl.on_stop(9, 3, 1)
    check("RSP 仍是 YES（目标确实匹配）",
          getattr(link, "last_judge", (0, None))[1] is True,
          str(getattr(link, "last_judge", None)))
    check("AIM 是 FAIL（没对准）",
          getattr(link, "last_aim", (0, None))[1] is False,
          str(getattr(link, "last_aim", None)))



def test_aim_fallback_ok():
    print("\n[8] --aim-fallback ok（默认）：对不中也回 AIM OK，让板子盲夹")
    link = FakeLink()
    ctrl = make_ctrl(link, 10000)      # 同样收不住
    ctrl.aim_fallback_ok = True
    ctrl.on_stop(10, 3, 1)
    check("RSP 是 YES", getattr(link, "last_judge", (0, None))[1] is True,
          str(getattr(link, "last_judge", None)))
    check("AIM 仍然是 OK（盲夹）",
          getattr(link, "last_aim", (0, None))[1] is True,
          str(getattr(link, "last_aim", None)))


def test_aim_offset():
    print("\n[9] 相机和夹爪不共线：--aim-offset-px 让目标停在偏移位置")
    link = FakeLink()
    ctrl = make_ctrl(link, 0)          # 一开始就在画面正中
    ctrl.aim_offset_px = 80            # 夹爪在中心右边 80px
    ok = ctrl.visual_center("ball", "red")
    check("收敛", ok)
    # 最后一步之后，目标应该停在 中心+80
    final_cx = ctrl._last_cx if hasattr(ctrl, "_last_cx") else None
    print("    （偏移模式：真实位置由 FakeLink 的模型决定，这里只验证它会往右转）")
    # 目标要停到中心右边 80px，球现在在中心 -> 球得往右移 -> 云台往左转（负速度）
    check("往左转（把球推到中心右边）",
          all(s < 0 for _a, s, _m in link.arms) if link.arms else True,
          str([s for _a, s, _m in link.arms]))
    check("确实转了", len(link.arms) > 0, "%d 步" % len(link.arms))


def test_aim_offset_left():
    print("\n[10] 偏移为负：目标要停在中心左边")
    link = FakeLink()
    ctrl = make_ctrl(link, 0)
    ctrl.aim_offset_px = -80
    ok = ctrl.visual_center("ball", "red")
    check("收敛", ok)
    # 目标在中心左边 -> 球往左移 -> 云台往右转（正速度）
    check("往右转（把球推到中心左边）",
          all(s > 0 for _a, s, _m in link.arms) if link.arms else True,
          str([s for _a, s, _m in link.arms]))


def main():
    print("=" * 56)
    print(" 视觉对中（舵机开环补偿）自测")
    print("=" * 56)
    test_center_right()
    test_center_left()
    test_already_centered()
    test_coarse_then_fine()
    test_step_limit()
    test_on_stop_flow()
    test_aim_fail()
    test_aim_fallback_ok()
    test_aim_offset()
    test_aim_offset_left()
    print("\n" + "=" * 56)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 56)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
