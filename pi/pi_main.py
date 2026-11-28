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
        # 二进制那一路（扫码）挂到链路层：不管怎么启动，扫码回调都在
        try:
            self.link.on_state = self._on_qr_state
        except Exception:
            pass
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
        self.zone_code = 0                      # C：安置区编号 1/2/3
        try:
            from colors import to_word
            self.target_word = to_word(target[0], "") or ""
        except Exception:
            self.target_word = ""
        self.frames = 3          # 每次 STOP 拍几帧，多数投票
        self.qr_ms = 800         # 单帧解码预算
        self.qr_tries = 12       # 最多试几帧
        self.qr_votes = 2        # 队友的 Reader 要几票一致
        self.qr_paths = ["~/projects/qr_zone"]   # 队友 pi_vision 的位置
        self.qr_dev = None       # 临时指定扫码相机

        # ---- 视觉对中（舵机开环会跑偏，所以让 Pi 一边转一边看）----
        self.mode = "servo"      # servo=边转边对中 / judge=只回 YES/NO
        self.arm_speed = 30      # 云台转动速度（板子 Servo 单位）
        self.arm_sign = 1        # 云台方向：目标在右边时，速度取 +1 倍还是 -1 倍
        self.coarse_ms = 0       # 第一次粗转（0=不做，交给板子先转到位）
        self.fine_ms = 120       # 单次微调时的最大时长
        self.ms_per_px = 1.2     # 标定值：横向 1 像素 ≈ 多少 ms 的转动
        self.tol_px = 20         # 居中容差
        self.align_steps = 10    # 最多微调几步

        self.verbose = verbose
        self.state = "IDLE"
        self.task_done = 0
        self.task_fail = 0
        self.ready = False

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
            self.state = "WAIT_STOP"

        elif m.type == "STOP":
            # V1：STOP,seq,请求号,任务点,球位
            req = self._as_int(m.field(0), 0)
            station = self._as_int(m.field(1), 0)
            obj = self._as_int(m.field(2), 0)
            self.on_stop(req, station, obj)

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

    def _detect_scene(self, frame, want=None):
        """带目标类型 + 色板调用识别

        want='ball'    -> 先按"先找球再定色"（红绿蓝）
        want='frustum' -> 先按逐色掩膜（深蓝/浅蓝/黄/黑）
        色板能把"黄被认成红"这类歧义纠正过来
        """
        if self._real_detect:
            return self.detect(frame, palette=self.palette,
                               want=want or self.target_kind)
        return self.detect(frame)

    def on_stop(self, request_id, station, obj_index=0):
        """板子停车问一句：「眼前这个是不是目标？」

        两条结果**分开回**，含义不混：
            $RSP,seq,req,YES|NO   ← 只是"是不是目标色"
            $AIM,seq,req,OK|FAIL  ← 对中完成了吗（只有 YES 之后才发）

        板子的用法：
            RSP NO   → 不是目标，去下一个球位 / 等转盘下一个
            RSP YES  → 是目标，先别夹，等 AIM
            AIM OK   → 已经对准，夹
            AIM FAIL → 是目标但没对中（可以按兜底策略处理）
        """
        self.state = "DETECT"
        # station 用的是**板子的锚点编号**（M3/M4/M5），不是"第几个任务"：
        #   3 = M3 排爆球（任务2）   4 = M4 圆台（任务3）   5 = M5 安置区（任务4）
        if station == 5:
            self.on_zone_stop(request_id)
            return
        if station == 4:
            # M4 转盘会转，分两段：idx=0 先对中最新的圆台（不判色）
            #                      idx=1 转盘停了再判颜色
            self.on_m4_stop(request_id, phase=obj_index)
            return

        kind = "ball"
        want = self.task_colors.get(kind) or self.target_word

        matched = self._match(kind, want, station)
        self.link.send_judge(request_id, matched)

        if not matched:
            self.state = "WAIT_STOP"
            return

        if self.mode == "servo":
            self.log("任务点 %d：确认是目标，开始对中" % station)
            aimed = self.visual_center(kind, want)
            if not aimed:
                self.log("⚠ 对中没收敛到 ±%dpx，回 AIM FAIL（目标确实是匹配的）"
                         % self.tol_px)
            self.link.send_aim(request_id, aimed)
            self.state = "WAIT_DONE" if aimed else "WAIT_STOP"
        else:
            # judge 模式：不做对中，直接告诉板子"可以夹"
            self.link.send_aim(request_id, True)
            self.state = "WAIT_DONE"

    # ---------------- M4 转盘（两段式）----------------
    def _nearest_frustum(self, frame):
        """画面里最近（面积最大）的那个圆台，不判颜色"""
        try:
            sc = self._detect_scene(frame, want="frustum")
        except Exception as e:
            self.log("圆台识别异常: %s" % e)
            return None
        items = [it for it in sc.get("items") or [] if it["kind"] == "frustum"]
        if not items:
            return None
        return max(items, key=lambda t: t["area"])

    def on_m4_stop(self, request_id, phase=0):
        """M4：转盘上"最近的那个圆台"

        phase = 0  刚到点位：**只对中，不判颜色**
        phase = 1  转盘停稳：**只判颜色**（对就回 YES，板子去抓；不对回 NO）
        """
        want = self.task_colors.get("frustum") or self.target_word

        # 先确认画面里有圆台
        found = None
        for frame in self._frames(max(self.frames, 2)):
            found = self._nearest_frustum(frame)
            if found:
                break
        if not found:
            self.log("M4 阶段 %d：画面里没看到圆台 -> NO" % phase)
            self.link.send_judge(request_id, False)
            self.state = "WAIT_STOP"
            return

        if phase == 0:
            # ---- 第一段：只对中 ----
            self.log("M4 对中：最近圆台 (%d,%d) 面积 %d（不看颜色）"
                     % (found["cx"], found["cy"], found["area"]))
            self.link.send_judge(request_id, True)
            if self.mode == "servo":
                ok = self.visual_center(finder=self._finder_frustum)
            else:
                ok = True
            self.link.send_aim(request_id, ok)
            self.state = "WAIT_DONE" if ok else "WAIT_STOP"
            return

        # ---- 第二段：只判颜色 ----
        matched = self._match("frustum", want, 4)
        self.log("M4 判色：最近圆台是 %s，目标 %s -> %s"
                 % (found["color"], want or "?", "YES" if matched else "NO"))
        self.link.send_judge(request_id, matched)

        if not matched:
            self.log("颜色不对：保持静止，等转盘下一个")
            self.state = "WAIT_STOP"
            return

        if self.mode == "servo":
            ok = self.visual_center(finder=self._finder_frustum)
            self.link.send_aim(request_id, ok)
            self.state = "WAIT_DONE" if ok else "WAIT_STOP"
        else:
            self.link.send_aim(request_id, True)
            self.state = "WAIT_DONE"

    def _finder_frustum(self, frame):
        """给对中循环用：返回最近圆台的中心"""
        it = self._nearest_frustum(frame)
        return (it["cx"], it["cy"]) if it else None

    def _match(self, kind, want, station=0):
        """拍几帧投票：眼前这个东西是不是目标色"""
        votes = []
        for _ in range(max(self.frames, 1)):
            frame = self._grab()
            if frame is None:
                continue
            try:
                sc = self._detect_scene(frame, want=kind)
            except Exception as e:
                self.log("识别异常: %s" % e)
                continue
            items = [it for it in sc.get("items") or [] if it["kind"] == kind]
            if not items:
                votes.append(False)
                continue
            near = max(items, key=lambda t: t["area"])   # 最近的（最大）那个
            votes.append(near["color"] == want)

        ok = (sum(votes) * 2 > len(votes)) if votes else False
        self.log("任务点 %d：目标=%s → %d/%d 帧匹配 → %s"
                 % (station, want or "?", sum(votes), len(votes),
                    "YES" if ok else "NO"))
        return ok

    # ---------------- 视觉对中（舵机开环补偿）----------------
    def _finder_kind(self, kind, want):
        """默认的找人方式：按类型找，取最大（最近）的那个"""
        def find(frame):
            sc = self._detect_scene(frame, want=kind)
            items = [it for it in sc.get("items") or [] if it["kind"] == kind]
            if not items:
                return None
            near = max(items, key=lambda t: t["area"])
            return near["cx"], near["cy"]
        return find

    def visual_center(self, kind=None, want=None, finder=None):
        """把目标转到画面正中：粗转一次 → 反复"看一眼、转一点"直到居中

        finder(frame) 返回 (cx, cy) 或 None；不传就按 kind/want 找。
        返回 True = 已居中；False = 没收敛（超步数 / 丢目标 / 板子没回应）
        """
        finder = finder or self._finder_kind(kind, want)

        if self.coarse_ms:
            self.log("粗转 %d ms（先转个大半，剩下靠微调）" % self.coarse_ms)
            ok, _ = self.link.send_arm("Y", self.arm_speed * self.arm_sign,
                                       self.coarse_ms)
            if not ok:
                self.log("粗转没收到 ACK")
            self.link.wait_done(self.coarse_ms / 1000.0 + 1.0)

        for step in range(1, self.align_steps + 1):
            frame = self._grab()
            if frame is None:
                self.log("对中：取不到画面")
                return False
            pos = finder(frame)
            if pos is None:
                self.log("对中：画面里看不到目标了")
                return False
            cx = pos[0]
            width = frame.shape[1]
            dx = cx - width / 2.0

            if abs(dx) <= self.tol_px:
                self.log("对中完成：偏差 %.0f px（第 %d 步）" % (dx, step - 1))
                return True

            ms = int(round(abs(dx) * self.ms_per_px))
            ms = max(25, min(ms, self.fine_ms))
            # 方向约定：目标在画面右侧(dx>0) -> 正速度（右转）
            #           目标在画面左侧(dx<0) -> 负速度（左转）
            # 板子 ArmYawLeftSpeed = -50，和这里一致；接线反了用 --arm-sign -1
            sign = 1 if dx > 0 else -1
            self.log("对中第 %d 步：偏差 %+.0f px -> 转 %d ms"
                     % (step, dx, ms))
            ok, _ = self.link.send_arm("Y", sign * self.arm_speed * self.arm_sign,
                                       ms)
            if not ok:
                self.log("对中：ARM 没收到 ACK")
                return False
            self.link.wait_done(ms / 1000.0 + 0.8)

        self.log("对中：%d 步还没收敛，放弃" % self.align_steps)
        return False

    # ---------------- 安置区（工位 5 = 板子的 M5，模块归队友）----------------
    def _zone_module(self):
        """找到队友的 pi_vision.zone + config"""
        import importlib
        import os
        import sys

        def try_import():
            try:
                z = importlib.import_module("pi_vision.zone")
                c = importlib.import_module("pi_vision.config")
                return z, c
            except Exception:
                return None

        mod = try_import()
        if mod is not None:
            return mod
        for p in self.qr_paths:
            p = os.path.expanduser(p)
            if os.path.isdir(p) and p not in sys.path:
                sys.path.insert(0, p)
                mod = try_import()
                if mod is not None:
                    return mod
        return None

    def _frames(self, n):
        """连着取 n 帧"""
        out = []
        for _ in range(max(int(n), 1)):
            f = self._grab()
            if f is not None:
                out.append(f)
        return out

    def _zone_ring(self, zone_mod, cfg, want_id, frame):
        """一帧里找 C 对应的那个环"""
        try:
            res = zone_mod.detect(frame, cfg)
        except Exception as e:
            self.log("安置区识别异常: %s" % e)
            return None
        return zone_mod.pick(res, want_id)

    def on_zone_stop(self, request_id):
        """工位 5（板子 M5 = 安置区，任务 4）：找 C 号环 → 对中 → RSP YES + AIM OK

        环里那颗小球由板子 M5 自己拱开（它本来就有清障动作），
        所以这里只要"把哪只环告诉它" —— 通过对中实现，不需要坐标标定。
        """
        mod = self._zone_module()
        if mod is None:
            self.log("⚠ 找不到队友的安置区模块 pi_vision.zone"
                     "（--qr-path 指到 ~/projects/qr_zone）")
            self.link.send_judge(request_id, False)
            return
        zone_mod, cfg_mod = mod
        cfg = {"ZONE": getattr(cfg_mod, "ZONE", {})}

        want_id = self.zone_code or 0
        if not want_id:
            self.log("还没拿到安置区编号 C（先完成扫码）")
            self.link.send_judge(request_id, False)
            return

        zone = None
        for frame in self._frames(max(self.frames, 2)):
            zone = self._zone_ring(zone_mod, cfg, want_id, frame)
            if zone:
                break
        if not zone:
            self.log("安置区里没找到 %d 号环" % want_id)
            self.link.send_judge(request_id, False)
            self.state = "WAIT_STOP"
            return

        self.log("安置区 %d 号环 (%d,%d) r=%d %s"
                 % (want_id, zone["cx"], zone["cy"], zone["r"],
                    "环里有球" if zone.get("has_ball") else "空环"))
        self.link.send_judge(request_id, True)

        if self.mode != "servo":
            self.link.send_aim(request_id, True)
            self.state = "WAIT_DONE"
            return

        def find(f):
            z = self._zone_ring(zone_mod, cfg, want_id, f)
            return (z["cx"], z["cy"]) if z else None

        aimed = self.visual_center(finder=find)
        if not aimed:
            self.log("⚠ 安置区对中没收敛（仍回 AIM FAIL）")
        self.link.send_aim(request_id, aimed)
        self.state = "WAIT_DONE" if aimed else "WAIT_STOP"

    def _as_int(self, value, default=0):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    # ---------------- 扫码（二进制那一路）----------------
    def _qr_module(self):
        """找到**队友的**扫码模块 pi_vision.qr（任务 1 归她）

        搜索顺序：已经在 sys.path 里 → --qr-path / 默认 ~/projects/qr_zone
        """
        import importlib
        import os
        import sys

        def try_import():
            try:
                return importlib.import_module("pi_vision.qr")
            except Exception:
                return None

        mod = try_import()
        if mod is not None:
            return mod
        for p in self.qr_paths:
            p = os.path.expanduser(p)
            if os.path.isdir(p) and p not in sys.path:
                sys.path.insert(0, p)
                mod = try_import()
                if mod is not None:
                    return mod
        return None

    def _qr_frames(self, limit):
        """打开扫码相机，逐帧 yield（最多 limit 帧，用完一定释放）

        单独抽出来是为了测试能换成假帧，不用真相机。
        """
        import cv2

        try:
            from camera_conf import (QR_PROFILE, apply_profile, device_for,
                                     flip_frame)
        except Exception as e:
            self.log("相机模块不可用: %s" % e)
            return

        dev = self.qr_dev or device_for("qr")
        if dev is None:
            self.log("没插扫码相机（角色 qr）")
            return

        cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
        if not cap.isOpened():
            self.log("扫码相机打不开: %s" % dev)
            return
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        try:
            apply_profile(dev, QR_PROFILE, verbose=False)
        except Exception:
            pass
        try:
            for _ in range(40):                 # 等自动曝光/白平衡收敛
                cap.read()
            for _ in range(max(int(limit), 1)):
                ok, frame = cap.read()
                if not ok:
                    break
                yield flip_frame(frame)
        finally:
            cap.release()

    def scan_and_send(self):
        """板子发 S_SCAN 时调用：扫一次码 → 回 T_QR(a,b,c,conf)

        解码用**队友的** pi_vision.qr；相机和协议是我们这边的。
        """
        from colors import from_codes

        mod = self._qr_module()
        if mod is None:
            self.log("⚠ 找不到队友的扫码模块 pi_vision.qr"
                     "（--qr-path 指到 ~/projects/qr_zone）")
            return False

        reader = None
        if hasattr(mod, "Reader"):
            reader = mod.Reader(budget_ms=self.qr_ms,
                                votes=self.qr_votes, window=5)

        code = detail = None
        info = {}
        for frame in self._qr_frames(self.qr_tries):
            if reader is not None:
                code, detail, info = reader.read(frame)
            else:                                # 老版本只有 decode()
                code = mod.decode(frame, self.qr_ms)
                detail = mod.Voter.parse(code) if code else None
            if code and detail:
                break

        if not code or not detail:
            stage = info.get("stage") if isinstance(info, dict) else "?"
            self.log("没扫到二维码（%s）" % stage)
            return False

        a, b, c = (int(detail[0]), int(detail[1]), int(detail[2]))
        cols = from_codes(a, b, c)
        if cols is None:
            self.log("二维码编号越界: %s" % (detail,))
            return False
        ball, frustum, zone = cols

        # 板子这帧没有 ACK，连发两次降低丢帧概率（第二次到达时已被忽略）
        self.link.send_qr(a, b, c, 100)
        time.sleep(0.03)
        self.link.send_qr(a, b, c, 100)

        self.task_colors = {"ball": ball, "frustum": frustum}
        self.palette = [ball, frustum, zone]
        self.zone_code = c
        self.target_word = ball
        self.log("扫码结果：排爆物=%d(%s) 救援目标=%d(%s) 安置区=%d(%s)"
                 % (a, ball, b, frustum, c, zone))
        return True
    def _on_qr_state(self, state, arg):
        """二进制 T_STATE 回调（板子：要到扫码任务了 / 开始扫码）"""
        from serial_link import S_AT_TASK, S_SCAN
        if state == S_SCAN:
            self.log("板子要求扫码（T_STATE S_SCAN）")
            self.scan_and_send()
        elif state == S_AT_TASK:
            self.log("板子到了扫码任务（T_STATE S_AT_TASK, arg=%d）" % arg)

    def run(self, duration=None):
        t0 = time.time()
        # 二进制那一路（扫码）挂到链路层的回调上
        self.link.on_state = self._on_qr_state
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

    # 假识别器：永远看到一颗红球（目标色就是红）
    seq = {"n": 0}

    def fake_detect(frame):
        seq["n"] += 1
        return {"items": [{"color": "red", "kind": "ball", "shape": "B",
                           "cx": 640, "cy": 360, "r": 40, "area": 5000,
                           "conf": 3}],
                "bucket": None}

    ctrl = PiController(pi, CameraStub(), fake_detect, target=("R", "B"))
    ctrl.task_colors = {"ball": "red", "frustum": "darkblue"}
    ctrl.mode = "judge"          # 演示里没有真画面，跳过对中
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
    mcu.stop_disc(7, 3, 1)      # 请求号 7、任务点 3、球位 1
    pump(0.6)
    mcu.done("OK")
    pump()
    mcu.stop_disc(8, 3, 2)      # 任务点 3、球位 2
    pump(0.6)

    ctrl.log("=== 场景结束 ===")
    ctrl.log("成功 %d 次，失败 %d 次" % (ctrl.task_done, ctrl.task_fail))
    mcu.stop()

    assert ctrl.ready, "握手应当成功"
    assert ctrl.task_done == 1, "期望成功 1 次"
    assert ctrl.task_fail == 0, "期望失败 0 次"
    assert mcu.results, "应当发过 RSP"
    assert mcu.results[0].get("answer") == "YES", "红球对红目标应当回 YES"
    print("\n演示通过 ✅（RSP %d 条，最后一条=%s）"
          % (len(mcu.results), mcu.results[-1].get("answer")))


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
    ap.add_argument("--qr-path", default=None,
                    help="队友 pi_vision 的目录（默认 ~/projects/qr_zone）")
    ap.add_argument("--qr-dev", default=None, help="扫码相机（默认按 qr 角色取）")
    ap.add_argument("--qr-votes", type=int, default=2,
                    help="扫码投票票数（默认 2 帧一致）")
    ap.add_argument("--palette", default=None,
                    help="本局颜色字母，逗号分隔（如 R,D,B）；"
                         "扫码成功后会自动设置，这里只是手动兜底")
    ap.add_argument("--mode", default="servo", choices=["servo", "judge"],
                    help="servo=先对中再回 YES（默认）/ judge=只回 YES/NO")
    ap.add_argument("--arm-speed", type=int, default=30, help="云台转动速度")
    ap.add_argument("--arm-sign", type=int, default=1, choices=[1, -1],
                    help="云台方向：目标在右时速度取正还是负")
    ap.add_argument("--coarse-ms", type=int, default=0,
                    help="第一次粗转毫秒数（填 9000 就是先转 9 秒）")
    ap.add_argument("--fine-ms", type=int, default=120,
                    help="单次微调最长毫秒数（越小越稳但步数多）")
    ap.add_argument("--ms-per-px", type=float, default=1.2,
                    help="标定：横向 1 像素 ≈ 多少 ms 转动")
    ap.add_argument("--tol-px", type=int, default=20, help="居中容差（像素）")
    ap.add_argument("--align-steps", type=int, default=10, help="最多微调几步")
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
    ctrl.mode = args.mode
    if args.qr_path:
        ctrl.qr_paths = [args.qr_path]
    ctrl.qr_dev = args.qr_dev
    ctrl.qr_votes = args.qr_votes
    ctrl.arm_speed = args.arm_speed
    ctrl.arm_sign = args.arm_sign
    ctrl.coarse_ms = args.coarse_ms
    ctrl.fine_ms = args.fine_ms
    ctrl.ms_per_px = args.ms_per_px
    ctrl.tol_px = args.tol_px
    ctrl.align_steps = args.align_steps
    if task_colors.get("ball"):
        ctrl.target_word = task_colors["ball"]
    print("主控启动（V1 协议：扫码二进制 + 识别 YES/NO）")
    print("目标 %s/%s，色板 %s，租约 %s"
          % (args.target, args.shape, ctrl.palette or "等扫码",
             "开" if lease else "关"))

    ctrl.run()


if __name__ == "__main__":
    main()
