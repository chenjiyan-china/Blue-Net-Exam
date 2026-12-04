#!/usr/bin/env python3
"""main.py —— 树莓派视觉节点主程序

运行：
    python3 -m pi_vision.main                      # 接主控
    python3 -m pi_vision.main --bench 图片.jpg      # 离线跑一张图
    python3 -m pi_vision.main --selftest           # 合成图自测

状态机（对应协议 v2）：
    IDLE  --收到 STATE(SCAN)-->  扫描一次  --> 发 DETECT --> 回 IDLE
    任何时候都在算循迹，20Hz 发 TRACK
"""

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime

import cv2
import numpy as np

from . import config, ground, line, objects, qr, turntable
from .camera import Camera
from .link import (SerialLink, TASK_BOMB, TASK_FINISH, TASK_QR, TASK_RAMP,
                   TASK_TURNTABLE, TASK_PLACE, S_AT_TASK, S_ESTOP, S_GRAB_DONE,
                   S_RESCAN, S_RESET, S_STOPPED, S_SCAN, ST_LOW_CONF,
                   ST_NOT_FOUND, ST_OK, EV_QR_OK, EV_QR_FAIL)


# ---------------------------------------------------------------- 工具
def load_optics(base=None, filename="camera.json"):
    """读光学参数。calib/ 下有对应文件就用它覆盖默认值。

    参数 base:     默认值（config.OPTICS_QR 或 config.OPTICS_TASK）
    参数 filename: 标定文件名，两个相机各自一份
    """
    opt = dict(base if base is not None else config.OPTICS)
    p = config.CALIB_DIR / filename
    if p.exists():
        with open(p, "r", encoding="utf-8") as f:
            opt.update({k: v for k, v in json.load(f).items() if k in opt})
    return opt


def resize(frame, width):
    h, w = frame.shape[:2]
    if w == width:
        return frame, 1.0
    scale = width / float(w)
    return cv2.resize(frame, (width, int(h * scale)), interpolation=cv2.INTER_AREA), scale


class VisionNode:
    def __init__(self, args):
        self.args = args
        # 两个相机装的位置不同，光学参数分开
        self.optics = load_optics(config.OPTICS_TASK, "camera_task.json")
        self.optics_qr = load_optics(config.OPTICS_QR, "camera_qr.json")
        self.palette = objects.load_palette(config.CALIB_DIR / "colors.json")

        self.cam_qr = None       # 专看二维码
        self.cam_task = None     # 看排爆、转盘、安置区
        if not args.bench and not args.selftest:
            self.cam_qr = Camera(config.CAM_QR, "qr")
            self.cam_task = Camera(config.CAM_TASK, "task")

        self.link = None
        self.task = 0
        self.scan_req = None          # (task, strict)
        self.estop = False
        self.voter = qr.Voter(config.QR["pattern"], config.QR["votes"], config.QR["window"])
        self.qr_task = None
        self.bomb = 0          # 二维码第一位：排爆物颜色
        self.priority = 0      # 二维码第二位：优先救援目标颜色
        self.zone = 0          # 二维码第三位：安置区编号
        self.tt = turntable.TurntableTracker()

        self.last_hb = 0.0
        self.last_track = 0.0
        self.frames = 0
        self.fps = 0.0
        self._fps_t = time.time()

        os.makedirs(config.LOG_DIR, exist_ok=True)
        self.csv_path = config.LOG_DIR / "events.csv"
        if not self.csv_path.exists():
            with open(self.csv_path, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(["t", "task", "color", "dx", "dy", "dist", "conf", "status"])

        if not args.bench and not args.selftest:
            self.link = SerialLink(config.LINK["port"], config.LINK["baud"],
                                   config.LINK["timeout"])
            self.link.on_state = self.on_state
            self.link.on_param = self.on_param
            self.link.send_ready(ver=2, calib=1 if self.palette else 0, boot_ms=self.boot_ms())

    # ---------------- 启动计时
    @staticmethod
    def boot_ms():
        try:
            with open("/proc/uptime") as f:
                return int(float(f.read().split()[0]) * 1000)
        except Exception:
            return 0

    # ---------------- 协议回调
    def on_state(self, state, arg):
        if state == S_AT_TASK:
            self.task = arg
            print(f"[state] task={arg}")
        elif state in (S_STOPPED, S_SCAN):
            self.scan_req = (self.task, False)
        elif state == S_RESCAN:
            self.scan_req = (self.task, True)
        elif state == S_RESET:
            self.voter.reset()
            self.task = 0
        elif state == S_ESTOP:
            self.estop = True
        elif state == S_GRAB_DONE:
            pass

    def on_param(self, pid, value):
        if pid == 0 and self.cam_task:
            self.cam_task.set_exposure(value)
        print(f"[param] id={pid} value={value}")

    # ---------------- 扫描
    def scan(self, task, strict=False):
        if self.estop:
            return
        if task == TASK_QR:
            return self.scan_qr()
        if task == TASK_TURNTABLE:
            return self.scan_turntable(strict)
        if task in (TASK_BOMB, TASK_PLACE):
            return self.scan_object(task, strict)
        if task == TASK_RAMP:
            return self.scan_ramp()
        if task == TASK_FINISH:
            return self.scan_finish()
        return None

    def scan_qr(self, frames=8):
        """多帧投票，最多看 frames 帧"""
        best = None
        for _ in range(frames):
            fr, _ = self.cam_qr.read()
            if fr is None:
                time.sleep(0.02)
                continue
            # 二维码用原图，缩到 640 再放大反而糊
            cands, quad = qr.read(fr)
            code, detail = self.voter.push(cands)
            best = detail or best
            if code:
                self.link.send_qr(detail[0], detail[1], detail[2], 100)
                self.link.send_event(EV_QR_OK)
                self.log_snapshot(fr, "qr", detail)
                print(f"[qr] {code} -> eod={detail[0]} pri={detail[1]} zone={detail[2]}")
                return detail
        self.link.send_event(EV_QR_FAIL)
        return None

    def scan_turntable(self, strict=False):
        """三点自标定：用盘上 3 个物料构成的等边三角形解出尺度与盘心"""
        best = None
        state = None
        for _ in range(6):
            fr, t = self.cam_task.read()
            if fr is None:
                time.sleep(0.02)
                continue
            small, _ = resize(fr, config.PROCESS_WIDTH)
            found = objects.detect_colored(small, self.palette, config.RESCUE_CLASSES,
                                           self.optics, config.__dict__)
            # 取 3 个面积最大且颜色互不相同的
            picked, used = [], set()
            for d in found:
                if d["id"] in used:
                    continue
                picked.append(d)
                used.add(d["id"])
                if len(picked) == 3:
                    break
            if len(picked) < 3:
                continue
            fit = turntable.fit_equilateral([(d["cx"], d["cy"]) for d in picked])
            state = self.tt.update(t, fit)
            if state and fit.get("ok") and fit["residual_mm"] < 25:
                best = dict(fit=fit, frame=fr, small=small,
                            objects=picked, state=state)

        if best is None:
            self.link.send_detect(TASK_TURNTABLE, 0, 0, 0, 0, 0, 0, ST_NOT_FOUND)
            return None

        fit = best["fit"]
        objs = best["objects"]
        # 优先挑二维码指定的颜色；没有就挑面积最大的
        target = next((d for d in objs if d["id"] == self.priority), objs[0])
        H, W = best["small"].shape[:2]
        dx, dy, dist = turntable.plane_to_robot(target["cx"], target["cy"],
                                                fit["mm_per_px"], self.optics, W, H)
        conf = min(100.0, target["conf"] * (1.0 - min(1.0, fit["residual_mm"] / 40.0)))
        status = ST_OK if conf >= config.DETECT["conf_min"] else ST_LOW_CONF
        self.link.send_detect(TASK_TURNTABLE, 1, target["id"], dx, dy, dist, conf, status)
        self.log_snapshot(best["frame"], "turntable", dict(
            name=target["name"], dx=dx, dy=dy, dist=dist, conf=conf, id=target["id"]))
        print(f"[turntable] mm/px={fit['mm_per_px']:.3f} 盘心={fit['center_px']} "
              f"残差={fit['residual_mm']:.1f}mm ω={best['state']['omega']:.1f}°/s "
              f"停稳={best['state']['stopped']} → {target['name']} "
              f"dx={dx:.1f} dy={dy:.1f} d={dist:.1f}")
        return best

    def scan_object(self, task, strict=False):
        classes = config.BOMB_CLASSES if task == TASK_BOMB else config.RESCUE_CLASSES
        votes = {}
        best = None
        for _ in range(6):
            fr, _ = self.cam_task.read()
            if fr is None:
                time.sleep(0.02)
                continue
            small, _ = resize(fr, config.PROCESS_WIDTH)
            found = objects.detect_colored(small, self.palette, classes, self.optics, config.__dict__)
            if found:
                top = found[0]
                votes[top["id"]] = votes.get(top["id"], 0) + 1
                if best is None or top["conf"] > best["conf"]:
                    best = top
                    best["_frame"] = fr
            if votes and max(votes.values()) >= 3:
                break

        if best is None:
            self.link.send_detect(task, 0, 0, 0, 0, 0, 0, ST_NOT_FOUND)
            return None

        # 投票最高的颜色不是 best 时，说明不稳定
        top_id = max(votes, key=votes.get)
        if top_id != best["id"] or votes[top_id] < 3:
            self.link.send_detect(task, 0, best["id"], best["dx"], best["dy"],
                                  best["dist"], best["conf"], ST_LOW_CONF)
            return None

        status = ST_OK if best["conf"] >= config.DETECT["conf_min"] else ST_LOW_CONF
        self.link.send_detect(task, 1, best["id"], best["dx"], best["dy"],
                              best["dist"], best["conf"], status)
        self.log_snapshot(best["_frame"], f"task{task}", best)
        print(f"[detect] task={task} color={best['name']}({best['id']}) "
              f"dx={best['dx']:.1f} dy={best['dy']:.1f} d={best['dist']:.1f} conf={best['conf']:.0f}")
        return best

    def scan_ramp(self):
        fr, _ = self.cam_task.read()
        if fr is None:
            return None
        small, _ = resize(fr, config.PROCESS_WIDTH)
        blob = ground.find_dark_blob(small)
        if blob is None:
            self.link.send_detect(TASK_RAMP, 0, 0, 0, 0, 0, 0, ST_NOT_FOUND)
            return None
        H, W = small.shape[:2]
        dist = ground.row_to_ground(blob["top"], self.optics, W, H)
        dx = (blob["center"][0] - W / 2.0) * (config.LINE["mm_per_px_default"])
        conf = min(100.0, blob["ratio"] * 400)
        self.link.send_detect(TASK_RAMP, 0, 0, dx, 0, dist, conf, ST_OK)
        return blob

    def scan_finish(self):
        fr, _ = self.cam_task.read()
        if fr is None:
            return None
        small, _ = resize(fr, config.PROCESS_WIDTH)
        ratio = ground.color_ratio(small, self.palette, "magenta")
        conf = min(100.0, ratio * 300)
        self.link.send_detect(TASK_FINISH, 0, 0, 0, 0, 0, conf, ST_OK)
        return ratio

    # ---------------- 循迹
    def tick_track(self):
        if self.cam_task is None:
            return
        fr, _ = self.cam_task.read()
        if fr is None:
            return
        self.frames += 1
        now = time.time()
        if now - self._fps_t >= 1.0:
            self.fps = self.frames / (now - self._fps_t)
            self.frames = 0
            self._fps_t = now
        if now - self.last_track < config.LINK["track_interval"]:
            return
        self.last_track = now
        small, _ = resize(fr, config.PROCESS_WIDTH)
        r = line.track(small, config.__dict__)
        self.link.send_track(r["e"], r["theta"], r["q"])

    # ---------------- 主循环
    def run(self):
        print(f"[boot] optics={self.optics}")
        while True:
            if self.scan_req:
                task, strict = self.scan_req
                self.scan_req = None
                t0 = time.time()
                self.scan(task, strict)
                print(f"[scan] task={task} {(time.time()-t0)*1000:.0f} ms")

            self.tick_track()

            now = time.time()
            if now - self.last_hb > config.LINK["hb_interval"]:
                self.last_hb = now
                self.link.send_hb(fps=self.fps, calib_ok=True)

            time.sleep(0.003)

    # ---------------- 日志
    def log_snapshot(self, frame, tag, info):
        if not config.LOG["save_snapshots"] or frame is None:
            return
        ts = datetime.now().strftime("%H%M%S_%f")[:10]
        path = config.LOG_DIR / f"{ts}_{tag}.jpg"
        try:
            cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
            with open(self.csv_path, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if isinstance(info, dict):
                    w.writerow([ts, tag, info.get("name", ""), info.get("dx", ""),
                                info.get("dy", ""), info.get("dist", ""),
                                info.get("conf", ""), info.get("id", "")])
                else:
                    w.writerow([ts, tag, info])
        except Exception as e:
            print("[log] failed:", e)


# ---------------------------------------------------------------- 入口
def run_bench(path):
    """离线跑一张图，打印所有检测结果"""
    img = cv2.imread(path)
    if img is None:
        sys.exit(f"读不到 {path}")
    optics = load_optics(config.OPTICS_TASK, "camera_task.json")
    palette = objects.load_palette(config.CALIB_DIR / "colors.json")
    small, scale = resize(img, config.PROCESS_WIDTH)
    print(f"图像 {img.shape} → 处理 {small.shape} (scale={scale:.3f})")

    print("\n--- 二维码 ---")
    cands, quad = qr.read(small)
    print("候选:", cands, "| 纸张四边形:", None if quad is None else quad.tolist())

    print("\n--- 救援物料 ---")
    for d in objects.detect_colored(small, palette, config.RESCUE_CLASSES, optics, config.__dict__):
        print(f"  {d['name']:10s} conf={d['conf']:5.1f} dx={d['dx']:7.1f} "
              f"dy={d['dy']:7.1f} dist={d['dist']:7.1f}")

    print("\n--- 爆炸物 ---")
    for d in objects.detect_colored(small, palette, config.BOMB_CLASSES, optics, config.__dict__):
        print(f"  {d['name']:10s} conf={d['conf']:5.1f} dx={d['dx']:7.1f} "
              f"dy={d['dy']:7.1f} dist={d['dist']:7.1f}")

    print("\n--- 循迹 ---")
    print(" ", line.track(small, config.__dict__))

    print("\n--- 黑区（坡道）---")
    print(" ", ground.find_dark_blob(small))

    out = path.rsplit(".", 1)[0] + "_detect.jpg"
    vis = small.copy()
    for d in objects.detect_colored(small, palette, config.RESCUE_CLASSES, optics, config.__dict__) + \
             objects.detect_colored(small, palette, config.BOMB_CLASSES, optics, config.__dict__):
        x, y, w, h = d["box"]
        cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 255, 0), 2)
        cv2.putText(vis, f"{d['name']} {d['dist']:.0f}mm", (x, max(12, y - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
    if quad is not None:
        cv2.polylines(vis, [quad.astype(np.int32)], True, (255, 0, 0), 2)
    cv2.imwrite(out, vis)
    print(f"\n可视化已保存: {out}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default=config.LINK["port"])
    ap.add_argument("--bench", metavar="IMAGE")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.bench:
        run_bench(args.bench)
        return
    if args.selftest:
        from .tools.selftest import run_all
        run_all()
        return

    config.LINK["port"] = args.port
    node = VisionNode(args)
    try:
        node.run()
    except KeyboardInterrupt:
        print("\n[exit] by user")
    finally:
        if node.link:
            node.link.close()
        if node.cam:
            node.cam_task.close()
            node.cam_qr.close()


if __name__ == "__main__":
    main()
