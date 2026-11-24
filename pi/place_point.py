#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""放球点（排爆桶中心）配置

为什么单独存一个文件
--------------------
球和桶在轨道两侧，**小车抓着球原地不动、只转机械臂到对面放球**。
既然车不动、臂的转向每次都一样，那"放球点"在**机械臂基座坐标系里就是个常数** ——
标定一次写下来，以后直接用，不用每局都去找桶。

文件：`place.json`（和脚本同目录）

    {"x": 210.0, "y": -215.0, "z": 65.0}

    x,y  机械臂基座坐标（mm）
    z    放球高度，默认 = 桶口 50.1 + 15

用法
----
    python3 place_point.py                      # 看当前配置
    python3 place_point.py --set 210 -215       # 标定后写入（z 用默认）
    python3 place_point.py --set 210 -215 65    # 三个都给
    python3 place_point.py --clear              # 删掉（改回"靠视觉找桶"）

代码里：
    from place_point import load
    p = load()          # {"x":..,"y":..,"z":..} 或 None
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONF_PATH = os.path.join(HERE, "place.json")

Z_DROP_DEFAULT = 65.0       # 桶口 50.1 + 15


def load(path=None):
    """读放球点；没有或读坏了返回 None"""
    path = path or CONF_PATH
    try:
        with open(path) as f:
            d = json.load(f)
        return {"x": float(d["x"]), "y": float(d["y"]),
                "z": float(d.get("z", Z_DROP_DEFAULT))}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save(x, y, z=None, path=None):
    path = path or CONF_PATH
    d = {"x": float(x), "y": float(y),
         "z": float(z) if z is not None else Z_DROP_DEFAULT}
    with open(path, "w") as f:
        json.dump(d, f, indent=2)
    return d


def clear(path=None):
    path = path or CONF_PATH
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", nargs="+", type=float, metavar="X Y [Z]")
    ap.add_argument("--clear", action="store_true")
    args = ap.parse_args()

    if args.clear:
        print("已删除" if clear() else "本来就没有")
        return 0

    if args.set:
        if len(args.set) < 2:
            print("至少给 x y")
            return 1
        d = save(args.set[0], args.set[1],
                 args.set[2] if len(args.set) > 2 else None)
        print("已写入 %s：x=%.1f y=%.1f z=%.1f"
              % (CONF_PATH, d["x"], d["y"], d["z"]))
        return 0

    p = load()
    if p is None:
        print("还没配置放球点（%s 不存在）" % CONF_PATH)
        print("  → 现在靠视觉找桶；或者标定后写入固定值：")
        print("    python3 place_point.py --set 210 -215")
        return 0
    print("放球点（机械臂基座坐标）：x=%.1f  y=%.1f  z=%.1f"
          % (p["x"], p["y"], p["z"]))
    print("来源：%s" % CONF_PATH)
    return 0


if __name__ == "__main__":
    sys.exit(main())
