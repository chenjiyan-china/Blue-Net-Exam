#!/usr/bin/env python3
"""二维码 + 安置区，单独跑的小程序（不接主控、不接车也能用）。
    python3 -m pi_vision.run_my_part --make-test        生成一张测试图
    python3 -m pi_vision.run_my_part --bench 图片.jpg    分析一张图
    python3 -m pi_vision.run_my_part --live             接相机实时看
    python3 -m pi_vision.run_my_part --selftest         跑合成图自测
"""

import argparse
import json
import sys
import time

import cv2
import numpy as np

try:
    from . import config, ground, qr, zone
except ImportError:
    # 直接 python run_my_part.py 运行时，没有“包”的概念，
    # 把上一级目录（pi_vision 所在的那层）加进搜索路径，再按绝对路径导入。
    import os as _os
    import sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
    from pi_vision import config, ground, qr, zone


def load_optics(base=None, filename="camera_task.json"):
    """读光学参数。calib/ 下有对应文件就用它覆盖默认值。

    参数 base:     默认值（config.OPTICS_QR 或 config.OPTICS_TASK）
    参数 filename: 标定文件名
    """
    opt = dict(base if base is not None else config.OPTICS_TASK)
    p = config.CALIB_DIR / filename
    if p.exists():
        with open(p, "r", encoding="utf-8") as f:
            opt.update({k: v for k, v in json.load(f).items() if k in opt})
    return opt


def to_width(img, width):
    """把图缩到指定宽度。宽高比不变。"""
    h, w = img.shape[:2]
    if w == width:
        return img
    return cv2.resize(img, (width, int(h * width / w)), interpolation=cv2.INTER_AREA)


def analyse(img, optics, cfg, verbose=True):
    """对一张图跑二维码和安置区，返回 (三位码, 安置区结果, 目标区)。"""
    small = to_width(img, config.PROCESS_WIDTH)
    h, w = small.shape[:2]

    # 二维码用原图：缩到 640 再放大反而糊，原图直接解成功率最高
    cands, _ = qr.read(img)
    detail = None
    for c in cands:
        detail = qr.Voter.parse(c)
        if detail:
            break

    # 安置区
    zres = zone.detect(small, cfg)
    target = zone.pick(zres, int(detail[2])) if detail else None

    # 目标圆心的毫米坐标（圆环贴地，用地面的算法）
    if target:
        dx, dy, _ = ground.ground_point(target["cx"], target["cy"], optics, w, h)
        target["dx"] = dx
        target["dy"] = dy

    if verbose:
        report(detail, zres, target)
    return detail, zres, target


def report(detail, zres, target):
    """打印结果，给人看的。"""
    print("=" * 54)

    if detail:
        a, b, c = detail
        print(f"二维码：{a}+{b}+{c}")
        print(f"  排爆物 = {qr.EOD[a]}　优先目标 = {qr.PRI[b]}　安置区 = {qr.ZONE[c]}")
    else:
        print("二维码：未读到")

    if zres["zones"]:
        print(f"安置区：{'正常' if zres['ok'] else '异常'} —— {zres['reason']}")
        print("  区号  颜色   像素坐标        有球   置信")
        for z in zres["zones"]:
            zid = z["id"] or "-"
            name = z["name"] or "?"
            print(f"   {zid}   {name:6s} ({z['cx']:6.1f},{z['cy']:6.1f}) r={z['r']:3.0f}"
                  f"   {'是' if z['has_ball'] else '否'}   {z['conf']:5.1f}")
    else:
        print(f"安置区：未找到 —— {zres['reason']}")

    if target:
        print(f"\n目标区 = 第 {target['id']} 区（{target['name']}）")
        print(f"  圆心坐标 dx={target['dx']:.1f}mm  dy={target['dy']:.1f}mm")
        print(f"  球在圈内？ {'是 → 先移出' if target['has_ball'] else '否 → 可以直接放'}")

    print("=" * 54)


def annotate(img, detail, zres, target):
    """在图上画框。坐标是 640 宽下算的，这里放大回原图。"""
    vis = img.copy()
    k = img.shape[1] / float(config.PROCESS_WIDTH)

    for z in zres["zones"]:
        hit = target and z["id"] == target["id"]
        color = (0, 220, 0) if hit else (150, 150, 150)
        cx, cy, r = int(z["cx"] * k), int(z["cy"] * k), int(z["r"] * k)
        cv2.circle(vis, (cx, cy), r, color, 2)
        cv2.putText(vis, f"{z['id'] or '-'}:{z['name'] or '?'}", (cx - 30, cy - r - 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)

    if detail:
        cv2.putText(vis, "QR " + "+".join(detail), (12, 26),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 200, 255), 2)
    return vis


def make_test_image(path="test_qr_zone.jpg", balls=(True, True, True), code="2+5+3"):
    """画一张假场地，用来在没有相机时验证代码。

    参数 balls: 三个圈里放不放球，比如 (True, False, True)
    参数 code:  二维码里写什么
    """
    w, h = 640, 480
    img = np.full((h, w, 3), (176, 198, 208), np.uint8)      # 米黄地面

    # 安置区白板 + 黑框
    cv2.rectangle(img, (40, 300), (600, 450), (245, 245, 245), -1)
    cv2.rectangle(img, (40, 300), (600, 450), (20, 20, 20), 3)

    colors = {"red": (36, 28, 237), "blue": (239, 174, 0), "black": (25, 25, 25)}
    for i, name in enumerate(zone.ORDER):
        cx, cy, r = 130 + i * 190, 375, 36
        cv2.circle(img, (cx, cy), r, (18, 18, 18), 4)        # 环
        if balls[i]:
            cv2.circle(img, (cx, cy), 21, colors[name], -1)  # 球
            cv2.circle(img, (cx - 6, cy - 7), 4, (250, 250, 250), -1)   # 高光

    # A4 纸 + 二维码，比例按 200x283
    try:
        enc = cv2.QRCodeEncoder.create()
        code_img = enc.encode(code)
        code_img = cv2.resize(code_img, (170, 170), interpolation=cv2.INTER_NEAREST)
        if code_img.ndim == 2:
            code_img = cv2.cvtColor(code_img, cv2.COLOR_GRAY2BGR)
        cv2.rectangle(img, (215, 8), (415, 291), (250, 250, 250), -1)
        img[65:235, 230:400] = code_img
        cv2.putText(img, "A4", (220, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (120, 120, 120), 1)
    except Exception as e:
        print("当前 OpenCV 没有 QRCodeEncoder，跳过二维码：", e)

    cv2.imwrite(path, img)
    print("已生成", path)
    return path


def selftest():
    """合成图自测。返回是否全过。"""
    optics = load_optics()
    cfg = config.__dict__
    passed = failed = 0

    def check(name, cond, extra=""):
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  [OK] {name} {extra}")
        else:
            failed += 1
            print(f"  [NG] {name} {extra}")

    print("\n[1] 三个球都在")
    make_test_image("t_all.jpg", (True, True, True))
    detail, zres, target = analyse(cv2.imread("t_all.jpg"), optics, cfg, verbose=False)
    check("二维码解出 2+5+3", detail == ("2", "5", "3"), str(detail))
    check("找到 3 个区", len(zres["zones"]) == 3, zres["reason"])
    if len(zres["zones"]) == 3:
        ids = [z["id"] for z in zres["zones"]]
        check("编号是 1/2/3", ids == [1, 2, 3], str(ids))
        check("三个球都在", all(z["has_ball"] for z in zres["zones"]))
        check("目标区是第 3 区", target and target["id"] == 3, target["name"] if target else "")
        check("算出了坐标", target and abs(target["dy"]) > 50,
              f"dx={target['dx']:.0f} dy={target['dy']:.0f}" if target else "")

    print("\n[2] 第 3 区的球已移走")
    make_test_image("t_noball.jpg", (True, True, False))
    _, zres2, _ = analyse(cv2.imread("t_noball.jpg"), optics, cfg, verbose=False)
    # 球拿走后那个圈就没有颜色了，按位置（第三个）找回来
    z3 = zres2["zones"][2] if len(zres2["zones"]) == 3 else None
    check("第 3 区判空", z3 and not z3["has_ball"],
          f"has_ball={z3['has_ball']}" if z3 else "没凑齐三个环")
    check("另外两区还有球", all(z["has_ball"] for z in zres2["zones"][:2]))

    print("\n[3] 二维码格式")
    check("2+5+3 映射正确",
          qr.EOD["2"] == "绿" and qr.PRI["5"] == "深蓝" and qr.ZONE["3"] == "黑")
    check("非法码被拒", qr.Voter.parse("9+7+0") is None)
    check("没有加号也能读", qr.Voter.parse("253") == ("2", "5", "3"))

    print(f"\n结果：{passed} 通过 / {failed} 失败")
    return failed == 0


def live(args):
    """接相机实时跑。二维码走 qr 相机，安置区走 task 相机。

    两个相机各开一个采集线程，互不影响。
    """
    try:
        from .camera import Camera
    except ImportError:
        from pi_vision.camera import Camera

    cam_qr = Camera({**config.CAM_QR, "device": args.qr_dev}, "qr")
    cam_task = Camera({**config.CAM_TASK, "device": args.task_dev}, "task")

    optics_task = load_optics(config.OPTICS_TASK, "camera_task.json")
    cfg = config.__dict__
    voter = qr.Voter(config.QR["pattern"], config.QR["votes"], config.QR["window"])
    last = 0.0
    detail = None

    while True:
        # 二维码：用 qr 相机的原图
        fq, _ = cam_qr.read()
        if fq is not None:
            cands, _ = qr.read(fq)
            code, new_detail = voter.push(cands)
            if new_detail:
                detail = new_detail

        # 安置区：用 task 相机，缩到处理宽度
        ft, _ = cam_task.read()
        if ft is None:
            continue
        small = to_width(ft, config.PROCESS_WIDTH)
        h, w = small.shape[:2]

        now = time.time()
        if now - last > 1.0:
            last = now
            zres = zone.detect(small, cfg)
            target = zone.pick(zres, int(detail[2])) if detail else None
            qr_txt = "+".join(detail) if detail else "未读到"
            print(f"[{time.strftime('%H:%M:%S')}] 码={qr_txt} "
                  f"区数={len(zres['zones'])} {zres['reason']}")
            if target:
                dx, dy, _ = ground.ground_point(target["cx"], target["cy"],
                                                optics_task, w, h)
                print(f"    目标 {target['id']} 区，球={target['has_ball']}，"
                      f"dx={dx:.0f} dy={dy:.0f}")

        cv2.imshow("task camera", annotate(small, detail, zone.detect(small, cfg), None))
        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    cam_qr.close()
    cam_task.close()
    cv2.destroyAllWindows()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", metavar="IMAGE", help="分析一张图")
    ap.add_argument("--make-test", action="store_true", help="生成测试图")
    ap.add_argument("--selftest", action="store_true", help="跑自测")
    ap.add_argument("--live", action="store_true", help="接相机实时跑（双摄）")
    ap.add_argument("--qr-dev", default=config.CAM_QR["device"], help="二维码相机的设备")
    ap.add_argument("--task-dev", default=config.CAM_TASK["device"], help="任务相机的设备")
    args = ap.parse_args()

    if args.make_test:
        make_test_image()
        return
    if args.selftest:
        sys.exit(0 if selftest() else 1)
    if args.live:
        live(args)
        return
    if args.bench:
        img = cv2.imread(args.bench)
        if img is None:
            sys.exit("读不到 " + args.bench)
        optics = load_optics(config.OPTICS_TASK, "camera_task.json")
        detail, zres, target = analyse(img, optics, config.__dict__)
        out = args.bench.rsplit(".", 1)[0] + "_zone.jpg"
        cv2.imwrite(out, annotate(img, detail, zres, target))
        print("可视化：", out)
        return

    ap.print_help()


if __name__ == "__main__":
    main()




