#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""相机标定：把像素坐标映射到机械臂基座坐标（mm）

三种用法
--------
1) 交互点击（需要桌面/VNC，能弹窗）:
       python calibrate.py --image calib.jpg --click
       # 在图上依次点 4~9 个已知点，然后在终端输入它们的世界坐标

2) 已知点对（不用弹窗，适合远程）:
       # points.txt 每行: u v X Y    (像素u 像素v 世界x 世界y)
       python calibrate.py --points points.txt

3) 只更新相机正下方的地面点 C（很重要，影响高度补偿）:
       python calibrate.py --cam-ground 120 -30

输出 calib.json，之后用 vision_to_arm.VisionToArm.load() 读取。
"""
import argparse
import os
import sys

import numpy as np

from vision_to_arm import (VisionToArm, fit_homography, reprojection_error,
                           BALL_H, TARGET_H, ZONE_H)


def load_points_file(path):
    img, wld = [], []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            parts = ln.replace(",", " ").split()
            if len(parts) != 4:
                continue
            u, v, x, y = map(float, parts)
            img.append([u, v])
            wld.append([x, y])
    return img, wld


def click_points(image):
    """在图上点选，返回像素坐标列表"""
    import cv2

    pts = []
    win = "calibrate"

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN:
            pts.append([x, y])
            cv2.drawMarker(image, (x, y), (0, 255, 0),
                           cv2.MARKER_CROSS, 24, 2)
            cv2.putText(image, str(len(pts)), (x + 8, y - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
            cv2.imshow(win, image)

    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    cv2.setMouseCallback(win, on_mouse)
    print("在图上依次点击已知点（建议 4~9 个，覆盖整个工作区）")
    print("点完后按 Enter 结束，按 r 重来，按 q 退出")
    cv2.imshow(win, image)
    while True:
        k = cv2.waitKey(20) & 0xFF
        if k in (13, 10):          # Enter
            break
        if k == ord("q"):
            pts = []
            break
        if k == ord("r"):
            pts = []
            image[:] = image.copy()
            cv2.imshow(win, image)
    cv2.destroyAllWindows()
    return pts


def report(H, img, wld):
    errs = reprojection_error(H, img, wld)
    print("\n各点误差(mm):")
    for i, e in enumerate(errs, 1):
        flag = "  ⚠ 偏大" if e > 3.0 else ""
        print("  #%d  %.2f mm%s" % (i, e, flag))
    rms = float(np.sqrt(np.mean(np.square(errs))))
    print("\nRMS 误差: %.2f mm" % rms)
    if rms < 1.5:
        print("✅ 优秀（<1.5mm）")
    elif rms < 3.0:
        print("✅ 合格（<3mm）")
    else:
        print("❌ 偏大，检查：点的顺序/坐标是否对应、是否共线、镜头是否有畸变")
    return rms


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", help="用于点击标定的图片")
    ap.add_argument("--camera", type=int, default=None, help="直接开摄像头抓一帧")
    ap.add_argument("--click", action="store_true", help="交互点击")
    ap.add_argument("--points", help="点对文件: u v X Y")
    ap.add_argument("--out", default="calib.json")
    ap.add_argument("--cam-height", type=float, default=250.0,
                    help="相机镜头离地高度 mm")
    ap.add_argument("--cam-ground", nargs=2, type=float, metavar=("X", "Y"),
                    help="相机正下方地面点，在机械臂基座坐标系中的坐标 mm")
    ap.add_argument("--show", action="store_true", help="只打印现有标定")
    args = ap.parse_args()

    # ---- 只更新 C ----
    if args.cam_ground and not (args.click or args.points):
        v = VisionToArm.load(args.out) if os.path.exists(args.out) else None
        if v is None:
            print("找不到 %s，请先完成一次标定" % args.out)
            return
        v.cx, v.cy = args.cam_ground
        v.meta["cam_ground_note"] = "measured"
        v.save(args.out)
        print("已更新 C = (%.1f, %.1f)，保存到 %s" % (v.cx, v.cy, args.out))
        return

    # ---- 只打印 ----
    if args.show:
        if not os.path.exists(args.out):
            print("没有标定文件")
            return
        v = VisionToArm.load(args.out)
        print(v)
        print("meta:", v.meta)
        return

    img_pts, wld_pts = [], []

    if args.points:
        img_pts, wld_pts = load_points_file(args.points)
        print("从文件读到 %d 个点对" % len(img_pts))
    elif args.click:
        import cv2
        if args.image:
            frame = cv2.imread(args.image)
            if frame is None:
                print("读不了图片: %s" % args.image)
                return
        elif args.camera is not None:
            cap = cv2.VideoCapture(args.camera)
            ok, frame = cap.read()
            cap.release()
            if not ok:
                print("摄像头打不开")
                return
        else:
            print("--click 需要配合 --image 或 --camera")
            return

        img_pts = click_points(frame)
        if len(img_pts) < 4:
            print("至少需要 4 个点，当前只有 %d 个" % len(img_pts))
            return

        print("\n依次输入这 %d 个点的世界坐标（机械臂基座坐标系，mm）" % len(img_pts))
        print("格式: x y    例如: 300 -50")
        for i, (u, v) in enumerate(img_pts, 1):
            while True:
                try:
                    s = input("点#%d 像素(%d,%d) 的世界坐标: " % (i, u, v))
                    x, y = map(float, s.replace(",", " ").split())
                    wld_pts.append([x, y])
                    break
                except (ValueError, EOFError):
                    print("  格式不对，再试一次（输入 x y）")
    else:
        ap.print_help()
        return

    if len(img_pts) < 4:
        print("点太少")
        return

    H = fit_homography(img_pts, wld_pts)
    rms = report(H, img_pts, wld_pts)

    cg = args.cam_ground if args.cam_ground else [0.0, 0.0]
    v = VisionToArm(H, args.cam_height, cg,
                    meta={"rms_mm": round(rms, 3),
                          "n_points": len(img_pts),
                          "image_pts": img_pts,
                          "world_pts": wld_pts})
    v.save(args.out)
    print("\n已保存: %s" % args.out)

    print("\n示例（假设相机高 %.0fmm）:" % args.cam_height)
    print("  排爆球   z=%.1fmm" % BALL_H)
    print("  转盘目标 z=%.1fmm" % TARGET_H)
    print("  安置区   z=%.1fmm" % ZONE_H)
    if not args.cam_ground:
        print("\n⚠ 还没设置相机正下方地面点 C，高度补偿会不准。")
        print("   量出相机镜头正下方那一点在机械臂坐标里的 x,y，然后运行：")
        print("   python calibrate.py --cam-ground <X> <Y>")


if __name__ == "__main__":
    main()
