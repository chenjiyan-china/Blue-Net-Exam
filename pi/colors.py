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
