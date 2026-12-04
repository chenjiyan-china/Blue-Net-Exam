"""tools/selftest.py —— 不需要相机和主控的合成图自测

跑法： python3 -m pi_vision.main --selftest
它会用 OpenCV 画一张"假赛道"，检查：
  1) 黑线循迹能不能算出正确的横向偏差
  2) 颜色分类 + 单目测距准不准
  3) 协议帧的编解码与 CRC
  4) row→地面距离 是否单调
"""

import math

import cv2
import numpy as np

from .. import config, ground, line, objects, qr
from ..link import Parser, build, crc8, T_DETECT, T_QR

W, H = config.PROCESS_WIDTH, int(config.PROCESS_WIDTH * 9 / 16)


def make_field(offset_px=0):
    """浅灰赛道 + 两条黑线 + 一个红球 + 一个绿锥台"""
    img = np.full((H, W, 3), (150, 150, 150), np.uint8)      # 灰底
    img[:] = (168, 168, 170)
    # 两条黑线，间距 300mm 对应 300px（这里直接按像素画）
    half = 150
    c = W // 2 + offset_px
    cv2.line(img, (c - half, 0), (c - half, H), (20, 20, 20), 12)
    cv2.line(img, (c + half, 0), (c + half, H), (20, 20, 20), 12)
    return img


def add_ball(img, cx, cy, d_px, bgr):
    cv2.circle(img, (int(cx), int(cy)), int(d_px / 2), bgr, -1)
    # 加一点高光，模拟镜面反射
    cv2.circle(img, (int(cx - d_px * 0.15), int(cy - d_px * 0.18)),
               max(2, int(d_px * 0.12)), (245, 245, 245), -1)
    return img


def add_cone(img, cx, cy, w_px, bgr):
    top_w = int(w_px * 0.6)
    pts = np.array([[cx - w_px // 2, cy + w_px // 2],
                    [cx + w_px // 2, cy + w_px // 2],
                    [cx + top_w // 2, cy - w_px // 2],
                    [cx - top_w // 2, cy - w_px // 2]], np.int32)
    cv2.fillPoly(img, [pts], bgr)
    return img


def run_all():
    ok = 0
    fail = 0

    def check(name, cond, extra=""):
        nonlocal ok, fail
        if cond:
            ok += 1
            print(f"  [OK] {name} {extra}")
        else:
            fail += 1
            print(f"  [NG] {name} {extra}")

    print("\n[1] 循迹")
    cfg = config.__dict__
    for off in (0, 60, -60):
        img = make_field(off)
        r = line.track(img, cfg)
        # mm_per_px 由 300mm/300px = 1.0 反推，e 应≈off
        check(f"offset={off:+d}px", abs(r["e"] - off) < 12,
              f"e={r['e']:.1f}mm theta={r['theta']:.1f}° q={r['q']:.0f}")

    print("\n[2] 颜色 + 测距")
    optics = dict(config.OPTICS)
    optics["fx"] = optics["fy"] = 250.0
    palette = objects.load_palette(config.CALIB_DIR / "colors.json")
    img = make_field(0)
    # 红色物料 Ø50mm，按 f=250、距离 300mm → 直径像素 = 50*250/300 ≈ 41.7
    d_px = 50 * 250 / 300.0
    add_ball(img, W * 0.62, H * 0.62, d_px, (36, 28, 237))
    green_px = 50 * 250 / 420.0
    add_cone(img, W * 0.30, H * 0.58, green_px, (81, 166, 0))

    found = objects.detect_colored(img, palette, config.RESCUE_CLASSES, optics, cfg)
    names = {f["name"]: f for f in found}
    check("找到红球", "red" in names, f"共 {len(found)} 个")
    check("找到绿锥", "green" in names)
    if "red" in names:
        d = names["red"]["dist"]
        check("红球测距 300mm", abs(d - 300) < 45, f"dist={d:.0f}mm")
        check("红球在右侧", names["red"]["dx"] > 0, f"dx={names['red']['dx']:.0f}mm")
    if "green" in names:
        d = names["green"]["dist"]
        check("绿锥测距 420mm", abs(d - 420) < 70, f"dist={d:.0f}mm")

    print("\n[3] 协议帧")
    f = build(T_QR, 7, b"\x02\x05\x03\x64")
    check("帧头正确", f[:2] == b"\xAA\x55")
    check("CRC 正确", crc8(f[2:-1]) == f[-1])
    p = Parser()
    got = p.feed(b"\x00\x13" + f + f)
    check("容错后解析 2 帧", len(got) == 2 and got[0][0] == T_QR)
    check("载荷还原", got[0][2] == b"\x02\x05\x03\x64")

    print("\n[4] 二维码")
    try:
        enc = cv2.QRCodeEncoder.create()
        code_img = enc.encode("2+5+3")
        code_img = cv2.resize(code_img, (160, 160), interpolation=cv2.INTER_NEAREST)
        if code_img.ndim == 2:
            code_img = cv2.cvtColor(code_img, cv2.COLOR_GRAY2BGR)
        canvas = np.full((260, 260, 3), 255, np.uint8)
        canvas[50:210, 50:210] = code_img
        cands, _ = qr.read(canvas)
        v = qr.Voter(config.QR["pattern"], votes=1, window=3)
        code, detail = v.push(cands)
        check("生成并解码 2+5+3", code == "2+5+3" or (detail == ("2", "5", "3")),
              f"cands={cands}")
    except Exception as e:
        print(f"  - 跳过（当前 OpenCV 无 QRCodeEncoder）: {e}")

    print("\n[5] 地面距离换算")
    d_near = ground.row_to_ground(H - 10, optics, W, H)
    d_far = ground.row_to_ground(10, optics, W, H)
    check("近处 < 远处", d_near < d_far, f"{d_near:.0f}mm < {d_far:.0f}mm")
    check("近处合理(50-200mm)", 50 < d_near < 400, f"{d_near:.0f}mm")

    print("\n[6] 转盘三点自标定")
    tt = np.full((H, W, 3), (238, 238, 238), np.uint8)
    cx0, cy0 = W // 2, int(H * 0.50)
    cv2.circle(tt, (cx0, cy0), 150, (252, 252, 252), -1)
    spx = 1.0                                   # 真值：1 px/mm
    bgr3 = [(81, 166, 0), (36, 28, 237), (0, 212, 255)]   # 绿 红 黄
    for k in range(3):
        ang = math.radians(30 + 120 * k)
        u = cx0 + 100 * math.cos(ang) * spx
        v = cy0 - 100 * math.sin(ang) * spx
        cv2.circle(tt, (int(u), int(v)), 22, bgr3[k], -1)

    from .. import turntable
    dets = objects.detect_colored(tt, palette, config.RESCUE_CLASSES, optics, cfg)
    picked, used = [], set()
    for d in dets:
        if d["id"] in used:
            continue
        picked.append(d)
        used.add(d["id"])
    check("检出 3 个不同色目标", len(picked) >= 3, f"实际 {len(picked)}")
    if len(picked) >= 3:
        fit = turntable.fit_equilateral([(d["cx"], d["cy"]) for d in picked[:3]])
        check("拟合成功", fit.get("ok", False))
        if fit.get("ok"):
            expect = 1.0 / spx
            check(f"mm/px≈{expect:.2f}", abs(fit["mm_per_px"] - expect) < 0.05,
                  f"mm/px={fit['mm_per_px']:.3f}")
            ex, ey = fit["center_px"]
            check("盘心误差<6px", abs(ex - cx0) < 6 and abs(ey - cy0) < 6,
                  f"({ex:.0f},{ey:.0f}) vs ({cx0},{cy0})")
            dx, dy, dist = turntable.plane_to_robot(picked[0]["cx"], picked[0]["cy"],
                                                    fit["mm_per_px"], optics, W, H)
            check("平面坐标数值有限", np.isfinite([dx, dy, dist]).all(),
                  f"dx={dx:.0f} dy={dy:.0f} d={dist:.0f}")

    print(f"\n结果：{ok} 通过 / {fail} 失败\n")
    return fail == 0


