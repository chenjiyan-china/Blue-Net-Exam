#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""颜色代号表：字母 ↔ 颜色名

任务 1（二维码）拿到的是**字母**（R/G/B/Y/L/D/K），识别用的是**颜色名**
（red/green/blue/...），这里统一一处，避免到处各写一份。

单独放一个文件，是为了让 pi_main 不再依赖 qr/ 包 ——
二维码识别属于任务 1（队友负责），我这边只消费它的结果。
"""

COLOR_WORD = {
    "R": "red",
    "G": "green",
    "B": "blue",
    "Y": "yellow",
    "L": "lightblue",
    "D": "darkblue",
    "K": "black",
}

COLOR_NAME = {v: k for k, v in COLOR_WORD.items()}

# 小球只有红绿蓝（任务 2）
BALL_COLORS = ("red", "green", "blue")

# 圆台可能有这几种（任务 3）
FRUSTUM_COLORS = ("red", "yellow", "green", "lightblue", "darkblue", "black")


def to_letter(word, default="?"):
    """颜色名 -> 单字母（串口里用）"""
    return COLOR_NAME.get(word, default)


def to_word(letter, default=None):
    """单字母 -> 颜色名"""
    return COLOR_WORD.get(str(letter).upper()[:1], default)


# ---------------- 二维码三位码的数字含义 ----------------
# A（排爆物=小球）1=蓝 2=绿 3=红
BALL_BY_CODE = {1: "blue", 2: "green", 3: "red"}
# B（救援目标=圆台）1=红 2=黄 3=绿 4=浅蓝 5=深蓝 6=黑
FRUSTUM_BY_CODE = {1: "red", 2: "yellow", 3: "green",
                   4: "lightblue", 5: "darkblue", 6: "black"}
# C（安置区）1=红 2=蓝 3=黑
ZONE_BY_CODE = {1: "red", 2: "blue", 3: "black"}


def from_codes(a, b, c):
    """三位数字 -> (小球色, 圆台色, 安置区色)；越界返回 None"""
    try:
        a, b, c = int(a), int(b), int(c)
    except (TypeError, ValueError):
        return None
    if a not in BALL_BY_CODE or b not in FRUSTUM_BY_CODE or c not in ZONE_BY_CODE:
        return None
    return BALL_BY_CODE[a], FRUSTUM_BY_CODE[b], ZONE_BY_CODE[c]
