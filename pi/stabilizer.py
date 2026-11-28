#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""目标跟踪稳定器：让实时画面里的框不闪、不抖

为什么需要
----------
自动曝光每帧都在变，黑色物体的亮度正好卡在阈值附近 —— 这一帧算进来、
下一帧又掉出去，框就闪；位置和大小也会跳几像素。

这个模块做三件事：
  1. **去抖（debounce）**：连续 N 帧都看到同一个东西才画出来
  2. **保持（hold）**：偶尔丢一两帧不立刻消失
  3. **平滑（EMA）**：中心/宽高做指数平均，框不再跳

匹配方式：按 (颜色, 形状) 分组，再在同一组里找**离上一帧最近**的那个 ——
这样两个同色目标不会互相抢。

用法
----
    stab = Stabilizer(min_hits=2, hold=6, alpha=0.4)
    for frame in camera:
        items = detect_scene(frame)["items"]
        stable = stab.update(items)      # ← 用这个去画框
"""
import math

DEFAULT_ALPHA = 0.4      # EMA 系数：越小越平滑（但跟得慢）
DEFAULT_MIN_HITS = 2     # 连续几帧才显示，调大更稳但更迟钝，调小更快但易闪
DEFAULT_HOLD = 6         # 丢多少帧后消失，调大丢帧后留更久，调小丢帧后消失更快
DEFAULT_MAX_DIST = 80    # 同一目标两帧之间的最大位移（px）
# 三个参数怎么取舍（改这里就能调手感）：
#
#   参数        调大之后                 调小之后
#   ---------   ----------------------   ------------------------
#   min_hits    更稳，但出现得慢           反应快，但容易闪
#   hold        丢帧后保留更久             消失更快
#   alpha       跟得更快、更抖             更平滑、更迟钝


class _Track:
    """一条"轨迹"：记录某个目标最近的状态（位置/尺寸/命中次数）。
    
    外部不用直接碰它，Stabilizer 内部管理。"""
    __slots__ = ("key", "cx", "cy", "w", "h", "r", "item", "hits", "misses")

    def __init__(self, key, item):
        self.key = key
        self.item = dict(item)
        self.cx = float(item["cx"])
        self.cy = float(item["cy"])
        self.w = float(item.get("w") or item["r"] * 2)
        self.h = float(item.get("h") or item["r"] * 2)
        self.r = float(item["r"])
        self.hits = 1
        self.misses = 0

    def update(self, item, alpha):
        """用新一帧的检测结果更新这条轨迹（指数平滑）。
        
        alpha 越小越平滑（跟得慢），越大越跟手（更抖）。"""
        self.cx += alpha * (item["cx"] - self.cx)
        self.cy += alpha * (item["cy"] - self.cy)
        self.w += alpha * ((item.get("w") or item["r"] * 2) - self.w)
        self.h += alpha * ((item.get("h") or item["r"] * 2) - self.h)
        self.r += alpha * (item["r"] - self.r)
        self.hits += 1
        self.misses = 0
        self.item.update({
            "cx": int(round(self.cx)),
            "cy": int(round(self.cy)),
            "w": int(round(self.w)),
            "h": int(round(self.h)),
            "r": int(round(self.r)),
        })

    def snapshot(self):
        """取这条轨迹当前的代表值（给上层画框用）。"""
        return self.item


class Stabilizer:
    """把逐帧的检测结果"稳住"：去抖 + 保持 + 平滑。
    
    参数
    ----
    alpha     : 平滑系数 0~1（默认 0.4，越小越稳）
    min_hits  : 连续几帧看到才输出（默认 2，防闪）
    hold      : 丢帧后保留几帧（默认 6，防抖掉）
    max_dist  : 同一目标两帧间允许的最大位移（默认 80px）
    
    用法::
    
        stab = Stabilizer()
        for frame in camera:
            stable = stab.update(detect(frame))"""
    def __init__(self, alpha=DEFAULT_ALPHA, min_hits=DEFAULT_MIN_HITS,
                 hold=DEFAULT_HOLD, max_dist=DEFAULT_MAX_DIST):
        self.alpha = alpha
        self.min_hits = min_hits
        self.hold = hold
        self.max_dist = max_dist
        self.tracks = []

    def reset(self):
        """清空所有轨迹（画面切换/重新开始识别时用）。"""
        self.tracks = []

    def update(self, items):
        """喂一帧检测结果，返回这一帧"该显示"的稳定列表。
        
        内部做三件事：按 (颜色,形状) 分组 → 找最近邻匹配 → 去抖/保持/平滑。"""
        """喂一帧的检测结果，返回稳定后的列表（这一帧该画什么）"""
        used = [False] * len(items)

        # 1) 已有轨迹找最近的检测
        for t in self.tracks:
            best, best_d = None, self.max_dist
            for i, it in enumerate(items):
                if used[i]:
                    continue
                if (it["color"], it["kind"]) != t.key:
                    continue
                d = math.hypot(it["cx"] - t.cx, it["cy"] - t.cy)
                if d < best_d:
                    best, best_d = i, d
            if best is not None:
                used[best] = True
                t.update(items[best], self.alpha)
            else:
                t.misses += 1

        # 2) 没匹配上的检测，开新轨迹
        for i, it in enumerate(items):
            if used[i]:
                continue
            self.tracks.append(_Track((it["color"], it["kind"]), it))

        # 3) 清理太久没出现的
        self.tracks = [t for t in self.tracks if t.misses <= self.hold]

        # 4) 只输出"够稳"的
        out = [t.snapshot() for t in self.tracks if t.hits >= self.min_hits]
        out.sort(key=lambda d: d["cx"])
        return out
