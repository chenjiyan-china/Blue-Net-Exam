"""把识别过程拆成 12 张中间图，拼成一张大图，用来看"卡在哪一步"。

用法：
    python3 -m pi_vision.tools.show_steps 图片.jpg
输出：
    图片_讲解.jpg
"""

import argparse
import sys
from pathlib import Path

import cv2
import numpy as np

from pi_vision import config, zone
from pi_vision import qr as qrmod

# 中文字体，按顺序找第一个能用的
FONTS = (
    r"C:\Windows\Fonts\msyh.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",   # 树莓派自带，只有中文
)

# 英数字体。DroidSansFallback 这类“兜底字体”只有汉字和假名，
# 数字和字母会画成方块，所以英文单独用这个字体
ASCII_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
    r"C:\Windows\Fonts\consola.ttf",
    r"C:\Windows\Fonts\arial.ttf",
)

TILE_W, TILE_H = 420, 316      # 每格大小
CAP_H = 30                     # 每格顶上的标题条高度
COLS = 3


def load_font(size):
    """找一个能显示中文的字体。找不到就用默认字体（中文会变方块）。"""
    from PIL import ImageFont

    for p in FONTS:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    print("没找到中文字体，图上的字可能显示成方块")
    return ImageFont.load_default()


def load_fonts(size):
    """返回 (中文字体, 英数字体) 两个。

    树莓派上只有 DroidSansFallback，它没有数字和字母，
    所以标题里的 "1." "12." 得用另一个字体画，否则全是方块。
    """
    from PIL import ImageFont

    cjk = load_font(size)
    ascii_f = cjk
    for p in ASCII_FONTS:
        if Path(p).exists():
            try:
                ascii_f = ImageFont.truetype(p, size)
                break
            except Exception:
                continue
    return cjk, ascii_f


def draw_text(draw, xy, text, fonts, fill):
    """逐字画，中文用中文字体，英数用英文字体。"""
    cjk, ascii_f = fonts
    x, y = xy
    for ch in text:
        f = ascii_f if ord(ch) < 128 else cjk
        draw.text((x, y), ch, font=f, fill=fill)
        try:
            x += draw.textlength(ch, font=f)
        except Exception:
            x += 8
    return x


def qr_panels(img):
    """二维码的 6 个中间状态。"""
    panels = []

    panels.append(("1. 原图", img))

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    panels.append(("2. 灰度：只看明暗", cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)))

    t = qrmod.paper_threshold(gray)
    _, th = cv2.threshold(gray, t, 255, cv2.THRESH_BINARY)
    panels.append((f"3. 切阈值：亮度>{t} 变白", cv2.cvtColor(th, cv2.COLOR_GRAY2BGR)))

    closed = cv2.morphologyEx(th, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    panels.append(("4. 闭运算：补掉纸上的洞", cv2.cvtColor(closed, cv2.COLOR_GRAY2BGR)))

    paper, quad = qrmod.find_paper(img)
    vis = img.copy()
    if quad is not None:
        cv2.polylines(vis, [quad.astype(np.int32)], True, (0, 255, 0), 3)
        for x, y in quad.astype(int):
            cv2.circle(vis, (int(x), int(y)), 6, (0, 0, 255), -1)
    panels.append(("5. 四个角（红点=排序后）", vis))

    if paper is not None:
        panels.append(("6. 摆正后的纸", paper))
    else:
        panels.append(("6. 没找到纸", np.zeros_like(img)))

    return panels


def zone_panels(img):
    """安置区的 6 个中间状态。"""
    cfg = config.__dict__
    z = cfg["ZONE"]
    panels = []

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    panels.append(("7. 模糊：压掉噪点", cv2.cvtColor(blur, cv2.COLOR_GRAY2BGR)))

    circles = cv2.HoughCircles(blur, cv2.HOUGH_GRADIENT, dp=1.2,
                               minDist=z["min_dist_px"],
                               param1=z["hough_p1"], param2=z["hough_p2"],
                               minRadius=z["min_radius_px"], maxRadius=z["max_radius_px"])
    vis = img.copy()
    n = 0
    if circles is not None:
        n = len(circles[0])
        for x, y, r in np.round(circles[0]).astype(int):
            cv2.circle(vis, (x, y), r, (255, 0, 255), 2)
    panels.append((f"8. 霍夫找圆：{n} 个候选", vis))

    rings = zone.find_rings(img, cfg)
    row = zone.pick_row(rings, z.get("row_tol_px", 18))
    vis2 = img.copy()
    for i, (x, y, r) in enumerate(row):
        cv2.circle(vis2, (int(x), int(y)), int(r), (0, 255, 0), 3)
        cv2.putText(vis2, str(i + 1), (int(x) - 8, int(y) + 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
    panels.append((f"9. 筛出同一排的 {len(row)} 个", vis2))

    vis3 = img.copy()
    for x, y, r in row:
        cv2.circle(vis3, (int(x), int(y)), int(r * 0.45), (0, 255, 255), -1)
        cv2.circle(vis3, (int(x), int(y)), int(r), (0, 200, 0), 2)
    panels.append(("10. 只看圈内中间（黄）", vis3))

    res = zone.detect(img, cfg)
    vis4 = img.copy()
    for zz in res["zones"]:
        color = (0, 255, 0) if zz["has_ball"] else (0, 0, 255)
        cv2.circle(vis4, (int(zz["cx"]), int(zz["cy"])), int(zz["r"]), color, 2)
        cv2.putText(vis4, f"{zz['id']}:{zz['name']}",
                    (int(zz["cx"]) - 30, int(zz["cy"] - zz["r"] - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
    panels.append((f"11. 结果：{res['reason']}", vis4))

    info = np.zeros_like(img)
    y = 40
    for zz in res["zones"]:
        lab = zone.interior_lab(img, zz["cx"], zz["cy"], zz["r"])
        if lab is None:
            continue
        L, a, b = lab
        cv2.putText(info, f"{zz['id']} {zz['name']}: L={L:.0f} a={a:.0f} b={b:.0f}",
                    (20, y), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        y += 36
    panels.append(("12. 圈内颜色的三个数", info))

    return panels


def montage(panels, out_path):
    """把若干 (标题, 图) 拼成一张大图。

    参数 panels:   [(标题, BGR 图), ...]
    参数 out_path: 输出文件路径
    """
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        sys.exit("需要 Pillow：pip install pillow")

    rows = (len(panels) + COLS - 1) // COLS
    sheet = Image.new("RGB", (COLS * TILE_W, rows * (TILE_H + CAP_H)), (20, 20, 24))
    draw = ImageDraw.Draw(sheet)
    fonts = load_fonts(15)

    for i, (title, bgr) in enumerate(panels):
        if bgr is None:
            continue
        r, c = divmod(i, COLS)
        x, y = c * TILE_W, r * (TILE_H + CAP_H)

        tile = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        tile.thumbnail((TILE_W - 8, TILE_H - 8))
        sheet.paste(tile, (x + (TILE_W - tile.width) // 2,
                           y + CAP_H + (TILE_H - tile.height) // 2))

        draw_text(draw, (x + 6, y + 6), title, fonts, (255, 225, 120))
        draw.rectangle([x, y, x + TILE_W - 1, y + TILE_H + CAP_H], outline=(60, 60, 70))

    sheet.save(out_path, quality=90)
    print(f"已生成 {out_path}（{len(panels)} 格）")


def main():
    ap = argparse.ArgumentParser(description="把识别过程拆成 12 张图")
    ap.add_argument("image", nargs="?", default="t_all.jpg")
    ap.add_argument("--part", choices=("all", "qr", "zone"), default="all",
                    help="只出二维码那半 / 只出安置区那半")
    args = ap.parse_args()

    img = cv2.imread(args.image)
    if img is None:
        sys.exit("读不到 " + args.image)

    # 太长边缩到 900，格子放得下就行
    if max(img.shape[:2]) > 900:
        k = 900.0 / max(img.shape[:2])
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)

    panels = []
    if args.part in ("all", "qr"):
        panels += qr_panels(img)
    if args.part in ("all", "zone"):
        panels += zone_panels(img)
    suffix = {"all": "_讲解", "qr": "_讲解_码", "zone": "_讲解_区"}[args.part]
    out = str(Path(args.image).with_suffix("")) + suffix + ".jpg"
    montage(panels, out)


if __name__ == "__main__":
    main()

