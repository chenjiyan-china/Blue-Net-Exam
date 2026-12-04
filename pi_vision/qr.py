"""二维码：先定位，裁出来放大再解，实在不行再找 A4 纸摆正。

码经常只有几十像素，整帧丢给解码器基本解不出来，所以得先找位置。
"""

import os
import re
import time
from collections import Counter

import cv2
import numpy as np

# 三位码各位的含义，按规程
EOD = {"1": "蓝", "2": "绿", "3": "红"}
PRI = {"1": "红", "2": "黄", "3": "绿", "4": "浅蓝", "5": "深蓝", "6": "黑"}
ZONE = {"1": "红", "2": "蓝", "3": "黑"}

A4_RATIO = 297.0 / 210.0
OUT_W = 480

WECHAT_FILES = ("detect.prototxt", "detect.caffemodel",
                "sr.prototxt", "sr.caffemodel")

CROP_TARGET = 960          # 裁出来放大到这个边长
CROP_MARGINS = (1.5, 2.1)  # 裁剪边距（相对码框边长）
LADDER = (0.15, 0.22, 0.32, 0.45, 0.60)   # 检测不到时按中心裁多大
BUDGET_MS = 900            # 单张图最多解多久（拍照场景，车停稳有几秒）
VIDEO_BUDGET_MS = 250      # 视频里每帧的预算，Reader 用这个

_wechat_det = None
_wechat_tried = False
_pyzbar = None
_pyzbar_tried = False
_aruco = None
_aruco_tried = False


# ---------------------------------------------------------------- 第三方引擎
def _get_wechat():
    """装了就顺手用一下，没装就算了。"""
    global _wechat_det, _wechat_tried
    if _wechat_tried:
        return _wechat_det
    _wechat_tried = True
    try:
        from . import config
        d = str(config.WECHAT_QR_DIR)
        ps = [os.path.join(d, f) for f in WECHAT_FILES]
        if hasattr(cv2, "wechat_qrcode_WeChatQRCode") and all(os.path.exists(p) for p in ps):
            _wechat_det = cv2.wechat_qrcode_WeChatQRCode(*ps)
    except Exception:
        _wechat_det = None
    return _wechat_det


def _get_pyzbar():
    """同上，没装就返回 None。"""
    global _pyzbar, _pyzbar_tried
    if _pyzbar_tried:
        return _pyzbar
    _pyzbar_tried = True
    try:
        from pyzbar.pyzbar import decode as zbar_decode
        _pyzbar = zbar_decode
    except Exception:
        _pyzbar = None
    return _pyzbar


def _aruco_det():
    """新版定位器，小码和斜着拍的时候比老版稳一点。"""
    global _aruco, _aruco_tried
    if _aruco_tried:
        return _aruco
    _aruco_tried = True
    try:
        _aruco = cv2.QRCodeDetectorAruco()
    except Exception:
        _aruco = None
    return _aruco


# ---------------------------------------------------------------- 基础工具
def order_points(pts):
    """四个角排成 左上、右上、右下、左下。"""
    p = np.asarray(pts, dtype="float32").reshape(4, 2)
    s = p.sum(axis=1)
    d = p[:, 0] - p[:, 1]
    return np.array([p[np.argmin(s)], p[np.argmax(d)],
                     p[np.argmax(s)], p[np.argmin(d)]], dtype="float32")


def _clean(t):
    if isinstance(t, (bytes, bytearray)):
        try:
            return t.decode("utf-8", "ignore").strip()
        except Exception:
            return ""
    return (t or "").strip()


def _is_code(t):
    """是不是 A+B+C 这种格式，纯三位数字也认。"""
    if not t:
        return False
    t = t.strip()
    if len(t) == 5 and t[1] == "+" and t[3] == "+":
        return t[0].isdigit() and t[2].isdigit() and t[4].isdigit()
    return len(t) == 3 and t.isdigit()


def paper_threshold(gray):
    """给找纸用的亮度阈值。Otsu 单独用不行，地面本身就亮，会切反。"""
    t_otsu, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    hi = float(np.percentile(gray, 95))
    return int(min(254, max(t_otsu, hi * 0.90, 180)))


def _quads(mask, w, h):
    """从二值图里挑出像 A4 的四边形，按面积从大到小。"""
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out = []
    for c in cnts:
        area = cv2.contourArea(c)
        if area < 0.02 * w * h or area > 0.55 * w * h:
            continue
        ap = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(ap) != 4 or not cv2.isContourConvex(ap):
            continue
        quad = order_points(ap.reshape(4, 2))
        sw = (np.linalg.norm(quad[0] - quad[1]) + np.linalg.norm(quad[3] - quad[2])) / 2.0
        sh = (np.linalg.norm(quad[0] - quad[3]) + np.linalg.norm(quad[1] - quad[2])) / 2.0
        if min(sw, sh) < 1:
            continue
        ratio = max(sw, sh) / min(sw, sh)
        if not (1.15 <= ratio <= 2.1):
            continue
        out.append((area, quad))
    out.sort(key=lambda x: -x[0])
    return out


def find_paper(img):
    """找画面里最像 A4 的四边形，返回 (摆正后的图, 四个角)。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    h, w = gray.shape[:2]

    _, bright = cv2.threshold(gray, paper_threshold(gray), 255, cv2.THRESH_BINARY)
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    cands = _quads(bright, w, h)

    if not cands:
        edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 50, 150)
        edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=1)
        cands = _quads(edges, w, h)

    if not cands:
        return None, None

    quad = cands[0][1]
    out_h = int(OUT_W * A4_RATIO)
    dst = np.array([[0, 0], [OUT_W - 1, 0],
                    [OUT_W - 1, out_h - 1], [0, out_h - 1]], "float32")
    m = cv2.getPerspectiveTransform(quad, dst)
    return cv2.warpPerspective(img, m, (OUT_W, out_h)), quad


# ---------------------------------------------------------------- 预处理
_CLAHE = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))


def _unsharp(g):
    """锐化一下。拍虚的码边缘是糊的，锐回来有时就能认了。"""
    b = cv2.GaussianBlur(g, (0, 0), 3)
    return cv2.addWeighted(g, 1.6, b, -0.6, 0)


def _scale(g, target):
    """算放大倍数。本来就够大就返回 None，不用放。"""
    h, w = g.shape[:2]
    k = target / float(max(h, w))
    if k <= 1.05:
        return None
    if k > 8:                    # 放太大全是插值糊，没意义
        k = 8
    return k


def _prep(roi, quick=False):
    """把这块图做成几种候选，一个个试。

    先二值化再用最近邻放大，比直接插值清楚，这招是试出来的。
    quick=True 只给两种，跑阶梯裁剪时省时间。
    """
    g = roi if roi.ndim == 2 else cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    h, w = g.shape[:2]
    long_side = max(h, w)

    if quick:
        # 快速档：只试最有效的两种（二值化+最近邻、灰度+双三次）
        _, o = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        k = _scale(g, 480)
        if k is not None:
            yield "otsu_near", cv2.resize(o, None, fx=k, fy=k,
                                          interpolation=cv2.INTER_NEAREST)
            yield "cubic", cv2.resize(g, None, fx=k, fy=k,
                                  interpolation=cv2.INTER_CUBIC)
        elif long_side >= 300:
            yield "raw", g
        return

    # 1) 原分辨率就够大：直接给原图
    if long_side >= 300:
        yield "raw", g

    # 2) 二值化 → 最近邻放大（小码最有效）
    _, otsu = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    for target in (480, 960):
        k = _scale(g, target)
        if k is None:
            continue
        yield "otsu_near", cv2.resize(otsu, None, fx=k, fy=k,
                                      interpolation=cv2.INTER_NEAREST)

    # 3) 灰度 → 双三次放大
    for target in (480, 960):
        k = _scale(g, target)
        if k is None:
            continue
        yield "cubic", cv2.resize(g, None, fx=k, fy=k,
                                  interpolation=cv2.INTER_CUBIC)

    # 4) 锐化后再放大（对付拍虚）
    sharp = _unsharp(g)
    k = _scale(g, 480)
    if k is not None:
        yield "unsharp", cv2.resize(sharp, None, fx=k, fy=k,
                                    interpolation=cv2.INTER_CUBIC)

    # 5) CLAHE（光照不匀、反光）
    c = _CLAHE.apply(g)
    k = _scale(g, 480)
    if k is not None:
        yield "clahe", cv2.resize(c, None, fx=k, fy=k,
                                  interpolation=cv2.INTER_CUBIC)

    # 6) 自适应阈值（一半亮一半暗时）
    ad = cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                               cv2.THRESH_BINARY, 31, 5)
    k = _scale(g, 480)
    if k is not None:
        yield "adapt_near", cv2.resize(ad, None, fx=k, fy=k,
                                       interpolation=cv2.INTER_NEAREST)


def _scan(img, use_zbar=True):
    """检测+解码一次。解不出来也把框带回来，后面裁出来再试。"""
    det = _aruco_det()
    for d in ((det, _CLASSIC) if det else (_CLASSIC,)):
        if d is None:
            continue
        try:
            data, pts, _ = d.detectAndDecode(img)
        except Exception:
            continue
        t = _clean(data)
        if t and _is_code(t):
            return t, (pts.reshape(4, 2) if pts is not None else None)
        if pts is not None:
            return t, pts.reshape(4, 2)

    # OpenCV 没解出来，再给 pyzbar 一次机会（快，但只给文字不给框）
    zbar = _get_pyzbar() if use_zbar else None
    if zbar is not None:
        try:
            for obj in zbar(img):
                s = _clean(obj.data)
                if _is_code(s):
                    return s, None
        except Exception:
            pass

    return None, None


_CLASSIC = cv2.QRCodeDetector()


def _crop_roi(gray, quad, margin):
    """按框裁一块，先不放大。裁出来太小就当没找到。"""
    h, w = gray.shape[:2]
    cx, cy = quad[:, 0].mean(), quad[:, 1].mean()
    half = max(np.ptp(quad[:, 0]), np.ptp(quad[:, 1])) * margin / 2.0
    x0 = int(max(0, cx - half))
    x1 = int(min(w, cx + half))
    y0 = int(max(0, cy - half))
    y1 = int(min(h, cy + half))
    if x1 - x0 < 12 or y1 - y0 < 12:
        return None
    return gray[y0:y1, x0:x1]


def _ladder_roi(gray, frac):
    """从画面中间裁一块，frac 是裁多大（占短边的比例）。"""
    h, w = gray.shape[:2]
    s = int(min(h, w) * frac)
    if s < 24:
        return None
    x0, y0 = (w - s) // 2, (h - s) // 2
    return gray[y0:y0 + s, x0:x0 + s]


# ---------------------------------------------------------------- 解码主流程
def decode_ex(img, budget_ms=BUDGET_MS, roi=None):
    """解一帧，返回 (候选列表, info)。

    超预算就停，别卡着主循环。roi 有就先试那个位置。
    """
    t0 = time.time()
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    out = []
    tries = 0

    def left():
        return (time.time() - t0) * 1000.0 < budget_ms

    def done(stage):
        return out, {"stage": stage, "ms": (time.time() - t0) * 1000.0,
                     "tries": tries}

    def try_roi(roi_img, quick=False):
        """在这块上逐个试，中了就 True。"""
        nonlocal tries
        for tag, v in _prep(roi_img, quick):
            if not left():
                return False
            tries += 1
            t, _ = _scan(v, use_zbar=False)
            if t and _is_code(t) and t not in out:
                out.append(t)
                return True
        return False

    # 0) 上一帧的位置（视频里最常见：码没动）
    if roi is not None:
        r = _crop_roi(gray, roi, 1.6)
        if r is not None and try_roi(r):
            return done("roi")

    # 1) 全帧直接解
    t, quad = _scan(gray)
    tries += 1
    if t and _is_code(t) and t not in out:
        out.append(t)
        return done("full")

    # 2) 检测到位置就紧裁
    if quad is not None:
        for m in CROP_MARGINS:
            if not left():
                break
            r = _crop_roi(gray, quad, m)
            if r is None:
                continue
            if try_roi(r, quick=(m != CROP_MARGINS[0])):
                return done("zoom")

    # 3) 检测不到，按中心阶梯裁
    for frac in LADDER:
        if not left():
            break
        r = _ladder_roi(gray, frac)
        if r is None:
            continue
        if try_roi(r, quick=True):
            return done("ladder")

    # 4) 整帧 2 倍上采样再来一遍
    if left():
        up = cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        t, quad2 = _scan(up, use_zbar=False)   # 放大后的图太大，zbar 太慢
        tries += 1
        if t and _is_code(t) and t not in out:
            out.append(t)
            return done("up2")
        if quad2 is not None and left():
            q = quad2 / 2.0
            for m in CROP_MARGINS:
                if not left():
                    break
                r = _crop_roi(gray, q, m)
                if r is None:
                    continue
                if try_roi(r, quick=True):
                    return done("up2zoom")

    return done("miss")


def decode(img, budget_ms=BUDGET_MS):
    """解一帧，只要结果，不要 info。"""
    return decode_ex(img, budget_ms)[0]


def read(img, budget_ms=BUDGET_MS):
    """读一帧，返回 (候选列表, 纸张四角)。解不到才去找纸。"""
    cands, info = decode_ex(img, budget_ms)
    if cands:
        return cands, None

    paper, quad = find_paper(img)
    if paper is not None:
        more, info2 = decode_ex(paper, budget_ms)
        for c in more:
            if c not in cands:
                cands.append(c)
    return [c for c in cands if c], quad


# ---------------------------------------------------------------- 视频用
class Reader:
    """视频里用。记住上一帧的框，下一帧先试那里，能省不少时间。

        r = Reader()
        code, detail, info = r.read(frame)
    """

    def __init__(self, budget_ms=VIDEO_BUDGET_MS, votes=3, window=5, pattern=None):
        self.budget_ms = budget_ms
        self.roi = None
        self.voter = Voter(pattern or r"^\s*(\d)\s*\+?\s*(\d)\s*\+?\s*(\d)\s*$",
                           votes, window)
        self.last_info = {}

    def read(self, frame):
        cands, info = decode_ex(frame, self.budget_ms, self.roi)
        self.last_info = info

        # 没解到但检测到了框，记下来给下一帧当起点
        if not cands:
            det = _aruco_det() or _CLASSIC
            try:
                _, pts, _ = det.detectAndDecode(
                    cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame)
                self.roi = pts.reshape(4, 2) if pts is not None else None
            except Exception:
                self.roi = None

        code, detail = self.voter.push(cands)
        return code, detail, info


# ---------------------------------------------------------------- 投票
class Voter:
    """连读几帧，同一个结果够票数才认，单帧读错的时候不至于直接发出去。"""

    def __init__(self, pattern, votes=3, window=5):
        self.re = re.compile(pattern)
        self.votes = votes
        self.window = window
        self.hist = []

    @staticmethod
    def parse(code):
        """检查格式顺便拆开，返回 ('2','5','3')，不对就 None。"""
        m = re.match(r"^\s*(\d)\s*[+]?\s*(\d)\s*[+]?\s*(\d)\s*$", code or "")
        if not m:
            return None
        a, b, c = m.groups()
        if not (1 <= int(a) <= 3 and 1 <= int(b) <= 6 and 1 <= int(c) <= 3):
            return None
        return a, b, c

    def push(self, codes):
        good = None
        for c in codes:
            if self.parse(c):
                good = c
                break

        self.hist.append(good)
        if len(self.hist) > self.window:
            self.hist.pop(0)

        cnt = Counter([h for h in self.hist if h])
        if not cnt:
            return None, None

        code, n = cnt.most_common(1)[0]
        if n >= self.votes:
            self.hist.clear()
            return code, self.parse(code)
        return None, None

    def reset(self):
        self.hist.clear()






