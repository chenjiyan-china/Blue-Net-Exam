#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""二维码识别子包

对外只用这三样东西：

    from qr import decode_frame, parse_qr, describe

    code, info = decode_frame(bgr)      # 一帧图像 → '2+5+3'
    colors = parse_qr(code)             # ('G', 'D', 'K')
    text = describe(code)               # '排爆物=绿  救援目标=深蓝  安置区=黑'

模块划分
--------
    qr/task.py     规则解析（A+B+C → 三个颜色代号）
    qr/auto.py     解码引擎（先定位、再紧裁放大、多阈值重试）
    qr/scan.py     实时扫码工具（摄像头/图片，带标注界面）
    qr/analyze.py  批量分析二维码照片（算像素宽度/距离/世界坐标）
    qr/bench.py    新旧解码链路跑分

依赖：opencv-python、numpy（analyze 还要 Pillow 可选）
"""

__all__ = [
    "parse_qr", "describe", "to_message_fields",
    "COLOR_NAME", "COLOR_WORD", "EXPLOSIVE", "RESCUE", "ZONE",
    "decode_frame", "take_one",
]

_TASK_NAMES = {"parse_qr", "describe", "to_message_fields",
               "COLOR_NAME", "COLOR_WORD", "EXPLOSIVE", "RESCUE", "ZONE"}


def __getattr__(name):
    """懒加载：只用 task 的时候不会被迫装 cv2"""
    if name in _TASK_NAMES:
        from . import task
        return getattr(task, name)
    if name == "decode_frame":
        from .auto import decode_frame
        return decode_frame
    if name == "take_one":
        from .scan import take_one
        return take_one
    raise AttributeError("module 'qr' has no attribute %r" % name)
