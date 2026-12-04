#!/usr/bin/env python3
"""tools/calibrate_colors.py —— 现场标定颜色

两种用法：

A. 拍照标定（推荐，树莓派没接显示器时）：
   1. 每种物料单独拍一张，放在画面正中，占画面 40% 以上
   2. 文件名以颜色开头：red_1.jpg / lightblue_2.jpg / black_1.jpg
   3. 运行：
        python3 -m pi_vision.tools.calibrate_colors --photos ./shots

B. 实时标定（接显示器时）：
        python3 -m pi_vision.tools.calibrate_colors --live
   把物料放进画面中央方框，按数字键：
      1..6 = 红/黄/绿/浅蓝/深蓝/黑      b = 爆炸物蓝   g = 爆炸物绿   r = 爆炸物红
      m = 终点洋红                      s = 保存      q = 退出

输出直接覆盖 pi_vision/calib/colors.json。
"""

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pi_vision import config  # noqa: E402

KEY_MAP = {
    ord("1"): "red", ord("2"): "yellow", ord("3"): "green",
    ord("4"): "lightblue", ord("5"): "darkblue", ord("6"): "black",
    ord("b"): "blue", ord("g"): "green", ord("r"): "red", ord("m"): "magenta",
}
RADIUS_DEFAULT = 24.0


def sample_lab(img):
    """取画面中央 40% 区域的 Lab 均值"""
    h, w = img.shape[:2]
    y0, y1 = int(h * 0.3), int(h * 0.7)
    x0, x1 = int(w * 0.3), int(w * 0.7)
    roi = img[y0:y1, x0:x1]
    lab = cv2.cvtColor(roi, cv2.COLOR_BGR2Lab)
    L, a, b = [float(v) for v in cv2.mean(lab)[:3]]
    return L, a, b


def save(palette, path):
    out = {"_note": "由 calibrate_colors.py 现场采集", "_format": "a/b 为 OpenCV Lab8 色度"}
    for name, v in palette.items():
        out[name] = {"L": round(v["L"], 1), "L_tol": v.get("L_tol", 60),
                     "a": round(v["a"], 2), "b": round(v["b"], 2),
                     "radius": v.get("radius", RADIUS_DEFAULT)}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(f"\n已写入 {path}")


def load_existing(path):
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    pal = {}
    for k, v in raw.items():
        if k.startswith("_"):
            continue
        pal[k] = dict(L=v.get("L", 128), L_tol=v.get("L_tol", 60),
                      a=v["a"], b=v["b"], radius=v.get("radius", RADIUS_DEFAULT))
    return pal


def from_photos(folder, out_path):
    pal = load_existing(out_path)
    files = sorted(Path(folder).glob("*"))
    seen = {}
    for f in files:
        if f.suffix.lower() not in (".jpg", ".jpeg", ".png", ".bmp"):
            continue
        name = f.stem.split("_")[0].lower()
        img = cv2.imread(str(f))
        if img is None:
            continue
        L, a, b = sample_lab(img)
        seen.setdefault(name, []).append((L, a, b))
        print(f"  {f.name:28s} → {name:10s} L={L:5.1f} a={a:5.1f} b={b:5.1f}")

    for name, vals in seen.items():
        arr = np.array(vals)
        pal[name] = dict(L=float(arr[:, 0].mean()), L_tol=60,
                         a=float(arr[:, 1].mean()), b=float(arr[:, 2].mean()),
                         radius=pal.get(name, {}).get("radius", RADIUS_DEFAULT))
        # 同一颜色多张时，半径按离散度放大，最少 18
        if len(vals) > 1:
            spread = float(np.max(np.std(arr[:, 1:])))
            pal[name]["radius"] = max(18.0, min(35.0, 2.5 * spread + 12))
        print(f"[{name}] 样本 {len(vals)} 个 → a={pal[name]['a']:.1f} "
              f"b={pal[name]['b']:.1f} r={pal[name]['radius']:.1f}")

    if not seen:
        sys.exit("没有找到图片")
    save(pal, out_path)


def live(device, out_path):
    pal = load_existing(out_path)
    cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    print("把物料放进中央方框，按 1-6 / b g r / m 采样，s 保存，q 退出")
    while True:
        ok, frame = cap.read()
        if not ok:
            continue
        h, w = frame.shape[:2]
        cv2.rectangle(frame, (int(w * .3), int(h * .3)), (int(w * .7), int(h * .7)),
                      (0, 255, 0), 2)
        cv2.imshow("calib", frame)
        k = cv2.waitKey(1) & 0xFF
        if k == ord("q"):
            break
        if k == ord("s"):
            save(pal, out_path)
        elif k in KEY_MAP:
            L, a, b = sample_lab(frame)
            name = KEY_MAP[k]
            pal[name] = dict(L=L, L_tol=60, a=a, b=b,
                             radius=pal.get(name, {}).get("radius", RADIUS_DEFAULT))
            print(f"采样 {name}: L={L:.1f} a={a:.1f} b={b:.1f}")
    cap.release()
    cv2.destroyAllWindows()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--photos")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--device", default="/dev/video0")
    ap.add_argument("--out", default=str(config.CALIB_DIR / "colors.json"))
    a = ap.parse_args()
    if a.photos:
        from_photos(a.photos, a.out)
    elif a.live:
        live(a.device, a.out)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
