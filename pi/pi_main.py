#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""树莓派端主控：串口状态机 + 视觉决策

真机运行:
    python pi_main.py /dev/ttyUSB0 --lease --cam-role color
    python pi_main.py /dev/ttyUSB0 --cam-dev /dev/video2

仿真运行（不需要硬件）:
    python pi_main.py --demo

启动顺序
--------
1. 打开串口 → 立刻发 `HELLO`（告诉控制板"我起来了"）
2. 板子回 ACK 后，才开始接收任务 —— 解决"派开机 20 秒、板子已经跑了"的问题

一次识别任务（板子发 STOP）
---------------------------
    拍照 → vision.detect_scene（找球/圆台/排爆桶）
        → RSP 回"可抓的目标"（最多 3 个）
        → 如果画面里有排爆桶，另发一条 PLACE 给它放球的坐标
          （桶是容器，不是抓取目标）
"""
import argparse
import os
import sys
import time

from serial_link import SerialLink, SerialTransport, make_fake_pair, PROTO_VER

# 演示用的控制板模拟器在 ../sim 下
_SIM_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sim"))
if os.path.isdir(_SIM_DIR) and _SIM_DIR not in sys.path:
    sys.path.insert(0, _SIM_DIR)

# 目标高度（mm）—— 和高度的唯一定义处保持一致
try:
    from vision_to_arm import BALL_H as Z_BALL, TARGET_H as Z_FRUSTUM, \
        Z_DROP as Z_BUCKET
except Exception:                       # 独立运行时兜底
    Z_BALL, Z_FRUSTUM, Z_BUCKET = 34.9, 110.0, 65.0

_V2A = None


def _vision_to_arm():
    """有 calib.json 就用真坐标，没有就返回 None（用占位换算）"""
    global _V2A
    if _V2A is None:
        try:
            from vision_to_arm import VisionToArm
            _V2A = VisionToArm.load("calib.json")
        except Exception:
            _V2A = False
    return _V2A or None


def pixel_to_mm(cx, cy, h_obj=Z_BALL):
    """像素 → 机械臂基座坐标（mm）

    标定过就用单应矩阵 + 高度补偿；没标定就退回线性占位（不能用于真抓取）。
    """
    v = _vision_to_arm()
    if v is not None:
        x, y, _ = v.pixel_to_object(cx, cy, h_obj)
        return x, y
    return cx * 0.5, cy * 0.5


# ---------------- 视觉接口 ----------------
class CameraStub:
    """占位相机（只有 --demo 用）"""

    def __init__(self):
        self.n = 0

    def grab(self):
        self.n += 1
        return "frame%d" % self.n


def vision_detect(frame, palette=None, want=None):
    """真实识别：一帧 → {"items": [...], "bucket": {...}}"""
    from vision import detect_scene
    return detect_scene(frame, palette=palette, want=want)


# ---------------- 主控 ----------------
class PiController:
    def __init__(self, link, camera=None, detect=None, target=("R", "F"),
                 verbose=True, lease=None, palette=None,
                 ):
        self.link = link
        self.camera = camera
        self.lease = lease
        self.detect = detect or vision_detect
        self._real_detect = detect is None      # 只有默认实现吃 palette
        self.target_color = target[0]
        self.target_kind = {"B": "ball", "F": "frustum"}.get(target[1])
        self.palette = self._to_words(palette)
        # 本任务只负责 2/3：小球进排爆桶；圆台放安置区由任务4负责
        self.phase = "ball"                     # 当前阶段：ball / frustum
        self.task_colors = {}                   # {"ball": A, "frustum": B}
        try:
            from colors import to_word
            self.target_word = to_word(target[0], "") or ""
        except Exception:
            self.target_word = ""
        self.frames = 3          # 每次 STOP 拍几帧取最好的一帧
        self.verbose = verbose
        self.state = "IDLE"
        self.task_done = 0
        self.task_fail = 0
        self.ready = False

        # 放球点（臂基座系常数）—— 相机跟着臂转，靠视觉测桶不可靠
        self.place = None
        try:
            from place_point import load as _load_place
            self.place = _load_place()
        except Exception:
            pass

    def log(self, *a):
        if self.verbose:
            print("[Pi]", *a)

    # ---------- 启动握手 ----------
    def handshake(self, retries=None):
        """发 HELLO 直到板子 ACK —— 板子收到才开始跑路线"""
        r = self.link.retries if retries is None else retries
        for i in range(r + 1):
            ok, seq = self.link.send_reliable("HELLO", PROTO_VER, "1")
            if ok:
                self.ready = True
                self.log("握手成功（HELLO seq=%d）" % seq)
                return True
            self.log("握手第 %d 次没回应，重试…" % (i + 1))
        self.log("握手失败：板子没上电/串口不对，仍继续运行（识别照常）")
        return False

    # ---------- 单步 ----------
    def step(self, timeout=0.02):
        for m in self.link.poll():
            if m.type not in ("ACK", "NAK"):
                self.link.ack(m.seq)
            self.on_message(m)
        self.link.heartbeat()
        time.sleep(timeout)

    def on_message(self, m):
        self.log("收到 %-7s seq=%-3s %s" % (m.type, m.seq, ",".join(m.fields)))

        if m.type == "PREP":
            cam = m.field(0, "M")
            uses = m.field(1, "1")
            prof = m.field(2, "color")
            try:
                uses = int(uses)
            except ValueError:
                uses = 1
            self.log("预热相机 cam=%s uses=%d profile=%s" % (cam, uses, prof))
            if self.lease is not None:
                self.lease.warm(uses=uses, profile=prof)
            return

        if m.type == "ARRIVED":
            self.state = "MOVING"
            ok, _ = self.link.send_reliable("TGT", self.target_color,
                                            "F" if self.target_kind == "frustum" else "B")
            self.log("上报目标 %s/%s -> %s" %
                     (self.target_color, self.target_kind,
                      "ACK" if ok else "无响应"))
            self.state = "WAIT_STOP"

        elif m.type == "STOP":
            self.on_stop(m.field(0))

        elif m.type == "DONE":
            result = m.field(0, "")
            if result == "OK":
                self.task_done += 1
            else:
                self.task_fail += 1
            self.state = "IDLE"

        elif m.type == "HELLO":
            # 板子先开机、反过来问我们 —— 回 ACK 已经自动发过了
            self.log("板子来问好，回 ACK")

    def _grab(self):
        """取一帧：有租约走热流，否则用传进来的相机"""
        if self.lease is not None:
            h = self.lease.acquire(wait_s=1.5)
            if h is None:
                self.log("租约没就绪，回退到直连相机")
                return self.camera.grab() if self.camera else None
            ok, frame = h.read()
            h.release()
            return frame if ok else None
        return self.camera.grab() if self.camera else None

    @staticmethod
    def _to_words(palette):
        """把 ['D','L','Y'] 或 'darkblue,lightblue' 统一成颜色名列表"""
        if not palette:
            return None
        if isinstance(palette, str):
            palette = [p for p in palette.replace(",", " ").split() if p]
        try:
            from colors import to_word
        except Exception:
            to_word = lambda x, d=None: d        # noqa: E731
        out = []
        for p in palette:
            s = str(p)
            out.append(to_word(s, s) if len(s) <= 2 else s)
        return out

    def _detect_scene(self, frame):
        """带目标类型 + 色板调用识别

        want='ball'    -> 先按"先找球再定色"（红绿蓝）
        want='frustum' -> 先按逐色掩膜（深蓝/浅蓝/黄/黑）
        色板能把"黄被认成红"这类歧义纠正过来
        """
        if self._real_detect:
            return self.detect(frame, palette=self.palette,
                               want=self.target_kind)
        return self.detect(frame)

    def on_stop(self, idx):
        """圆盘停稳：拍几帧 → 识别 → 回 RSP（所有识别结果的坐标）

        拍 3 帧取"最好的一帧"：黑色目标亮度卡在阈值附近时，单帧可能整颗丢，
        多拍两帧能明显减少"这一停什么都没看到"的概率。
        """
        self.state = "DETECT"
        req = int(idx) if str(idx).isdigit() else 0

        best = None
        best_score = -1
        best_frame = None
        for _ in range(max(self.frames, 1)):
            frame = self._grab()
            if frame is None:
                continue
            try:
                sc = self._detect_scene(frame)
            except Exception as e:
                self.log("识别异常: %s" % e)
                continue
            items = sc.get("items") or []
            # 打分：命中目标色 > 物体数量
            hit = sum(1 for it in items if it["color"] == self.target_word)
            score = hit * 10 + len(items)
            if score > best_score:
                best, best_score, best_frame = sc, score, frame

        if best is None:
            self.log("工位 %s：取不到画面 -> RSP TIMEOUT" % idx)
            self.link.send_result(req, "TIMEOUT", [])
            self.state = "WAIT_STOP"
            return
        scene = best

        items = scene.get("items") or []
        # 一局里两个任务连着做：看画面里有球还是有圆台，自动切阶段
        balls = [it for it in items if it["kind"] == "ball"]
        frus = [it for it in items if it["kind"] == "frustum"]
        if balls:
            self.phase = "ball"
        elif frus:
            self.phase = "frustum"
        chosen = balls if balls else frus
        target_word = self.task_colors.get(self.phase, self.target_word)

        self.log("工位 %s：%s阶段，看到 %d 个目标"
                 % (idx, "小球" if self.phase == "ball" else "圆台",
                    len(chosen)))

        from colors import to_letter as letter
        recs = []
        for it in chosen[:3]:
            z = Z_BALL if it["kind"] == "ball" else Z_FRUSTUM
            x, y = pixel_to_mm(it["cx"], it["cy"], z)
            recs.append((letter(it["color"], "?"), x, y, z,
                         100 if it["color"] == target_word else 60))

        if not recs:
            # 没有可抓目标（可能是到了安置区 —— 那属于任务 4，由队友的程序负责）
            self.log("工位 %s：没有可抓目标 -> RSP EMPTY" % idx)
            self.link.send_result(req, "EMPTY", [])
            self.state = "WAIT_STOP"
            return

        ok, _ = self.link.send_result(req, "OK", recs)
        self._send_place_any(req, best_frame)
        self.state = "WAIT_DONE" if ok else "WAIT_STOP"

    def _send_place_any(self, req, frame=None):
        """只有小球阶段发 PLACE（排爆桶）

        圆台放安置区属于**任务 4**（队友负责：认三个黑环 + 清场 + 放），
        这边只管把圆台抓起来，坐标已经在 RSP 里给过了。
        """
        if self.phase == "ball":
            return self._send_place(req, frame)
        self.log("圆台阶段：放置由任务4（安置区）负责，这里不发 PLACE")
        return False

    def _send_place(self, req, frame=None):
        """把放球点（排爆桶）发给板子

        优先级：
          1. 标定过的 `place.json` —— 最准，推荐
          2. 没标定时，如果画面里能看到桶，就用视觉测一个（保底）
          3. 两个都没有，就不发，让板子用固定值或报错

        ⚠️ 为什么不默认用视觉测桶：
           相机装在机械臂上、跟着臂转。放球时臂要转到"面向桶"的方向，
           而这个角度**每颗球都不一样**（中间球 180°，两边的球 160°/200°），
           相机位姿每次不同 → 观察位标定的单应矩阵在放球位姿不适用。
           好在小车放球时**不动**，桶在臂基座系里是常数 → 标定一次最稳。
        """
        p = self.place
        if p is not None:
            ok, _ = self.link.send_place(req, p["x"], p["y"], p["z"], 100)
            self.log("放置点(标定值) (%.0f, %.0f) z=%.0f -> %s"
                     % (p["x"], p["y"], p["z"], "ACK" if ok else "无响应"))
            return ok

        if frame is not None:
            try:
                from bucket import detect_bucket
                cands = detect_bucket(frame)
            except Exception as e:
                self.log("桶检测不可用: %s" % e)
                cands = []
            h = frame.shape[0] if hasattr(frame, "shape") else 0
            # 兜底要保守：可信度够高、且不在画面最下沿（那里常有黑色边框/线）
            good = [d for d in cands
                    if d["conf"] >= 80 and (not h or d["cy"] < 0.90 * h)]
            if good:
                d = good[0]
                x, y = pixel_to_mm(d["cx"], d["cy"], Z_BUCKET)
                ok, _ = self.link.send_place(req, x, y, Z_BUCKET, int(d["conf"]))
                self.log("放置点(视觉兜底) (%.0f, %.0f) z=%.0f conf=%d -> %s"
                         % (x, y, Z_BUCKET, d["conf"],
                            "ACK" if ok else "无响应"))
                return ok

        self.log("没有 place.json、画面里也没看到桶 -> 不发 PLACE"
                 "（先跑 place_point.py --set x y）")
        return False

    def run(self, duration=None):
        t0 = time.time()
        self.link.start_heartbeat()
        self.handshake()
        try:
            while True:
                self.step()
                if duration and time.time() - t0 > duration:
                    break
        except KeyboardInterrupt:
            pass
        finally:
            self.link.stop_heartbeat()


# ---------------- 演示 ----------------
def demo():
    try:
        from stm32_sim import McuSim  # type: ignore[import-not-found]
    except ImportError:
        print("找不到 stm32_sim（应该在 car/sim/ 下）")
        print("检查目录结构，或直接 cd 到 sim/ 里跑 test_protocol.py")
        return

    a, b = make_fake_pair()
    pi = SerialLink(a, ack_timeout=0.2)
    mcu = McuSim(b, verbose=False)
    mcu.start()

    # 假识别器：奇数帧红圆台、偶数帧绿圆台
    seq = {"n": 0}

    def fake_detect(frame):
        seq["n"] += 1
        color = "red" if seq["n"] % 2 == 1 else "green"
        return {"items": [{"color": color, "kind": "ball", "shape": "B",
                           "cx": 640, "cy": 360, "r": 40, "area": 5000,
                           "conf": 3}],
                "bucket": {"cx": 900, "cy": 400, "r": 38, "area": 4500,
                           "conf": 80}}

    ctrl = PiController(pi, CameraStub(), fake_detect, target=("R", "B"))
    # 演示里给一个放球点（真机上是 place.json）
    ctrl.place = {"x": 210.0, "y": -215.0, "z": 65.0}
    ctrl.log("=== 场景开始 ===")

    def pump(seconds=0.4):
        t = time.time()
        while time.time() - t < seconds:
            ctrl.step()

    ctrl.handshake()
    mcu.arrived()
    pump()
    mcu.prep("M", 2, "color")
    pump(0.2)
    mcu.stop_disc(1)
    pump(0.6)
    mcu.done("OK")
    pump()
    mcu.stop_disc(2)
    pump(0.6)

    ctrl.log("=== 场景结束 ===")
    ctrl.log("成功 %d 次，失败 %d 次" % (ctrl.task_done, ctrl.task_fail))
    mcu.stop()

    assert ctrl.ready, "握手应当成功"
    assert ctrl.task_done == 1, "期望成功 1 次"
    assert ctrl.task_fail == 0, "期望失败 0 次"
    assert mcu.places, "应当发过 PLACE（排爆桶放球点）"
    assert mcu.results, "应当发过 RSP"
    print("\n演示通过 ✅（RSP %d 条，PLACE %d 条）"
          % (len(mcu.results), len(mcu.places)))


def load_task(path="task.json"):
    """读任务号 → 三个颜色（**任务 1 的产出**）

    二维码识别是队友负责的，她的程序只要把结果写成 task.json 就行：

        {"explosive": "red", "rescue": "darkblue", "zone": "blue"}

    explosive = A 排爆物(小球)颜色 / rescue = B 救援目标(圆台)颜色
    zone      = C 安置区颜色（**任务 4 用，我这里只透传**）
    """
    import json
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    path = path if os.path.isabs(path) else os.path.join(here, path)
    try:
        # utf-8-sig：队友在 Windows 上用记事本/其他工具写，可能带 BOM
        with open(path, encoding="utf-8-sig") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    a = d.get("explosive")
    b = d.get("rescue")
    if not a or not b:
        return None
    return a, b, d.get("zone")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("port", nargs="?", default=None)
    ap.add_argument("--target", default="R")
    ap.add_argument("--shape", default="F", choices=["B", "F"])
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--lease", action="store_true",
                    help="启用相机租约（PREP 预热 + 热流复用）")
    ap.add_argument("--cam-dev", default=None,
                    help="相机设备（默认按 --cam-role 从 camera_conf 取）")
    ap.add_argument("--cam-role", default="color", choices=["color", "qr"],
                    help="用哪台相机做识别")
    ap.add_argument("--profile", default="color", help="相机档位 main/color/qr")
    ap.add_argument("--task-json", default="task.json",
                    help="任务1（二维码）写出的颜色文件，默认 task.json")
    ap.add_argument("--no-task-json", action="store_true",
                    help="不读 task.json，完全用命令行参数")
    args = ap.parse_args()

    if args.demo:
        demo()
        return

    if not args.port:
        ap.error("需要串口设备，或使用 --demo")

    lease = None
    if args.lease:
        from camera_lease import CameraLease
        cam_dev = args.cam_dev
        if cam_dev is None:
            try:
                from camera_conf import device_for
                cam_dev = device_for(args.cam_role)
            except Exception:
                cam_dev = "/dev/video0"
        lease = CameraLease(cam_dev, profile=args.profile, verbose=True)
        print("相机租约：%s (档位 %s)" % (cam_dev, args.profile))

    link = SerialLink(SerialTransport(args.port, 115200))
    palette = args.palette
    task_colors = {}

    # 任务1（二维码）的产出：颜色。这里只消费，不做识别
    if not args.no_task_json:
        t = load_task(args.task_json)
        if t:
            a, b, c = t
            palette = palette or [a, b, c]
            task_colors = {"ball": a, "frustum": b}
            print("读入 task.json：排爆物=%s  救援目标=%s  安置区=%s"
                  % (a, b, c or "-"))
        else:
            print("⚠ 没读到 task.json（%s）—— 用命令行参数继续" % args.task_json)

    ctrl = PiController(link, CameraStub(), None,
                        target=(args.target, args.shape), lease=lease,
                        palette=palette)
    ctrl.task_colors = task_colors
    if task_colors.get("ball"):
        ctrl.target_word = task_colors["ball"]
    print("主控启动（负责任务 2/3），目标 %s/%s，色板 %s，租约 %s"
          % (args.target, args.shape, ctrl.palette or "不限",
             "开" if lease else "关"))

    ctrl.run()


if __name__ == "__main__":
    main()
