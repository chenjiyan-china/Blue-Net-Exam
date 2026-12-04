"""M3 / M4 的判定：正前方这个东西，是不是二维码指定的那个？

协议里电控只要一个 YES 或 NO，不要坐标。所以这层的任务就一句：
看画面，回答 yes/no。

    M3（排爆区）  目标色 = 二维码第一位 A（1蓝 2绿 3红）
    M4（转盘）    目标色 = 二维码第二位 B（1红 2黄 3绿 4浅蓝 5深蓝 6黑）

用法
----
    from judge import judge, judge_station

    ok, info = judge_station(frame, station=3, qr_detail=("1","3","2"))
    # ok=True 就回 YES
"""

# 二维码每一位 → 颜色名（和 zone/检测里的名字对齐）
EOD_EN = {"1": "blue", "2": "green", "3": "red"}
PRI_EN = {"1": "red", "2": "yellow", "3": "green",
          "4": "lightblue", "5": "darkblue", "6": "black"}

COLOR_CN = {"blue": "蓝", "green": "绿", "red": "红", "yellow": "黄",
            "lightblue": "浅蓝", "darkblue": "深蓝", "black": "黑"}

STATION_M3 = 3          # 排爆区：逐个球位问
STATION_M4 = 4          # 转盘：停稳后问一次


def target_color(station, qr_detail):
    """从二维码三位里取这一站该找的颜色。"""
    if qr_detail is None:
        return None
    a, b, _c = qr_detail
    if station == STATION_M3:
        return EOD_EN.get(a)
    if station == STATION_M4:
        return PRI_EN.get(b)
    return None


def judge(frame, want, cfg):
    """画面正前方有没有 want 这个颜色的东西。

    先按环找（三个环都在时最准），找不到再按色块找（视野不全时用）。
    返回 (是/否, 说明 dict)。
    """
    from . import zone

    if want is None:
        return False, {"reason": "不知道要找什么颜色"}

    # ① 按环：离画面中心最近的那个环，看它的球色
    z = zone.detect_stop(frame, cfg)
    if z is not None and z["has_ball"]:
        ok = z["name"] == want
        return ok, {"src": "ring", "color": z["name"], "conf": z["conf"],
                    "cx": z["cx"], "cy": z["cy"],
                    "reason": ("是 " + COLOR_CN.get(want, want)) if ok
                              else ("看到的是 " + COLOR_CN.get(z["name"], str(z["name"])))}

    # ② 按色块：直接在画面里找这个颜色
    hit = zone.find_ball(frame, want, cfg)
    if hit is not None:
        return True, {"src": "blob", "color": want, "conf": 60.0,
                      "cx": hit[0], "cy": hit[1],
                      "reason": "看到 " + COLOR_CN.get(want, want)}

    # ③ 都没看到
    return False, {"src": "none", "color": z["name"] if z else None,
                   "conf": 0.0, "reason": "没看到目标颜色"}


def judge_station(frame, station, qr_detail, cfg, index=None):
    """按协议里的任务点判定。

    参数 station: 3 = 排爆区，4 = 转盘
    参数 index:   协议里带的球位（M3 是 1~3，M4 是 0），目前只记到 info 里
    """
    want = target_color(station, qr_detail)
    ok, info = judge(frame, want, cfg)
    info["station"] = station
    info["want"] = want
    info["index"] = index
    return ok, info


def describe(ok, info):
    """一行日志，方便现场看。"""
    if ok:
        return "YES  %s（%s, %s）" % (
            info.get("reason", ""), info.get("src", ""), info.get("color", ""))
    return "NO   %s（%s, %s）" % (
        info.get("reason", ""), info.get("src", ""), info.get("color", ""))
