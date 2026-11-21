#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""二维码任务解析（A+B+C 格式）

规则原文：
    第一项 A = 排爆物颜色：1蓝 2绿 3红
    第二项 B = 救援目标颜色：1红 2黄 3绿 4浅蓝 5深蓝 6黑
    第三项 C = 安置区编号：1红 2蓝 3黑

示例：
    "2+5+3"  →  绿排爆物 / 深蓝救援目标 / 黑色安置区

用法:
    from qr_task import parse_qr, describe

    parse_qr("2+5+3")      -> ("G", "D", "K")
    describe("2+5+3")      -> "排爆物=绿  救援目标=深蓝  安置区=黑"
"""
import re

# 排爆物颜色
EXPLOSIVE = {"1": "B", "2": "G", "3": "R"}

# 救援目标颜色（注意：浅蓝 L 和 深蓝 D 是两种，容易混）
RESCUE = {"1": "R", "2": "Y", "3": "G", "4": "L", "5": "D", "6": "K"}

# 安置区
ZONE = {"1": "R", "2": "B", "3": "K"}

# 颜色代号 → 中文
COLOR_NAME = {
    "R": "红", "G": "绿", "B": "蓝", "Y": "黄",
    "L": "浅蓝", "D": "深蓝", "K": "黑", "?": "未知",
}

# 颜色代号 → 英文单词（和 ball_color.py 的 COLORS 键对齐）
COLOR_WORD = {
    "R": "red", "G": "green", "B": "blue", "Y": "yellow",
    "L": "lightblue", "D": "darkblue", "K": "black", "?": "unknown",
}

# 颜色代号 → HSV 参考范围（OpenCV: H 0-180）
# 注意：浅蓝/深蓝 主要靠 V 区分，现场必须重新标定！
HSV_REF = {
    "R": [(0, 120, 70), (10, 255, 255)],
    "G": [(40, 80, 50), (85, 255, 255)],
    "B": [(95, 120, 80), (115, 255, 255)],    # 一般蓝
    "Y": [(20, 100, 100), (35, 255, 255)],
    "L": [(90, 60, 140), (115, 255, 255)],    # 浅蓝：S 低、V 高
    "D": [(100, 150, 30), (125, 255, 110)],   # 深蓝：S 高、V 低
    "K": [(0, 0, 0), (180, 70, 60)],
}

_PATTERN = re.compile(r"^\s*(\d)\s*\+\s*(\d)\s*\+\s*(\d)\s*$")


def parse_qr(text):
    """把 '2+5+3' 解析成 ('G','D','K')；非法返回 None"""
    if not text:
        return None
    m = _PATTERN.match(text)
    if not m:
        return None
    a, b, c = m.groups()
    if a not in EXPLOSIVE or b not in RESCUE or c not in ZONE:
        return None
    return EXPLOSIVE[a], RESCUE[b], ZONE[c]


def describe(text):
    """人类可读的描述，解析失败返回 None"""
    r = parse_qr(text)
    if not r:
        return None
    a, b, c = r
    return "排爆物=%s  救援目标=%s  安置区=%s" % (
        COLOR_NAME[a], COLOR_NAME[b], COLOR_NAME[c])


def to_message_fields(text):
    """转成串口 TASK 消息的三个参数；失败返回 None"""
    r = parse_qr(text)
    return None if not r else list(r)


if __name__ == "__main__":
    tests = ["2+5+3", "1+1+1", "3+6+2", "2+5", "4+1+1", "2+7+3", " 2 + 5 + 3 "]
    for t in tests:
        print("%-12r -> %-18r %s" % (t, parse_qr(t), describe(t)))
