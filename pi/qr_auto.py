#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""二维码解码引擎：先定位、再紧裁放大、多二值化重试

思路来自开源项目 GKS_Competition 的 tasks/_qr_auto.py（2026-10-23 重构）：
「检测器解不出也给位置」→ 按检测框紧裁 → 放大 → CLAHE → 多种二值化轮试。
那份代码用 zxing；我们用 OpenCV 的 QRCodeDetectorAruco（定位更稳）+ 经典检测器。

为什么需要它（我们的实测场景）
------------------------------
停车位置上二维码可能只有 50~150px 宽，全帧直接 detectAndDecode 解码率很低；
固定裁剪又对位置敏感。先定位再按框放大，能把「码太小」这个主要失败原因消掉。

对外接口
--------
    from qr_auto import decode_frame
    code, info = decode_frame(bgr, deadline=time.time()+2.0)
    # info = {"stage": ..., "ms": ..., "cands": n, "qr_px": px}

阶段（命中即返回，越靠前越便宜）
--------------------------------
1. zxing-full  : 全帧直接解（约 10~20ms）
2. clahe-full  : 定位失败时全帧 CLAHE 再试
3. zoom        : 候选框紧裁 ×(1.6, 2.3) → 放大到 960 → 多二值化
4. ladder      : 定位彻底失败时中心裁剪阶梯 0.10~0.50
5. upscale2    : 预算够时全帧 2x 上采样再走一遍 zoom/ladder
"""
import time

import cv2
import numpy as np

_TARGET = 960              # 裁剪后放大到的边长
_MARGINS = (1.6, 2.3)      # 裁剪边距（相对检测框边长），1.6 实测最优
_LADDER = (0.10, 0.14, 0.19, 0.26, 0.36, 0.50)
_UPSCALE2_MIN_BUDGET_S = 0.6
_UPSCALE2_FACTOR = 2.0
_MAX_CANDS = 3

_CLAHE = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))

_ARUCO = None
_CLASSIC = None


def _detectors():
    """懒加载：Aruco 版定位更稳，失败再退回经典版"""
    global _ARUCO, _CLASSIC
    if _ARUCO is None:
        try:
            _ARUCO = cv2.QRCodeDetectorAruco()
        except Exception:
            _ARUCO = False
    if _CLASSIC is None:
        try:
            _CLASSIC = cv2.QRCodeDetector()
        except Exception:
            _CLASSIC = False
    return [d for d in (_ARUCO, _CLASSIC) if d]


def _text_of(t):
    if isinstance(t, (bytes, bytearray)):
        try:
            return t.decode("utf-8", "ignore").strip()
        except Exception:
            return ""
    return (t or "").strip()


def _is_code(t):
    """赛题格式 A+B+C（如 2+5+3）；也接受纯三位数字"""
    if not t:
        return False
    t = t.strip()
    if len(t) == 5 and t[1] == "+" and t[3] == "+":
        return t[0].isdigit() and t[2].isdigit() and t[4].isdigit()
    return len(t) == 3 and t.isdigit()


# ---------------------------------------------------------------- 二值化变体
def _otsu(g):
    _, b = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return b


def _adaptive(g):
    return cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                                 cv2.THRESH_BINARY, 31, 5)


def _variants(g):
    """从便宜到贵：原图 → CLAHE → Otsu → 自适应"""
    yield g
    yield _CLAHE.apply(g)
    yield _otsu(g)
    yield _adaptive(g)


# ---------------------------------------------------------------- 基础操作
def _scan(img):
    """一次扫描同时拿「解出的文本」和「检测框」—— 避免 detect 再跑一遍。

    返回 (text|None, [(cx,cy,w,h), ...])
    """
    texts = None
    quads = []
    for det in _detectors():
        try:
            data, pts, _ = det.detectAndDecode(img)
        except Exception:
            continue
        t = _text_of(data)
        if t and texts is None:
            texts = t
        if pts is not None:
            try:
                arr = np.array(pts, dtype=np.float32).reshape(-1, 4, 2)
            except Exception:
                arr = []
            for quad in arr:
                x, y = quad[:, 0], quad[:, 1]
                w, h = float(x.max() - x.min()), float(y.max() - y.min())
                if w >= 8 and h >= 8:
                    quads.append((float(x.mean()), float(y.mean()), w, h))
        if texts:
            break          # 解出来了就不用再换检测器
    quads.sort(key=lambda c: -(c[2] * c[3]))
    return texts, quads[:_MAX_CANDS]


def _decode_any(img):
    """只要文本"""
    return _scan(img)[0]


def _detect_quads(gray):
    """只定位不解码。返回 [(cx, cy, w, h)]，按面积从大到小"""
    return _scan(gray)[1]


def _crop_around(gray, cx, cy, side):
    H, W = gray.shape[:2]
    side = int(max(24, min(side, min(H, W))))
    x0 = max(0, min(W - side, int(round(cx - side / 2.0))))
    y0 = max(0, min(H - side, int(round(cy - side / 2.0))))
    return gray[y0:y0 + side, x0:x0 + side]


def _crop_center(gray, ratio):
    H, W = gray.shape[:2]
    return _crop_around(gray, W / 2.0, H / 2.0, int(min(H, W) * ratio))


def _try_tile(tile, deadline):
    """一张裁剪 → 放大到 960 → 多二值化轮试"""
    if tile is None or tile.size < 64:
        return None
    up = cv2.resize(tile, (_TARGET, _TARGET), interpolation=cv2.INTER_LINEAR)
    for v in _variants(up):
        if deadline is not None and time.time() > deadline:
            return None
        t = _decode_any(v)
        if _is_code(t):
            return t
    return None


def _remaining(deadline):
    return float("inf") if deadline is None else (deadline - time.time())


# ---------------------------------------------------------------- 主入口
def decode_frame(bgr, deadline=None, allow_upscale2=False, max_ms=800):
    """一帧 → 任务码。返回 (code|None, info)

    max_ms: 不给 deadline 时的单帧预算（默认 800ms）。实时扫描请给 300~500。
    allow_upscale2: 全帧 2x 上采样，很贵（Pi 上 ~3s），默认关。
    """
    t0 = time.time()
    info = {"stage": "no-frame", "ms": 0.0, "cands": 0, "qr_px": 0}
    if bgr is None:
        return None, info
    if deadline is None:
        deadline = t0 + max_ms / 1000.0

    gray = bgr if bgr.ndim == 2 else cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    def done(code, stage):
        info["stage"] = stage
        info["ms"] = (time.time() - t0) * 1000.0
        return code, info

    # ---- 阶段 1：全帧直接解（同时拿到检测框，不重复跑 detect）----
    t, cands = _scan(gray)
    if _is_code(t):
        return done(t, "full")
    src = gray

    # ---- 阶段 2：全帧 CLAHE 再试（偏亮/偏暗场景）----
    if not cands:
        gc = _CLAHE.apply(gray)
        t, cands = _scan(gc)
        if _is_code(t):
            return done(t, "clahe-full")
        if cands:
            src = gc

    info["cands"] = len(cands)
    if cands:
        info["qr_px"] = int(max(cands[0][2], cands[0][3]))

    # ---- 阶段 3：候选框紧裁 + 放大 ----
    for (cx, cy, bw, bh) in cands:
        for margin in _MARGINS:
            if _remaining(deadline) <= 0:
                return done(None, "deadline")
            tile = _crop_around(src, cx, cy, int(max(bw, bh, 24) * margin))
            t = _try_tile(tile, deadline)
            if t:
                return done(t, "zoom")

    # ---- 阶段 4：中心裁剪阶梯（定位彻底失败）----
    for ratio in _LADDER:
        if _remaining(deadline) <= 0:
            return done(None, "deadline")
        t = _try_tile(_crop_center(gray, ratio), deadline)
        if t:
            return done(t, "ladder")

    # ---- 阶段 5：全帧 2x 上采样再定位（很贵，默认关）----
    if allow_upscale2 and _remaining(deadline) > _UPSCALE2_MIN_BUDGET_S:
        g2 = cv2.resize(gray, None, fx=_UPSCALE2_FACTOR, fy=_UPSCALE2_FACTOR,
                        interpolation=cv2.INTER_CUBIC)
        t, c2 = _scan(g2)
        if _is_code(t):
            return done(t, "upscale2")
        if not c2:
            g2c = _CLAHE.apply(g2)
            t, c2 = _scan(g2c)
            if _is_code(t):
                return done(t, "upscale2")
            if c2:
                g2 = g2c
        for (cx, cy, bw, bh) in c2[:2]:
            for margin in _MARGINS:
                if _remaining(deadline) <= 0:
                    return done(None, "deadline")
                tile = _crop_around(g2, cx, cy, int(max(bw, bh, 32) * margin))
                t = _try_tile(tile, deadline)
                if t:
                    return done(t, "upscale2-zoom")

    return done(None, "miss")


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    import sys

    for path in sys.argv[1:]:
        img = cv2.imread(path)
        if img is None:
            print("%-40s 读不了" % path)
            continue
        code, info = decode_frame(img)
        print("%-40s %-14s %-12s %6.0fms cands=%d qr=%dpx"
              % (path.split("/")[-1], code or "MISS", info["stage"],
                 info["ms"], info["cands"], info["qr_px"]))
