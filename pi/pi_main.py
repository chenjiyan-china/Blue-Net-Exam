#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""树莓派端主控：串口状态机 + 视觉决策

一句话：**板子负责"走"和"动"，树莓派负责"看"和"判断"**。
两边通过一根 115200 的串口对话，本文件就是树莓派这一侧的全部逻辑。

怎么跑
======
    真机：  python pi_main.py /dev/ttyUSB0 --lease
    仿真：  python pi_main.py --demo        （不需要相机、不需要板子）

四个任务 / 三种工位号
=====================
    任务 1  扫码      板子发二进制 T_STATE(S_SCAN) → Pi 回 T_QR(a,b,c,conf)
    任务 2  排爆球    工位 3：STOP → 判色 → RSP YES/NO → 对中(ARM) → AIM OK
    任务 3  圆台      工位 4：先 q=0 只对中、停稳后 q=1 再判色
    任务 4  安置区    工位 5：按二维码第三位 C 找到对应的黑环 → 对中 → AIM OK

    ⚠️ 工位号是**板子代码里的锚点编号**（M3/M4/M5），不是"第几个任务"。

一次"识别"的完整往返（以排爆球为例）
====================================
    板 → Pi   $STOP,11,7,3,1*2D     "停稳了，第 1 个球位，眼前这个是不是目标？"
    Pi → 板   $ACK,50,11*4C          确认收到（链路层自动做的）
    Pi → 板   $RSP,51,7,YES*01       ① 识别结果：是目标（**还别夹**）
    Pi → 板   $ARM,52,Y,30,120*30    ② 对中：转一小步
    板 → Pi   $DONE,53,OK*02         转完了
    Pi → 板   $AIM,57,7,OK*58        ③ 对中结果：可以夹了
    板 → Pi   $DONE,13,OK*06         夹取 + 放桶完成

    · RSP = "是不是目标"     AIM = "对没对准"     —— 两个概念分开（v1.6 起）
    · 不是目标时只回 RSP NO：不发 ARM、不发 AIM，板子去下一个位置

本文件里的结构
==============
    CameraStub        占位相机，只有 --demo 用
    vision_detect     真实识别入口（转调 vision.detect_scene）
    PiController      核心：串口状态机 + 所有识别/对中决策
    demo()            用假的板子（sim/stm32_sim.py）跑一遍完整流程
    load_task()       读任务 1 写出来的 task.json（颜色备份）
    main()            命令行入口

想改什么去哪找
==============
    判颜色 / 阈值      → ball_color.py（小球）、detect_scene_v3.py（圆台）
    对中收敛参数        → PiController 的 arm_speed / ms_per_px / tol_px
    串口帧格式          → serial_link.py
    工位 5（安置区）    → _zone_module() / on_zone_stop()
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
    """占位相机：只有 ``--demo`` 用，返回假帧字符串，避免 demo 依赖真相机。"""
    """占位相机（只有 --demo 用）"""

    def __init__(self):
        self.n = 0

    def grab(self):
        """取一帧假画面（demo 用）。"""
        self.n += 1
        return "frame%d" % self.n


def vision_detect(frame, palette=None, want=None, with_bucket=False,
                  min_area=300):
    """真实识别：一帧 → {"items": [...], "bucket": {...}}

    ⚠ with_bucket 必须一路透传到 detect_scene —— 之前漏了这个参数，
      导致桶口对中**从来没真正检测过桶**（永远返回 None）。
    """
    from vision import detect_scene
    return detect_scene(frame, palette=palette, want=want,
                        with_bucket=with_bucket, min_area=min_area)


# ---------------- 主控 ----------------
class PiController:
    """主控：把"串口消息"翻译成"拍照 + 判断 + 让机械臂转一下"

    它是整个树莓派程序的大脑，一个实例对应一辆车。所有可调参数都在
    ``__init__`` 里，含义见下表（改这里就够了，不用翻别处）。

    ===================  ===========================================  ============
    属性                  含义                                          默认
    ===================  ===========================================  ============
    link                 SerialLink 实例（串口收发）                   —
    camera               取帧对象（真机是租约，demo 是 CameraStub）      —
    detect               识别函数 frame → scene；默认 vision_detect    —
    target               兜底目标色/形状（task.json 没读到时用）        ("R","F")
    task_colors          二维码给的 {"ball": A, "frustum": B}          {}
    zone_code            二维码第三位 C（安置区 1/2/3）                 0
    frames               一次 STOP 拍几帧投票                          3
    qr_paths             队友 pi_vision 的搜索目录                     ~/projects/qr_zone
    mode                 servo=先对中再回 AIM / judge=只回 YES-NO      "servo"
    arm_speed            云台转动速度（板子 Servo 单位，-100~100）     30
    arm_sign             方向修正：接线反了就填 -1                     +1
    coarse_ms            第一次粗转毫秒（0=不做，交给板子先转）        0
    fine_ms              单次微调最长毫秒（越小越稳、步数越多）          120
    ms_per_px            标定值：横向 1 像素 ≈ 转多少毫秒              1.2
    tol_px               居中容差（±像素以内算对准）                   20
    align_steps          最多微调几步（防死循环）                      10
    ===================  ===========================================  ============

    典型用法::

        link = SerialLink(SerialTransport("/dev/ttyUSB0", 115200))
        ctrl = PiController(link, lease=my_lease)
        ctrl.run()          # 一直跑，直到 Ctrl+C
    """

    def __init__(self, link, camera=None, detect=None, target=("R", "F"),
                 verbose=True, lease=None, palette=None,
                 ):
        self.link = link
        # 二进制那一路（扫码）挂到链路层：不管怎么启动，扫码回调都在
        try:
            self.link.on_state = self._on_qr_state
        except Exception:
            pass
        self.camera = camera          # 占位相机（只有 --demo 用）；真机为 None
        self.lease = lease
        self.cam_dev = None           # 颜色相机的设备节点（main 里填）
        self.cam_profile = "color"    # 相机档位（main 里按 --profile 填）
        self._direct_cap = None       # 租约不可用时直连的 VideoCapture 缓存
        self._lease_fail = 0          # 租约连续失败次数
        self._lease_off = False       # 放弃了租约，之后一直直连
        self._warned_no_frame = False
        # 对中失败时怎么办：fail=回 AIM FAIL（板子会停任务），ok=仍然让它夹
        self.aim_fallback_ok = True
        # M4 判色"保护时间"：颜色刚对上先别急着说 YES，
        # 等一小会儿再看一眼，确认不是"马上要转走"的那一瞬
        # 保护时间只用来排除"已经转起来了"，不是用来"等它稳"——
        # 转盘总共只停 5 秒，保护时间越长，板子能夹的时间越少
        self.judge_settle = 0.15       # 秒（0 = 不保护）
        self.judge_frames = 3          # 判色看几帧（多帧一致才算数）
        self.judge_votes = 0           # 需要几帧是目标色（0 = 全部）
        self.judge_same_px = 60        # 这几帧里"目标色"的位置最多差多少像素
        self.judge_move_px = 60        # 这段时间里目标挪超过这么多像素就认为要转了
        # 桶口找不到时左右摆动搜索（0 = 不搜，直接回 FAIL）
        self.votes_needed = 1         # 判色需要几帧命中（1=有一帧就算）
        self.min_area = 300           # 检测最小面积（像素）
        self.bucket_sweep_ms = 250
        self.bucket_sweep_rounds = 2
        # 对中途中"看不到目标"时往哪个方向找：
        #   left  先往左转（现场：目标基本都在夹爪左侧）
        #   right 先往右转
        #   both  左右交替（老行为）
        # M4 只对中一次：第一次 M4_TARGET 时把云台对准转盘，
        # 之后转盘转来的新圆台**不再跟着转**（不然一直在追，永远没时间夹）
        self.m4_center_once = True
        # 转盘在转的时候**不要追**：追就会追到旁边那个圆台
        # 判"转盘在转"的阈值：像素/秒（不是像素/帧，帧间隔不稳定）
        # 现场视频实测：转速约 17.7°/s，圆台直径约 230px（派视角），
        # 折算线速度约 150~200 px/s —— 阈值取 80，正常情况下留足余量
        self.m4_spin_px_s = 60.0
        self.m4_spin_gap = 0.06       # 两次采样间隔（秒）
        self.m4_spin_samples = 4      # 采样几帧
        self.m4_skip_spin = True      # 在转就跳过对中（等它停）
        # 判色阶段**不能**发 ARM（板子那一段 AimAllowed()=0，不接微调），
        # 所以只能在 TARGET 阶段等它停：最多等这么多秒
        self.m4_wait_stop = 1.5
        # 桶口找不到也让它放：ok = 回 AIM OK（盲放，默认），fail = 老行为
        self.bucket_fallback_ok = True
        # 板子到任务点会一直发 STOP：同 (station, idx) 在这个窗口内只识别一次，
        # 后续的重复帧直接用上次结果重发（防止每次重发都重新开始任务）
        self.stop_repeat_s = 2.0
        self._last_answer = {"station": None, "idx": None, "req": None,
                             "rsp": None, "aim": None, "t": 0.0}
        # M4 第几次"识别成功"才真的让板子夹（1=第一次就夹，默认）
        # 2 = 跳过第一轮，等目标转走一圈后再夹
        self.m4_search = True          # 没看到圆台时左右摆一摆找
        self.m4_grab_on = 1
        self.m4_success_count = 0     # 本次 M4 已识别成功几次
        self.m4_skip_silence = 0.0    # 跳过后静默多少秒（期间一概回 NO）
        self.m4_skip_until = 0.0
        self.m4_centered = False
        self.search_dir = "left"
        self.search_step_ms = 250     # 每找一下转多少毫秒
        self.search_steps = 3         # 连找几下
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
        # 安置区兜底：第几次还没认出来就强行让板子继续（撞开+放置）
        # 不然车停在最后一个环前，板子直接报失败回起点
        self.zone_force_try = 3
        self.qr_ms = 800         # 单帧解码预算
        self.qr_tries = 80       # 最多试几帧（还有时间窗口兜底）
        self.qr_seconds = 25     # 扫码最多等多少秒（板子那边是不超时的）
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
        # 画面里有多个候选时怎么挑（M3 常见：前面一个、边上还有一个）
        #   center  优先"离夹爪竖直线近 + 面积大"（默认，推荐）
        #   largest 只挑面积最大的
        #   any     谁大算谁（老行为）
        self.pick_mode = "center"
        # 只在夹爪竖直线 ± 这个比例（相对半宽）内找。
        # 0.35 = 中间 35% 的半边 —— 等于"把两边裁掉"，但不丢视野
        self.pick_band = 0.35
        # 圆台（M4 转盘）用另一套：转盘在转，远端圆台会从画面中间飘过，
        # 按"靠中"挑会挑错；而透视下**面积大 = 离得近**，所以挑最大的。
        # lowest = 挑画面最下方的（相机俯视转盘时，越近越靠下）
        self.frustum_pick_mode = "lowest"
        # 判色时只看"夹爪竖直线 ±judge_band×半宽"内的圆台；
        # 画面边缘的圆台**不参与判定**（现场：边缘那颗一出现就被判 YES）
        self.judge_band = 0.55
        # 判色还要求"够近"：
        #   面积 >= judge_min_area（默认 40000，太小=还在边缘/太远）
        #   纵向位置 >= judge_min_cy × 画面高（俯视时近的在下半部）
        # 两个都给 0 就关掉
        self.judge_min_area = 0        # 0 = 不按面积卡（现场按需设，如 40000）
        self.judge_min_cy = 0.50
        # 判色时认定的那颗（cx, cy, 时间）；对中时优先找它，
        # 免得"判的是中间这颗、对的却是边上那颗"
        self._last_pick = None
        self.track_px = 200        # 对中时允许离"判色那颗"多远（像素）
        self.track_seconds = 6.0   # 超过这么久就不认旧记录了
        # 对中目标 x = 画面中心 + 这个偏移。
        # 相机和夹爪不在同一根竖直线上时，光把球对到画面正中，
        # 夹爪下去就会偏，甚至顶到球 —— 用这个偏移把目标挪到夹爪的正下方。
        self.aim_offset_px = -38
        # ⚠ 这个值会被 --tol-px 覆盖（main 里有 ctrl.tol_px = args.tol_px）
        #   要改默认值，请改 argparse 那行；否则改了这里不会生效
        self.tol_px = 20         # 居中容差
        self.align_steps = 20    # 最多微调几步

        self.verbose = verbose
        self.state = "IDLE"
        self.task_done = 0
        self.task_fail = 0
        self.ready = False

    def log(self, *a):
        """打一条带 [Pi] 前缀的日志（verbose=False 时静默）。

        前面加时间戳：现场排查时要能分清哪行是刚才的，
        以前没有时间，日志看起来全是重复。
        """
        if self.verbose:
            print("[%s] [Pi]" % time.strftime("%H:%M:%S"), *a, flush=True)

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
        """主循环的一拍：收帧 → 交给 on_message 处理 → 短暂休眠。
        
        板子发来的每条消息都会在这里被分派；二进制帧走 on_state 回调。"""
        # 串口掉线（USB 松动 / 供电跌落）时：重连，别在这里死掉
        if getattr(self.link, "link_down", False):
            if not getattr(self, "_reconnecting", False):
                self._reconnecting = True
                self.log("⚠ 串口断开：%s —— 尝试重连"
                         % getattr(self.link, "link_error", ""))
                ok = self.link.try_reopen(wait=3.0)
                self._reconnecting = False
                if ok:
                    self.log("串口已重连（第 %d 次）"
                             % getattr(self.link, "reopen_count", 0))
                    self.state = "WAIT_STOP"
                else:
                    self.log("⚠ 串口重连失败：%s（2 秒后再试）"
                             % getattr(self.link, "link_error", ""))
                    time.sleep(2.0)
                    return

        for m in self.link.poll():
            # ACK 已经在链路层回过了（poll 里统一处理），这里只管业务
            try:
                self.on_message(m)
            except Exception as e:
                # 关键：**任何一条消息处理失败都不许让进程退出**
                # （2026-12-05 现场：队友 zone.py 里一个 NameError 直接把
                #   pi_main 干掉，systemd 重启，任务从中间断掉）
                import traceback
                self.log("⚠ 处理 %s 时异常：%s: %s"
                         % (m.type, type(e).__name__, e))
                traceback.print_exc()
                self.state = "WAIT_STOP"
        self.link.heartbeat()
        time.sleep(timeout)

    def on_message(self, m):
        """消息分派：PREP 预热相机、STOP 做识别、DONE 记账、HELLO 应答。
        
        注意：ACK 已经在链路层自动回过了，这里只管业务。"""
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

    def _check_camera_error(self):
        """相机打不开时，只提示一次，别每帧都刷屏。"""
        lease = getattr(self, "lease", None)
        if lease is None:
            return
        err = getattr(lease, "last_error", None)
        if err and err != getattr(self, "_cam_err_logged", None):
            self._cam_err_logged = err
            self.log("⚠ 相机有问题：%s" % err)

    def _grab(self):
        self._check_camera_error()
        """取一帧：租约热流 → 直连相机 → None

        返回 None 表示**真的没有画面**（相机没插 / 被占 / 打开失败），
        调用方必须能接受 None，不能把 None 丢给 cv2。
        """
        if self.lease is not None and not self._lease_off:
            h = self.lease.acquire(wait_s=1.5)
            if h is not None:
                self._lease_fail = 0
                ok, frame = h.read()
                h.release()
                if ok and frame is not None:
                    return frame
                self.log("相机租约：读到空帧")
            else:
                # 关键：直连一旦拿住设备，租约就永远抢不到 —— 每次还白等 1.5 秒，
                # 对中时会让相邻两帧差 1.6 秒，目标早跑了。所以失败两次就放弃它。
                self._lease_fail += 1
                if self._lease_fail >= 2:
                    self._lease_off = True
                    self.log("相机租约一直拿不到（%s），之后全部直连"
                             % getattr(self.lease, "dev", "?"))
                else:
                    self.log("相机租约没就绪（%s），这次直连"
                             % getattr(self.lease, "dev", "?"))
        if self.camera is not None:       # --demo 的占位相机
            return self.camera.grab()
        return self._direct_grab()

    def _direct_grab(self):
        """直连颜色相机（只在租约不可用时用，打开一次就缓存）"""
        import cv2

        if self._direct_cap is None:
            try:
                from camera_conf import device_for
            except Exception as e:
                self.log("⚠ 找不到 camera_conf: %s" % e)
                return None
            dev = self.cam_dev or device_for("color")
            if dev is None:
                self.log("⚠ 没有颜色相机：cameras.json 里 color 没绑，"
                         "跑 cam_devices.py --map")
                return None
            cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
            if not cap.isOpened():
                self.log("⚠ 颜色相机打不开: %s（没插 / 被别的程序占着）" % dev)
                return None
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            # 套同一个档位：租约开相机时会 apply_profile，直连也必须做，
            # 否则曝光/饱和度不同，颜色阈值全得重调（之前 0/3 帧匹配就是这个）
            try:
                from camera_conf import PROFILES, apply_profile
                preset = PROFILES.get(self.cam_profile) or PROFILES["color"]
                apply_profile(dev, preset, verbose=False)
            except Exception as e:
                self.log("设置相机档位失败（不影响对中）: %s" % e)
            for _ in range(20):           # 丢几帧等曝光收敛
                cap.read()
            self._direct_cap = (cap, dev)
            self.log("已直连颜色相机: %s（档位 %s）" % (dev, self.cam_profile))

        cap, dev = self._direct_cap
        ok, frame = cap.read()
        if not ok or frame is None:
            self.log("⚠ 颜色相机读帧失败: %s" % dev)
            return None
        try:
            from camera_conf import flip_frame
            return flip_frame(frame)
        except Exception:
            return frame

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
            # 没有画面（相机没就绪）时按「什么都没看到」处理，绝不能丢给 cv2
            if frame is None or not hasattr(frame, "shape"):
                if not self._warned_no_frame:
                    self.log("⚠ 取不到画面（相机没开？），这次按「没看到目标」算")
                    self._warned_no_frame = True
                return {"items": [], "bucket": None}
            self._warned_no_frame = False
            return self.detect(frame, palette=self.palette,
                               want=want or self.target_kind,
                               min_area=self.min_area)
        # 注入的假识别（测试 / --demo）：不碰 cv2，原样丢进去
        return self.detect(frame)

    def _send_rsp(self, request_id, ok):
        """回 RSP，并记下"这个 req 我们答了什么"（重复 STOP 时直接重发）"""
        self.link.send_judge(request_id, ok)
        try:
            self._last_answer["req"] = request_id
            self._last_answer["rsp"] = bool(ok)
            self._last_answer["t"] = time.time()
        except Exception:
            pass

    def _send_aim(self, request_id, ok):
        """回 AIM，并记账"""
        self.link.send_aim(request_id, ok)
        try:
            self._last_answer["req"] = request_id
            self._last_answer["aim"] = bool(ok)
            self._last_answer["t"] = time.time()
        except Exception:
            pass

    def _stop_is_repeat(self, station, obj_index):
        """这条 STOP 是不是"同一工位同一位置刚答过"的重复帧？

        板子现在到任务点会**一直发 STOP**（怕丢包）。我们要：
            · 只识别一次，别每次都重新开始任务
            · 但也不能装死：万一上一条 RSP/AIM 丢了，重发一份就行

        判定：同 (station, idx) 且距离上次回答 < stop_repeat_s 秒 -> 重复。
        M5 停三次虽然都是 (5,0)，但中间要开车，间隔远大于这个窗口，不受影响。
        """
        a = getattr(self, "_last_answer", None)
        if not a:
            return False
        if a.get("station") != station or a.get("idx") != obj_index:
            return False
        win = float(getattr(self, "stop_repeat_s", 2.0))
        if win <= 0:              # 0 = 关掉去重（老行为：每帧都重新识别）
            return False
        return (time.time() - a.get("t", 0.0)) <= win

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
        # ---- 重复 STOP：只重发上一次的结果，绝不再跑一遍识别 ----
        if self._stop_is_repeat(station, obj_index):
            a = self._last_answer
            self.log("重复 STOP（req=%s，和上一次同工位同位置 %.1f 秒前刚答过）"
                     "-> 直接重发结果，不重新识别"
                     % (request_id, time.time() - a.get("t", 0.0)))
            if a.get("rsp") is not None:
                self.link.send_judge(request_id, a["rsp"])
            if a.get("aim") is not None:
                self.link.send_aim(request_id, a["aim"])
            a["req"] = request_id
            a["t"] = time.time()
            self.state = "WAIT_DONE"
            return

        self._last_answer = {"station": station, "idx": obj_index,
                             "req": request_id, "rsp": None, "aim": None,
                             "t": time.time()}
        self.state = "DETECT"
        # 新的 STOP = 新的问题，旧的"判色那颗"作废
        self._last_pick = None
        # station 用的是**板子的锚点编号**（M3/M4/M5），不是"第几个任务"：
        #   3 = M3 排爆球（任务2）   4 = M4 圆台（任务3）   5 = M5 安置区（任务4）
        if station == 5:
            self.on_zone_stop(request_id, obj_index)
            return
        if station == 4:
            # M4 转盘会转，分两段：idx=0 先对中最新的圆台（不判色）
            #                      idx=1 转盘停了再判颜色
            self.on_m4_stop(request_id, phase=obj_index)
            return
        # 走到别的工位 -> 下次再来 M4 重新对中一次，识别计数也清零
        self.m4_centered = False
        self.m4_success_count = 0
        self.m4_skip_until = 0.0
        if station == 3 and obj_index == 0:
            # M3 的"桶口"：夹着球去放的时候，只要把桶口转到正中，不判颜色
            # （板子这一段不消费 RSP，只等 ARM/DONE/AIM）
            self.on_bucket_stop(request_id)
            return

        kind = "ball"
        want = self.task_colors.get(kind) or self.target_word

        matched = self._match(kind, want, station)
        self._send_rsp(request_id, matched)

        if not matched:
            self.state = "WAIT_STOP"
            return

        if self.mode == "servo":
            self.log("任务点 %d：确认是目标，开始对中" % station)
            aimed = self.visual_center(kind, want)
            if not aimed:
                self.log("⚠ 对中没收敛到 ±%dpx，回 AIM FAIL（目标确实是匹配的）"
                         % self.tol_px)
            self._finish_aim(request_id, aimed)
        else:
            # judge 模式：不做对中，直接告诉板子"可以夹"
            self._finish_aim(request_id, True)

    # ---------------- M3 桶口（放球时对中，不判色）----------------
    def _bucket_of(self, frame):
        """画面里的排爆桶（黑色圆筒），没有返回 None

        真识别要显式开 with_bucket（默认关，抓球时画面里根本没有桶）；
        测试里的假识别直接把 bucket 放进结果里。
        """
        try:
            if self._real_detect:
                sc = self.detect(frame, palette=self.palette, want="ball",
                                 with_bucket=True, min_area=self.min_area)
            else:
                sc = self.detect(frame)
        except TypeError:                 # 老版本 detect 不认 with_bucket
            try:
                sc = self.detect(frame)
            except Exception as e:
                self.log("桶检测异常: %s" % e)
                return None
        except Exception as e:
            self.log("桶检测异常: %s" % e)
            return None
        return (sc or {}).get("bucket")

    def _finder_bucket(self, frame):
        """给对中循环用：返回桶口中心"""
        b = self._bucket_of(frame)
        return (b["cx"], b["cy"]) if b else None

    def _bucket_diag(self, frame):
        """桶没找到时，把"看到几个黑块、多大"打出来，方便判断该调哪个阈值"""
        if frame is None or not self._real_detect:
            return
        try:
            from bucket import detect_bucket
            cands = detect_bucket(frame, min_area=self.min_area)
        except TypeError:
            try:
                cands = detect_bucket(frame)
            except Exception as e:
                self.log("桶检测异常: %s" % e)
                return
        except Exception as e:
            self.log("桶检测异常: %s" % e)
            return

        if not cands:
            self.log("桶诊断：0 个黑色候选 —— 画面里没有够黑的圆筒"
                     "（阈值 DARK_V<=75、面积>=%d）" % self.min_area)
            return
        best = max(cands, key=lambda c: c.get("area", 0))
        self.log("桶诊断：%d 个候选，最大 面积=%d 圆形度=%.2f —— 被闸门挡了？"
                 % (len(cands), best.get("area", 0), best.get("circ", 0.0)))

    def _sweep_steps(self):
        """生成找目标的步（有符号毫秒），最后一步把云台带回原位（净位移 0）

        方向约定：**负速度 = 左转**（目标在左就往左转去找它）
        """
        a = int(self.search_step_ms)
        n = max(int(self.search_steps), 1)
        if a <= 0:
            return []
        if self.search_dir == "left":
            return [-a] * n + [a * n]
        if self.search_dir == "right":
            return [a] * n + [-a * n]
        out = []
        for _ in range(max(int(self.bucket_sweep_rounds), 1)):
            out += [a, -2 * a, 2 * a, -a]
        return out

    def _look_around(self, finder, label="搜索", steps=None):
        """左右摆动找目标：+a / -2a / +2a / -a 一轮，最后回到原位

        这样即使一直没找到，云台也回到出发点，不会越找越偏。
        找到就立刻返回 True（此时目标在画面里，接着交给 visual_center 对中）。
        """
        seq = list(steps) if steps is not None else self._sweep_steps()
        if not seq:
            return False

        for i, signed_ms in enumerate(seq, 1):
            ms = abs(int(signed_ms))
            k = 1 if signed_ms > 0 else -1
            if ms == 0:
                continue
            ok, _ = self.link.send_arm("Y", k * abs(self.arm_speed), ms)
            if not ok:
                self.log("%s：摆动时 ARM 没 ACK" % label)
                return False
            self._wait_move(ms, True)
            time.sleep(0.06)
            for _ in range(2):             # 丢掉摆动中的旧帧
                self._grab()

            frame = self._grab()
            if frame is None:
                continue
            if finder(frame):
                self.log("%s：第 %d 下（%+d ms，%s）看到了目标"
                         % (label, i, k * ms, "右转" if k > 0 else "左转"))
                return True
        self.log("%s：左右都摆过了，还是没看到" % label)
        return False

    def on_bucket_stop(self, request_id):
        """桶口对中：把排爆桶转到画面正中，好把球放进去

        和找球不一样：
          · **不判颜色** —— 桶是黑的，不存在"是不是目标色"这回事
          · **不发 RSP** —— 板子这一段只等 ARM/DONE/AIM，发了也会被忽略
          · 找不到桶就回 AIM FAIL，让板子自己重试
        """
        bucket = None
        for frame in self._frames(max(self.frames, 2)):
            bucket = self._bucket_of(frame)
            if bucket:
                break

        if not bucket:
            self._bucket_diag(self._grab())

        if bucket:
            self.log("桶口对中：桶在 (%d,%d) r=%d conf=%s"
                     % (bucket["cx"], bucket["cy"], bucket["r"],
                        bucket.get("conf", "?")))
        else:
            # 没看到桶：先左右摆一摆找（摆动是 +a/-2a/+2a/-a，走完回原位）
            self.log("桶口对中：画面里没看到桶，左右摆一摆找找")
            _a = int(self.bucket_sweep_ms)
            _pat = []
            for _ in range(max(int(self.bucket_sweep_rounds), 1)):
                _pat += [_a, -2 * _a, 2 * _a, -_a]
            if self._look_around(self._finder_bucket, "找桶", steps=_pat):
                frame = self._grab()
                bucket = self._bucket_of(frame) if frame is not None else None
                if bucket:
                    self.log("桶口对中：摆动后桶在 (%d,%d) r=%d"
                             % (bucket["cx"], bucket["cy"], bucket["r"]))
                else:
                    self.log("桶口对中：摆动时看到过，直接进对中循环")
            else:
                if self.bucket_fallback_ok:
                    # 找不到桶也别让整车停在这儿：告诉板子"可以放"，
                    # 由它走固定的放置动作（盲放）。位置靠车自己停得准不准。
                    self.log("桶口对中：摆动也没找到 -> 按 --bucket-fallback ok "
                             "仍然回 AIM OK（盲放）")
                    self._send_aim(request_id, True)
                    self.state = "WAIT_DONE"
                    return
                self.log("桶口对中：摆动也没找到 -> AIM FAIL（--bucket-fallback fail）")
                self._send_aim(request_id, False)
                self.state = "WAIT_STOP"
                return
        if self.mode == "servo":
            ok = self.visual_center(finder=self._finder_bucket)
            if not ok and self.bucket_fallback_ok:
                self.log("桶口对中没收敛 -> 按 --bucket-fallback ok 仍然回 AIM OK")
                ok = True
        else:
            ok = True
        self._finish_aim(request_id, ok)

    # ---------------- M4 转盘（两段式）----------------
    def _pick(self, items, width, mode=None):
        """多个候选时挑"该夹的那一个"

        规则（pick_mode=center，默认）：
            1. 先只看"夹爪竖直线附近"的带子（pick_band × 半宽）；
               带子里没有才放开看全画面
            2. 带子里按 面积 × 离中线越近加分 打分，取最高

        为什么不"只看面积最大"：边上那个球可能更大更近，
        但夹爪够不到 —— 夹爪只能夹正前方那个。
        """
        if not items:
            return None
        mode = mode or getattr(self, "pick_mode", "center")
        if mode == "any":
            return max(items, key=lambda t: t["area"])

        # lowest：挑画面里最靠下的（相机俯视转盘时，越近的越靠下）
        if mode == "lowest":
            return max(items, key=lambda t: (t["cy"], t["area"]))

        # largest：**不看位置**，直接挑面积最大的（M4 转盘用）
        # 转盘在转，远端圆台会从画面中间飘过，按位置挑必被骗
        if mode == "largest":
            return max(items, key=lambda t: t["area"])

        tx = width / 2.0 + getattr(self, "aim_offset_px", 0)
        half = max(width / 2.0, 1.0)
        band = abs(float(getattr(self, "pick_band", 0.35))) * half
        cand = [it for it in items if abs(it["cx"] - tx) <= band]
        if not cand:
            cand = list(items)

        def score(it):
            # 靠中权重给得比较重（0.9）：夹爪只能横向动，
            # 画面边缘的东西就算更大也够不到
            off = min(abs(it["cx"] - tx) / half, 1.0)
            return it["area"] * (1.0 - 0.9 * off)

        return max(cand, key=score)

    def _nearest_frustum(self, frame, band=None, min_area=0, min_cy=0.0):
        """画面里"眼前那个"圆台，不判颜色

        band = None  -> 全画面挑（对中用）：按 frustum_pick_mode（默认 lowest）
        band = 0.55  -> 只在夹爪竖直线 ±0.55×半宽内挑（判色用）：
                        画面边缘的圆台直接不算，返回 None
        """
        try:
            sc = self._detect_scene(frame, want="frustum")
        except Exception as e:
            self.log("圆台识别异常: %s" % e)
            return None
        items = [it for it in sc.get("items") or [] if it["kind"] == "frustum"]
        if not items:
            return None
        width = frame.shape[1] if hasattr(frame, "shape") else 640
        if band:
            tx = width / 2.0 + getattr(self, "aim_offset_px", 0)
            lim = abs(float(band)) * width / 2.0
            inside = [it for it in items if abs(it["cx"] - tx) <= lim]
            if not inside:
                self.log("（%d 个圆台都在边缘，不在 ±%.0fpx 内）"
                         % (len(items), lim))
                return None
            items = inside

        if min_area or min_cy:
            h = frame.shape[0] if hasattr(frame, "shape") else 480
            cy_min = float(min_cy) * h
            near = []
            for it in items:
                if min_area and it["area"] < min_area:
                    continue
                if cy_min and it["cy"] < cy_min:
                    continue
                near.append(it)
            if not near:
                self.log("（%d 个圆台都太远：面积 %s，y %s —— 要求面积>=%d、"
                         "y>=%.0f）"
                         % (len(items),
                            "/".join(str(x["area"]) for x in items),
                            "/".join(str(x["cy"]) for x in items),
                            min_area, cy_min))
                return None
            items = near
        return self._pick(items, width,
                          mode=getattr(self, "frustum_pick_mode", "lowest"))

    def _m4_is_spinning(self, samples=None):
        """看圆台是不是自己一直在跑（= 转盘在转）

        做法：连拍几帧（**我们不动**），量最近圆台的 cx 漂移**速度**。

        为什么用 px/秒而不是 px/帧：抓帧间隔不稳定（租约取最新帧只要几毫秒，
        直连要 30~60 ms），按"每帧多少像素"判会时灵时不灵。按时间归一化以后，
        阈值和帧率无关。

        判定：至少 2 段位移的方向一致，且平均速率 >= m4_spin_px_s。

        返回 (是否在转, 速率 px/秒，带符号)
        """
        samples = int(samples or self.m4_spin_samples or 4)
        pts = []
        for _ in range(max(samples, 3)):
            frame = self._grab()
            it = self._nearest_frustum(frame) if frame is not None else None
            if it is not None:
                pts.append((time.time(), it["cx"]))
            time.sleep(self.m4_spin_gap)

        if len(pts) < 2:
            return False, 0.0

        # 相邻两点的速率
        rates = []
        for (t0, x0), (t1, x1) in zip(pts, pts[1:]):
            dt = max(t1 - t0, 1e-3)
            rates.append((x1 - x0) / dt)
        # 只保留方向一致的那些
        same = [r for r in rates if r * rates[0] > 0]
        rate = sum(same) / len(same) if same else 0.0

        spinning = len(same) >= max(len(rates) - 1, 1) and abs(rate) >= self.m4_spin_px_s
        return spinning, rate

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
        # 已经对过中（m4_center_once）就别为了"找圆台"再摆 —— 反正也不打算转
        _already = (phase == 0 and self.m4_center_once and self.m4_centered)
        if not found and phase == 0 and self.m4_search and not _already:
            # 圆台可能刚好被转到视野外：先左右摆一摆找（对中阶段允许发 ARM）
            self.log("M4 对中：画面里没看到圆台，左右摆一摆找")
            if self._look_around(self._finder_frustum, "找圆台"):
                frame = self._grab()
                found = self._nearest_frustum(frame) if frame is not None else None
                if found:
                    self.log("M4 对中：摆动后看到圆台 (%d,%d) 面积 %d"
                             % (found["cx"], found["cy"], found["area"]))
                else:
                    self.log("M4 对中：摆动时看到过，再拍一帧没抓到，继续按对中流程走")

        if not found:
            self.log("M4 阶段 %d：画面里没看到圆台 -> NO" % phase)
            self._send_rsp(request_id, False)
            self.state = "WAIT_STOP"
            return

        if phase == 0:
            # ---- 第一段：只对中 ----
            if self.m4_center_once and self.m4_centered:
                # 已经对准过了：转盘在转，新圆台会自己转进来，别再跟着转
                self.log("M4 已经对中过了，这次不再动（等新圆台转进来）")
                self._send_rsp(request_id, True)
                self._send_aim(request_id, True)
                self.state = "WAIT_DONE"
                return

            if self.m4_skip_spin:
                t_wait = time.time()
                spinning, drift = self._m4_is_spinning()
                while (spinning
                       and time.time() - t_wait < self.m4_wait_stop):
                    # 转盘还在转：**不追**（追就会追到旁边那个圆台），
                    # 先等它停；停不下来就当"已对准"让板子继续
                    time.sleep(0.15)
                    spinning, drift = self._m4_is_spinning()
                if spinning:
                    self.log("M4 对中：转盘一直转（%+.0f px/s），"
                             "这次不追，直接回 AIM OK" % drift)
                    self._send_rsp(request_id, True)
                    self._send_aim(request_id, True)
                    self.state = "WAIT_DONE"
                    return
                if drift:
                    self.log("M4 对中：转盘慢下来了（%+.0f px/s），"
                             "现在开始对中" % drift)

            self.log("M4 对中：最近圆台 (%d,%d) 面积 %d（不看颜色）"
                     % (found["cx"], found["cy"], found["area"]))
            self._send_rsp(request_id, True)
            if self.mode == "servo":
                ok = self.visual_center(finder=self._finder_frustum)
            else:
                ok = True
            if ok:
                self.m4_centered = True
                # 顺手记一下眼前这个圆台的颜色，板子停稳来问时能秒回
                try:
                    _f = self._grab()
                    _it = self._nearest_frustum(_f) if _f is not None else None
                    if _it:
                        self._m4_prev = (_it["color"], _it["cx"], time.time())
                        self.log("M4 预判：眼前这个圆台是 %s（停稳后可直接用）"
                                 % _it["color"])
                except Exception:
                    pass
                self.log("M4 对中完成：之后只判颜色，不再跟着转盘转")
            self._finish_aim(request_id, ok)
            return

        # ---- 第二段：只判颜色 ----
        #
        # 这一段**只能回 RSP，不能发 ARM / AIM**：
        # 板子的 TaskLink.c 里 AimAllowed() 对 M4 判色阶段是 return 0，
        # 它此时也不接受 AIM（ReadAimResult 同样被挡）。
        # 换句话说：转盘停了以后板子自己去夹，我们只负责"颜色对不对"。
        _t0 = time.time()
        matched, why = self._judge_frustum_stable(want)
        self.log("M4 判色：%s -> %s（耗时 %d ms，转盘总共停约 5 秒）"
                 % (why, "YES" if matched else "NO",
                    int((time.time() - _t0) * 1000)))

        # 保护时间：颜色刚对上的那一瞬，转盘可能马上又要转了。
        # 等一下再看一眼：目标还在、颜色没变、位置没大挪 -> 才说 YES。
        if matched and self.judge_settle > 0:
            before = found["cx"]
            self.log("M4 判色：颜色对上了，先等 %.1f 秒确认它不是要转走"
                     % self.judge_settle)
            time.sleep(self.judge_settle)
            again = None
            for _ in range(2):
                frame = self._grab()
                if frame is not None:
                    again = self._nearest_frustum(frame)
                    if again is not None:
                        break
            if again is None:
                self.log("保护时间：目标不见了（转走了）-> 回 NO，这次不夹")
                matched = False
            elif again["color"] != want:
                self.log("保护时间：换成了 %s（转走了）-> 回 NO"
                         % again["color"])
                matched = False
            elif abs(again["cx"] - before) > self.judge_move_px:
                self.log("保护时间：目标挪了 %d px（要转走了）-> 回 NO"
                         % abs(again["cx"] - before))
                matched = False
            else:
                self.log("保护时间：目标稳定（挪 %d px）-> 可以夹；"
                         "从收到 STOP 到现在 %d ms"
                         % (abs(again["cx"] - before),
                            int((time.time() - _t0) * 1000)))

        # ---- "先不夹，等下一轮再夹"（--m4-grab-on N）----
        if matched:
            self.m4_success_count += 1
            now = time.time()
            if self.m4_skip_until and now < self.m4_skip_until:
                self.log("M4 判色：还在静默期（剩 %.1f 秒），这一轮也回 NO"
                         % (self.m4_skip_until - now))
                matched = False
            elif self.m4_success_count < max(int(self.m4_grab_on), 1):
                if self.m4_skip_silence > 0:
                    self.m4_skip_until = now + self.m4_skip_silence
                self.log("M4 判色：第 %d 次识别成功（要第 %d 次才夹）"
                         "-> 这一轮回 NO，让目标转走%s"
                         % (self.m4_success_count, self.m4_grab_on,
                            "，静默 %.1f 秒" % self.m4_skip_silence
                            if self.m4_skip_silence > 0 else ""))
                matched = False
            else:
                self.log("M4 判色：第 %d 次识别成功 -> 可以夹"
                         % self.m4_success_count)

        self.log("M4 判色：最近圆台是 %s，目标 %s -> %s"
                 % (found["color"], want or "?", "YES" if matched else "NO"))
        self._send_rsp(request_id, matched)

        if not matched:
            self.log("颜色不对：保持静止，等转盘下一个")
            self.state = "WAIT_STOP"
            return

        # 颜色对 -> 板子直接去夹（这一阶段它不接微调）
        self.m4_success_count = 0        # 夹过了，下一轮重新数
        self.m4_skip_until = 0.0
        self.state = "WAIT_DONE"

    def _judge_frustum_stable(self, want):
        """判色：连看几帧，**每帧都得是目标色、而且是同一颗**才算数

        现场踩过的坑：转盘把红色圆台转到后面时，某一帧它在画面里偏大/偏中，
        单帧判色就回了 YES，结果夹的是眼前那颗（不是红的）。
        所以这里要求：
            ① N 帧里至少 votes 帧能认到圆台
            ② 这些帧的圆台颜色都是目标色
            ③ 位置差别不超过 judge_same_px（否则是"换了颗"）

        返回 (是否通过, 说明)
        """
        frames = max(int(self.judge_frames), 1)
        votes = int(self.judge_votes) if int(self.judge_votes) > 0 else frames
        picks = []
        for i in range(frames):
            frame = self._grab()
            it = (self._nearest_frustum(frame, band=self.judge_band,
                                        min_area=self.judge_min_area,
                                        min_cy=self.judge_min_cy)
                  if frame is not None else None)
            if it is None:
                self.log("  帧 %d：没看到圆台" % (i + 1))
                picks.append(None)
                continue
            self.log("  帧 %d：%s (%d,%d) 面积 %d%s"
                     % (i + 1, it["color"], it["cx"], it["cy"], it["area"],
                        "" if it["area"] >= self.judge_min_area
                        else "  ⚠面积偏小"))
            picks.append(it)

        seen = [p for p in picks if p is not None]
        if len(seen) < votes:
            return False, "只认出 %d/%d 帧" % (len(seen), frames)

        good = [p for p in seen if p["color"] == want]
        if len(good) < votes:
            colors = {}
            for p in seen:
                colors[p["color"]] = colors.get(p["color"], 0) + 1
            return False, ("只有 %d/%d 帧是 %s（其余 %s）"
                           % (len(good), frames, want,
                              ", ".join("%s×%d" % kv for kv in colors.items()
                                        if kv[0] != want) or "无"))

        xs = [p["cx"] for p in good]
        if len(xs) > 1 and (max(xs) - min(xs)) > self.judge_same_px:
            return False, ("目标色位置跳了 %d px（%d~%d），可能换了颗"
                           % (max(xs) - min(xs), min(xs), max(xs)))
        return True, "连续 %d 帧一致（x 差 %d px）" % (
            len(good), (max(xs) - min(xs)) if len(xs) > 1 else 0)

    def _finder_frustum(self, frame):
        """给对中循环用：返回最近圆台的中心"""
        it = self._nearest_frustum(frame)
        return (it["cx"], it["cy"]) if it else None

    def _match(self, kind, want, station=0, frames=None):
        """拍几帧投票：眼前这个东西是不是目标色

        每一帧的结果都会打出来（`判色：第 1 帧 red`），方便现场看
        "是没找到目标" 还是 "找到了但颜色不对"。
        """
        votes = []
        n_frames = max(int(frames if frames is not None else self.frames), 1)
        for _ in range(n_frames):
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
            # 判"最该夹的那一个"，不是"画面里有没有目标色"：
            # 否则目标在边上也会回 YES，然后对中去夹正前方那个错球
            width = frame.shape[1] if hasattr(frame, "shape") else 640
            _mode = (getattr(self, "frustum_pick_mode", "largest")
                     if kind == "frustum" else None)
            it = self._pick(items, width, mode=_mode)
            if it.get("color") == want:
                self._last_pick = (it["cx"], it["cy"], time.time())
            if len(items) > 1:
                self.log("判色：%d 个候选 -> 取 (%d,%d) 面积 %d 颜色 %s"
                         % (len(items), it["cx"], it["cy"], it["area"],
                            it["color"]))
            votes.append(it["color"] == want)

        # 只要求"有一帧命中"：球在画面里会闪（高光/遮挡），多数投票容易误判成 NO
        need = max(int(self.votes_needed), 1)
        ok = sum(votes) >= need if votes else False
        self.log("任务点 %d：目标=%s → %d/%d 帧匹配 → %s"
                 % (station, want or "?", sum(votes), len(votes),
                    "YES" if ok else "NO"))
        return ok

    # ---------------- 视觉对中（舵机开环补偿）----------------
    def _finish_aim(self, request_id, aimed):
        """把对中结果发出去（统一处理 --aim-fallback）"""
        if not aimed and self.aim_fallback_ok:
            self.log("⚠ 对中没收敛，但 --aim-fallback ok：仍然告诉板子可以夹")
            aimed = True
        self._send_aim(request_id, aimed)
        self.state = "WAIT_DONE" if aimed else "WAIT_STOP"
        return aimed

    def _finder_kind(self, kind, want):
        """对中找人：**只找目标色**，同色多个时挑最靠中/最近的

        ⚠ 以前不看颜色只挑面积最大的 —— 画面里有两个球时会去追
          旁边那个更大的错球（现场踩过）。
        """
        def find(frame):
            sc = self._detect_scene(frame, want=kind)
            items = [it for it in sc.get("items") or [] if it["kind"] == kind]
            if not items:
                # 这一帧什么都没看到也算"丢一帧"，让下一帧放宽搜索半径
                self._track_relax = True
                return None
            if want:
                same = [it for it in items if it["color"] == want]
                items = same or items
            width = frame.shape[1] if hasattr(frame, "shape") else 640

            # ① 先认"判色时认定的那颗"：离它最近、且在 track_px 内的
            prev = getattr(self, "_last_pick", None)
            valid_prev = (prev is not None and
                          time.time() - prev[2] <= getattr(self,
                                                           "track_seconds",
                                                           6.0)
                          and getattr(self, "track_px", 200) > 0)
            if valid_prev:
                pcx, pcy, _pts = prev
                # 跟丢过一帧就把搜索半径放宽，免得"车转回来后不认识了"
                lim = self.track_px * (3 if getattr(self, "_track_relax",
                                                    False) else 1)
                near = [it for it in items
                        if abs(it["cx"] - pcx) <= lim
                        and abs(it["cy"] - pcy) <= lim]
                if near:
                    it = min(near, key=lambda t: abs(t["cx"] - pcx))
                    self._last_pick = (it["cx"], it["cy"], time.time())
                    self._track_relax = False
                    return it["cx"], it["cy"]
                # 判色那颗不见了。
                # 第一帧先别急：可能是闪了一下（高光/忽略线），返回 None 让
                # visual_center 再拍两帧看看。
                if not getattr(self, "_track_relax", False):
                    self._track_relax = True
                    self.log("对中：判色那颗 (%d,%d) 这一帧没看到，再看一帧"
                             % (pcx, pcy))
                    return None
                # 连续几帧都不见了 —— 不再硬找它，按当前画面挑最近的那颗，
                # 免得为了"找回旧位置"摆一大圈，把云台甩偏
                it = self._pick(items, width)
                if it:
                    self.log("对中：遍找 (%d,%d) 没有再核到旧位置，"
                             "改认当前这颗 (%d,%d)"
                             % (pcx, pcy, it["cx"], it["cy"]))
                    self._last_pick = (it["cx"], it["cy"], time.time())
                    self._track_relax = False
                    return it["cx"], it["cy"]
                return None

            # ② 没有记录才按常规挑
            it = self._pick(items, width)
            if it:
                self._last_pick = (it["cx"], it["cy"], time.time())
            return (it["cx"], it["cy"]) if it else None
        return find

    def _wait_move(self, ms, wait_done=True):
        """转完等一下：能等 DONE 就等，不能就按时间估"""
        if wait_done:
            self.link.wait_done(ms / 1000.0 + 0.8)
        else:
            time.sleep(ms / 1000.0 + 0.15)

    def visual_center(self, kind=None, want=None, finder=None, steps=None,
                      wait_done=True):
        """把目标转到画面正中（视觉伺服，解决舵机开环漂移）

        为什么这么做
        ------------
        云台舵机是开环的：按固定时长转过去，每次都会差几度，越转越偏。
        但画面不会骗人 —— 转一下、看一眼、偏多少再转多少，就能收敛到中心。

        算法
        ----
        1. （可选）先粗转 ``coarse_ms``，把目标拉到附近
        2. 循环最多 ``align_steps`` 次：
           拍一帧 → finder 给出目标中心 cx → 偏差 dx = cx - 画面中心
           |dx| ≤ tol_px  → 完成
           否则转 ``|dx| × ms_per_px`` 毫秒（限制在 25~fine_ms）
        3. 每发一次 ARM 都等板子回 DONE，再拍下一帧

        参数
        ----
        kind, want : 按类型找目标时用（"ball"/"frustum" + 颜色名）
        finder     : 自定义找目标函数 ``frame -> (cx, cy) or None``，
                     给了就忽略 kind/want（安置区、圆台都走这条）

        返回
        ----
        True  已居中（可以夹）
        False 没收敛：超步数 / 目标丢了 / 板子没回 ACK
        """
        finder = finder or self._finder_kind(kind, want)

        if self.coarse_ms:
            self.log("粗转 %d ms（先转个大半，剩下靠微调）" % self.coarse_ms)
            ok, _ = self.link.send_arm("Y", self.arm_speed * self.arm_sign,
                                       self.coarse_ms)
            if not ok:
                self.log("粗转没收到 ACK")
            self.link.wait_done(self.coarse_ms / 1000.0 + 1.0)

        # 在线估"1 像素要转多少毫秒"：不用标定，转两次就能自己算出来。
        # 公式：est = 上次转的毫秒 / 目标实际挪了多少像素
        est = self.ms_per_px
        flip = 1 if self.arm_sign > 0 else -1   # 机械方向反了就自动翻成 -1
        prev_dx = None
        prev_ms = 0
        prev_sign = 0

        _limit = max(int(steps if steps is not None else self.align_steps), 1)
        for step in range(1, _limit + 1):
            pos = None
            width = None
            for attempt in range(3):          # 偶尔丢一帧不算丢目标
                frame = self._grab()
                if frame is None:
                    continue
                width = frame.shape[1]
                pos = finder(frame)
                if pos is not None:
                    break
                time.sleep(0.05)
            if width is None:
                self.log("对中：取不到画面")
                return False
            if pos is None:
                # 球在视野边缘时，转一下就可能转出画面 -> 先摆回去找找
                self.log("对中：看不到目标了，左右摆一摆找回来")
                if self._look_around(finder, "找回目标"):
                    continue          # 找到了，步数不算白走
                self.log("对中：摆动也没找回目标，放弃")
                return False

            cx = pos[0]
            target_x = width / 2.0 + self.aim_offset_px
            dx = cx - target_x

            if abs(dx) <= self.tol_px:
                self.log("对中完成：偏差 %+.0f px（第 %d 步，目标 x=%.0f，"
                         "偏移 %+d px）"
                         % (dx, step - 1, target_x, self.aim_offset_px))
                return True

            # ---- 用上一步的结果校准：方向对不对、每像素多少毫秒 ----
            if prev_dx is not None and prev_ms > 0:
                moved = prev_dx - dx      # >0：目标往左挪了（说明我们右转了）
                # 期望：发正速度 -> 目标左移，所以 moved 应该和 prev_sign 同号
                # 只有"没跨过中心、而且越走越远"才算方向反；
                # 跨过中心 = 转过头（方向没错，是步长太大），靠下面的比例修正
                crossed = (dx > 0) != (prev_dx > 0)
                if (not crossed and moved * prev_sign < 0
                        and abs(dx) > abs(prev_dx) + 5):
                    flip = -flip
                    self.log("⚠ 方向反了（偏差 %.0f→%.0f px），自动翻转 -> %s"
                             % (prev_dx, dx, "反着转" if flip < 0 else "正着转"))
                    est = self.ms_per_px        # 之前的比例是脏的，重新学
                    prev_dx = None
                    continue                    # 这一步不转，先把方向定下来
                if abs(moved) >= 3:
                    measured = prev_ms / abs(moved)
                    measured = max(0.05, min(measured, 50.0))
                    if abs(measured - est) > est * 0.15:
                        self.log("对中：实测 1px≈%.2fms（原来按 %.2f）"
                                 % (measured, est))
                    est = measured

            # ---- 算这一步转多久 ----
            ms = int(round(abs(dx) * est * 0.9))   # 0.9 留余量，防振荡
            cap = self.fine_ms if abs(dx) <= 100 else max(self.fine_ms, 400)
            if prev_sign == 0:                    # 方向还没验证过，第一脚保守点
                cap = self.fine_ms
            ms = max(25, min(ms, cap))

            sign = (1 if dx > 0 else -1) * flip
            prev_dx, prev_ms, prev_sign = dx, ms, sign

            self.log("对中第 %d 步：偏差 %+.0f px -> 转 %d ms（%s）"
                     % (step, dx, ms, "右" if sign > 0 else "左"))
            ok, _ = self.link.send_arm("Y", sign * self.arm_speed, ms)
            if not ok:
                self.log("对中：ARM 没收到 ACK")
                return False
            self._wait_move(ms, wait_done)

            # 转完等画面刷新（否则下一帧还是转之前的，会把比例学坏）
            time.sleep(0.06)
            for _ in range(2):
                self._grab()

        self.log("对中：%d 步还没收敛，放弃" % _limit)
        return False

    # ---------------- 安置区（工位 5 = 板子的 M5，模块归队友）----------------
    def _zone_module(self):
        """队友的安置区模块：返回 (pi_vision.zone, pi_vision.config)"""
        import importlib

        z = self._import_vision("zone")
        if z is None:
            return None
        try:
            c = importlib.import_module("pi_vision.config")
        except Exception:
            return None
        return z, c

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

    def on_zone_stop(self, request_id, obj_index=0):
        """工位 5（板子 M5 = 安置区）

        现在的流程是"车停三次、每次看一个球"：每个位置只回答一个问题 ——
        眼前这个球，是不是二维码第三位 C 要的那个颜色。

        所以不用找环、不用 pick：球贴得近时环只剩一条细边，霍夫会把它
        当成半径 6、7 像素的小圆，取到错的位置。按颜色找色块反而稳。

        回两帧：
            RSP YES/NO   —— 这个位置是不是目标区
            AIM OK/FAIL  —— 对中好了没有
        """
        mod = self._zone_module()
        if mod is None:
            self.log("⚠ 找不到队友的安置区模块 pi_vision.zone")
            self._send_rsp(request_id, False)
            return
        zone_mod, cfg_mod = mod
        cfg = {"ZONE": getattr(cfg_mod, "ZONE", {})}

        want_id = self.zone_code or 0
        if not want_id:
            self.log("还没拿到安置区编号 C（先完成扫码）")
            self._send_rsp(request_id, False)
            return

        color_of = {1: "red", 2: "blue", 3: "black"}
        want = color_of.get(want_id)
        # 板子对 M5 的 object_index 恒发 0（M5RingCount=3 是板子自己数的），
        # 所以这里自己记一个，日志好看
        self._zone_round = getattr(self, "_zone_round", 0) + 1
        self.log("安置区：第 %d 次询问，目标颜色 %s（C=%d）"
                 % (self._zone_round, want, want_id))

        judge_here = getattr(zone_mod, "judge_here", None)
        if judge_here is None:
            self.log("⚠ pi_vision.zone 没有 judge_here，退回找环的老逻辑")
            return self._zone_stop_by_ring(request_id, zone_mod, cfg, want_id)

        # 手里夹着的就是救援物（二维码第二位 B）。它会在画面里出现，
        # 撞色的话画面里就有两个同色的东西 —— 让 judge_here 取下方那个。
        carry = self.task_colors.get("frustum")
        if carry:
            self.log("  手里拿着 %s（B）" % carry)

        # 兼容：队友的 judge_here 可能没有 carry_color 参数
        kw = {}
        try:
            import inspect
            if "carry_color" in inspect.signature(judge_here).parameters:
                kw["carry_color"] = carry
        except (TypeError, ValueError):
            pass

        yes = False
        info = {}
        for frame in self._frames(max(self.frames, 2)):
            try:
                yes, info = judge_here(frame, cfg, want, **kw)
            except Exception as e:
                # 队友模块出问题时，不能一直回 YES（会乱放），当"不是目标"处理
                self.log("⚠ 安置区识别异常：%s: %s —— 这次按 NO 处理"
                         % (type(e).__name__, e))
                yes, info = False, {"reason": "zone 模块异常"}
                break
            if yes:
                break
        self.log("  判定 %s —— %s"
                 % ("YES" if yes else "NO", info.get("reason", "")))

        # 三次都没认出来：板子本来会直接报失败回起点，
        # 这时候车已经停在最后一个环前了，不如强行让它撞开 + 放置。
        forced = False
        if not yes and self._zone_round >= getattr(self, "zone_force_try", 3):
            forced = True
            yes = True
            self.log("⚠ 第 %d 次仍没认出目标 %s —— 强行判 YES，"
                     "让板子在当前位置撞开并放置" % (self._zone_round, want))

        self._send_rsp(request_id, yes)

        if not yes:
            # 这个位置不是目标区，板子会开去下一个位置再问
            self.state = "WAIT_STOP"
            return

        if forced:
            # 认不出球就没法对中，直接给 AIM OK，
            # 让板子走它固定的撞开 / 放置动作
            self.log("  跳过对中，直接 AIM OK")
            self._send_aim(request_id, True)
            self.state = "WAIT_DONE"
            return

        if self.mode != "servo":
            self._send_aim(request_id, True)
            self.state = "WAIT_DONE"
            return

        def find(f):
            try:
                ok, inf = judge_here(f, cfg, want, **kw)
            except Exception as e:
                self.log("⚠ 安置区对中识别异常：%s" % e)
                return None
            return (inf["cx"], inf["cy"]) if ok else None

        aimed = self.visual_center(finder=find)
        if not aimed:
            self.log("⚠ 安置区对中没收敛")
        self._finish_aim(request_id, aimed)

    def _zone_stop_by_ring(self, request_id, zone_mod, cfg, want_id):
        """老路子：找环 + pick（judge_here 不可用时兜底）"""
        zone = None
        for frame in self._frames(max(self.frames, 2)):
            zone = self._zone_ring(zone_mod, cfg, want_id, frame)
            if zone:
                break
        if not zone:
            self.log("安置区里没找到 %d 号环" % want_id)
            self._send_rsp(request_id, False)
            self.state = "WAIT_STOP"
            return

        self.log("安置区 %d 号环 (%d,%d) r=%d"
                 % (want_id, zone["cx"], zone["cy"], zone["r"]))
        self._send_rsp(request_id, True)

        if self.mode != "servo":
            self._send_aim(request_id, True)
            self.state = "WAIT_DONE"
            return

        def find(f):
            z = self._zone_ring(zone_mod, cfg, want_id, f)
            return (z["cx"], z["cy"]) if z else None

        aimed = self.visual_center(finder=find)
        if not aimed:
            self.log("⚠ 安置区对中没收敛")
        self._finish_aim(request_id, aimed)

    def _as_int(self, value, default=0):
        """把串口字段安全转成 int（字段缺失/乱码时返回 default）。"""
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    # ---------------- 扫码（二进制那一路）----------------
    def _vision_search_paths(self):
        """队友的 pi_vision 可能在哪儿（按优先级）

        1. ``--qr-path`` 指定的目录
        2. ``~/projects/qr_zone``（她原来的位置）
        3. **pi_main.py 的上一级**（也就是 car/ —— 把 pi_vision 直接丢进 car/ 也行）
        4. pi_main.py 自己所在目录（car/pi/）
        """
        import os

        here = os.path.dirname(os.path.abspath(__file__))
        paths = [os.path.expanduser(p) for p in self.qr_paths]
        paths.append(os.path.dirname(here))      # car/
        paths.append(here)                       # car/pi/
        out = []
        for p in paths:
            if p and os.path.isdir(p) and p not in out:
                out.append(p)
        return out

    def _import_vision(self, submodule):
        """导入 pi_vision.<submodule>（qr / zone），找不到返回 None"""
        import importlib
        import sys

        name = "pi_vision.%s" % submodule
        try:
            return importlib.import_module(name)
        except Exception:
            pass
        for p in self._vision_search_paths():
            if p not in sys.path:
                sys.path.insert(0, p)
            try:
                return importlib.import_module(name)
            except Exception:
                continue
        return None

    def _qr_module(self):
        """队友的扫码模块 pi_vision.qr（任务 1 归她）"""
        return self._import_vision("qr")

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

        deadline = time.time() + max(float(self.qr_seconds), 1.0)
        self.log("扫码：开始取帧（最多 %d 帧 / %d 秒，每帧预算 %d ms）"
                 % (self.qr_tries, self.qr_seconds, self.qr_ms))
        code = detail = None
        info = {}
        tried = 0
        for frame in self._qr_frames(self.qr_tries):
            tried += 1
            if reader is not None:
                code, detail, info = reader.read(frame)
            else:                                # 老版本只有 decode()
                code = mod.decode(frame, self.qr_ms)
                detail = mod.Voter.parse(code) if code else None
            stage = info.get("stage") if isinstance(info, dict) else "?"
            self.log("扫码：第 %d 帧 -> %s%s"
                     % (tried, stage or "?",
                        "（%ds）" % (deadline - time.time())
                        if (tried % 5) == 0 else ""))
            if code and detail:
                break
            if time.time() > deadline:
                self.log("扫码：到 %.0f 秒还没解到，放弃" % self.qr_seconds)
                break

        if not code or not detail:
            stage = info.get("stage") if isinstance(info, dict) else "?"
            self.log("❌ 没扫到二维码（试了 %d 帧，最后状态 %s）" % (tried, stage))
            return False
        self.log("✅ 扫码成功：%r -> a=%s b=%s c=%s"
                 % (code, detail[0], detail[1], detail[2]))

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
        """主循环：挂扫码回调 → 起心跳 → 握手 → 一直 step()。
        
        参数
        ----
        duration : 跑多少秒后退出（None = 一直跑，Ctrl+C 停）"""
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
    """演示：用 sim/stm32_sim.py 假装一块板子，跑一遍"停车→识别→YES→对中"。
    
    不需要相机、不需要串口，用来验证协议和状态机没写错。"""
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


def wait_for_port(port, seconds=30):
    """等串口设备出现（板子插上 / USB 枚举完成）

    开机自启时服务会比硬件先起来，等 30 秒能省掉十几轮重启。
    """
    import os
    import time

    end = time.time() + max(int(seconds), 0)
    shown = False
    try:
        while time.time() < end:
            if os.path.exists(port):
                return True
            if not shown:
                print("等待串口 %s 出现（最多 %d 秒）……" % (port, seconds))
                shown = True
            time.sleep(1)
    except KeyboardInterrupt:
        # systemd 的 KillSignal=SIGINT 会在这种等待里打进来，
        # 不接住的话会抛 traceback + "FATAL: exception not rethrown" + SIGABRT
        print("收到停止信号（等待串口时）")
        return False
    return os.path.exists(port)


def main():
    """命令行入口。
    
        python pi_main.py /dev/ttyUSB0 --lease       # 真机
        python pi_main.py --demo                     # 仿真"""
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
    ap.add_argument("--trace", dest="trace", action="store_true", default=True,
                    help="实时打印每一帧收发（默认开）")
    ap.add_argument("--no-trace", dest="trace", action="store_false",
                    help="关掉帧级打印，只看结果")
    ap.add_argument("--qr-path", default=None,
                    help="队友 pi_vision 的目录（默认 ~/projects/qr_zone）")
    ap.add_argument("--qr-dev", default=None, help="扫码相机（默认按 qr 角色取）")
    ap.add_argument("--wait-port", type=int, default=30,
                    help="开机自启时等串口多少秒（默认 30）")
    ap.add_argument("--qr-seconds", type=int, default=25,
                    help="扫码最多等多少秒（默认 25，板子那边不超时）")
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
    ap.add_argument("--pick-mode", choices=["center", "largest", "any"],
                    default="center",
                    help="画面里有多个候选时怎么挑：center=靠中+面积大（默认），"
                         "largest=只挑最大，any=谁大算谁")
    ap.add_argument("--m4-spin-px-s", type=float, default=60.0,
                    help="M4 判「转盘在转」的速度阈值（像素/秒，默认 60）。"
                         "圆台漂得比这快就不对中")
    ap.add_argument("--m4-spin-gap", type=float, default=0.06,
                    help="M4 连拍采样间隔（秒，默认 0.05）")
    ap.add_argument("--m4-spin-samples", type=int, default=4,
                    help="M4 连拍几帧判断（默认 4）")
    ap.add_argument("--m4-no-skip-spin", dest="m4_skip_spin",
                    action="store_false", default=True,
                    help="转盘在转时也照样对中（老行为，会追到旁边那个）")
    ap.add_argument("--m4-no-search", dest="m4_search",
                    action="store_false", default=True,
                    help="M4 没看到圆台时不要左右摆动去找（默认会找）")
    ap.add_argument("--m4-grab-on", type=int, default=2,
                    help="M4 第几次识别成功才夹（默认 1=第一次就夹；"
                         "2=跳过第一轮，等目标转走后再夹）")
    ap.add_argument("--m4-skip-silence", type=float, default=10.0,
                    help="跳过第一轮之后，静默多少秒（期间一律回 NO，默认 0）")
    ap.add_argument("--m4-wait-stop", type=float, default=1.5,
                    help="M4 发现转盘在转时，最多等它停多久（秒，默认 1.5）；"
                         "等不到就不追，直接回 AIM OK")
    ap.add_argument("--frustum-pick",
                    choices=["largest", "lowest", "center", "any"],
                    default="lowest",
                    help="M4 圆台的挑法：largest=挑面积最大（最近，默认），"
                         "center=靠中（转盘转时容易被远端圆台骗）")
    ap.add_argument("--track-px", type=int, default=200,
                    help="对中时允许离'判色认定的那颗'多远（像素，默认 200）；"
                         "调小=更死跟判的那颗；**0=关掉跟踪**（旧行为）")
    ap.add_argument("--pick-band", type=float, default=0.35,
                    help="只在夹爪竖直线±这个比例（相对半宽）内找，0.35=中间 35%%；"
                         "相当于把两边裁掉但不丢视野")
    ap.add_argument("--aim-offset-px", type=int, default=-38,
                    help="对中目标相对画面中心的横向偏移（像素）。"
                         "相机和夹爪不共线时用它补偿：正数=目标要停在中心右边")
    ap.add_argument("--tol-px", type=int, default=20,
                    help="居中容差（像素），默认 20（现场实测 50 太大，夹爪会顶到球）")
    ap.add_argument("--blue-split-v", type=int, default=185,
                    help="浅蓝/深蓝的亮度分界（默认 185，现场标定：深蓝 V≈155，"
                         "浅蓝 >200）。调大=更多判深蓝")
    ap.add_argument("--min-area", type=int, default=300,
                    help="检测最小面积（像素），目标远/小就调小，默认 300")
    ap.add_argument("--m4-center-once", dest="m4_center_once",
                    action="store_true", default=True,
                    help="M4 只在第一次对中，之后只判颜色（默认开）")
    ap.add_argument("--m4-recenter", dest="m4_center_once",
                    action="store_false",
                    help="M4 每次都重新对中（老行为，转盘转时会一直追）")
    ap.add_argument("--search-dir", choices=["left", "right", "both"],
                    default="left",
                    help="对中途中看不到目标时往哪边找（默认 left，目标多在左侧）")
    ap.add_argument("--search-step-ms", type=int, default=250,
                    help="每找一下转多少毫秒（默认 250）")
    ap.add_argument("--search-steps", type=int, default=3,
                    help="连找几下（默认 3 -> 往同一侧共转 750ms）")
    ap.add_argument("--bucket-sweep-ms", type=int, default=250,
                    help="找不到桶时左右摆动一步多少 ms（0=不搜，默认 250）")
    ap.add_argument("--bucket-sweep-rounds", type=int, default=2,
                    help="摆动几轮（每轮 +a/-2a/+2a/-a，回到原位，默认 2）")
    ap.add_argument("--stop-repeat-s", type=float, default=2.0,
                    help="同一工位同一位置在这个秒数内重复收到 STOP 就只识别一次，"
                         "直接重发上次结果（默认 2.0）")
    ap.add_argument("--bucket-fallback", choices=["fail", "ok"], default="ok",
                    help="桶口找不到 / 对不上时怎么办：ok=仍然回 AIM OK（盲放，默认），"
                         "fail=回 AIM FAIL（板子会停住）")
    ap.add_argument("--aim-fallback", choices=["fail", "ok"], default="ok",
                    help="对中没收敛时回 OK（默认，让板子夹一下）还是 FAIL（板子停任务）")
    ap.add_argument("--judge-frames", type=int, default=3,
                    help="M4 判色连看几帧（默认 3；每帧都必须是目标色才算数）")
    ap.add_argument("--judge-votes", type=int, default=0,
                    help="需要几帧是目标色（默认 0 = 全部帧都要）")
    ap.add_argument("--judge-min-area", type=int, default=37000,
                    help="判色要求圆台面积 >= 这个值（默认 0=不限制；现场可用 40000）。"
                         "太小说明还在边缘 / 太远")
    ap.add_argument("--judge-min-cy", type=float, default=0.50,
                    help="判色要求圆台纵向位置 >= 画面高×这个比例"
                         "（默认 0.50 = 只认画面下半部；0=不限制）")
    ap.add_argument("--judge-band", type=float, default=0.55,
                    help="判色时只看夹爪竖直线 ±这个比例（相对半宽）内的圆台，"
                         "画面边缘的不参与（默认 0.55）")
    ap.add_argument("--judge-same-px", type=int, default=60,
                    help="这几帧里目标色位置最多差多少像素（默认 60，"
                         "超过就认为换了颗 -> NO）")
    ap.add_argument("--judge-settle", type=float, default=0.15,
                    help="M4 判色保护时间（秒）：颜色对上后再观察这么久才回 YES，"
                         "0=不保护")
    ap.add_argument("--judge-move-px", type=int, default=60,
                    help="保护时间里目标挪动超过这么多像素就判为"
                         "「转盘要转走了」，回 NO 不夹")
    ap.add_argument("--align-steps", type=int, default=20, help="最多微调几步")
    args = ap.parse_args()

    if args.demo:
        demo()
        return

    if not args.port:
        ap.error("需要串口设备，或使用 --demo")

    # 颜色相机设备：**不管用不用租约都先算出来**（直连兜底要用它）
    # 之前只在 --lease 分支里算，不加 --lease 就会 UnboundLocalError
    cam_dev = args.cam_dev
    if cam_dev is None:
        try:
            from camera_conf import device_for
            cam_dev = device_for(args.cam_role)
        except Exception:
            cam_dev = None
    if cam_dev is None:
        print("⚠ 没找到 %s 相机（cameras.json 里没绑？跑 cam_devices.py --map）"
              % args.cam_role)

    lease = None
    if args.lease and cam_dev is None:
        print("⚠ 没有颜色相机，租约先跳过（插上相机再跑，会自动用直连兜底）")
    elif args.lease:
        from camera_lease import CameraLease
        lease = CameraLease(cam_dev, profile=args.profile, verbose=True)
        print("相机租约：%s (档位 %s)" % (cam_dev, args.profile))
        # 开机就预热：开流 + 丢 40 帧收敛要 4~5 秒，正好和板子跑 M1 重叠，
        # 等 M3 第一次要画面时已经就绪（不然第一次 STOP 会白等 5 秒）
        try:
            lease.warm(uses=3)
            print("相机预热中（后台开流，不影响串口）")
        except Exception as e:
            print("相机预热失败（不影响运行，会退回直连）: %s" % e)

    # 串口可能比程序晚出现（开机自启、板子后插）：等一会儿，别直接崩
    if not wait_for_port(args.port, args.wait_port):
        print("❌ 等了 %d 秒还是没有 %s —— 检查 usb 线 / 板子供电"
              % (args.wait_port, args.port))
        return 1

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

    # ⚠ 真机不能传 CameraStub：它返回的是字符串，喂给 cv2 会报
    #   "src is not a numpy array"。只有 --demo 才用占位相机。
    ctrl = PiController(link, CameraStub() if args.demo else None, None,
                        target=(args.target, args.shape), lease=lease,
                        palette=palette)
    ctrl.cam_dev = cam_dev
    ctrl.cam_profile = args.profile
    ctrl.aim_fallback_ok = (args.aim_fallback == "ok")
    ctrl.bucket_fallback_ok = (args.bucket_fallback == "ok")
    ctrl.stop_repeat_s = max(float(args.stop_repeat_s), 0.0)
    ctrl.pick_mode = args.pick_mode
    ctrl.pick_band = abs(float(args.pick_band))
    ctrl.track_px = max(int(args.track_px), 0)   # 0 = 关闭跟踪
    ctrl.frustum_pick_mode = args.frustum_pick
    ctrl.m4_spin_px_s = max(float(args.m4_spin_px_s), 1.0)
    ctrl.m4_spin_gap = max(float(args.m4_spin_gap), 0.01)
    ctrl.m4_spin_samples = max(int(args.m4_spin_samples), 2)
    ctrl.m4_skip_spin = args.m4_skip_spin
    ctrl.m4_search = args.m4_search
    ctrl.m4_grab_on = max(int(args.m4_grab_on), 1)
    ctrl.m4_skip_silence = max(float(args.m4_skip_silence), 0.0)
    ctrl.m4_wait_stop = max(float(args.m4_wait_stop), 0.0)
    ctrl.aim_offset_px = int(args.aim_offset_px)
    ctrl.judge_settle = max(float(args.judge_settle), 0.0)
    ctrl.judge_frames = max(int(args.judge_frames), 1)
    ctrl.judge_votes = max(int(args.judge_votes), 0)
    ctrl.judge_same_px = max(int(args.judge_same_px), 1)
    ctrl.judge_band = abs(float(args.judge_band))
    ctrl.judge_min_area = max(int(args.judge_min_area), 0)
    ctrl.judge_min_cy = max(float(args.judge_min_cy), 0.0)
    ctrl.judge_move_px = args.judge_move_px
    try:
        import detect_scene_v3 as _v3
        _v3.BLUE_SPLIT_V = int(args.blue_split_v)
        print("浅蓝/深蓝分界 V = %d" % _v3.BLUE_SPLIT_V)
    except Exception as e:
        print("⚠ 设置 blue-split-v 失败：%s" % e)
    ctrl.min_area = args.min_area
    ctrl.m4_center_once = args.m4_center_once
    ctrl.search_dir = args.search_dir
    ctrl.search_step_ms = args.search_step_ms
    ctrl.search_steps = args.search_steps
    ctrl.bucket_sweep_ms = args.bucket_sweep_ms
    ctrl.bucket_sweep_rounds = args.bucket_sweep_rounds
    print("对中设置：mode=%s  容差 ±%dpx  对中目标=中心%+dpx  对不上时=%s  "
          "最多 %d 步  重复STOP窗口=%.1fs  兜底=%s  挑球=%s(±%.0f%%)  挑圆台=%s  跟踪=%s  "
          "找目标=%s(%d×%dms)  M4=%s  相机=%s"
          % (args.mode, args.tol_px, ctrl.aim_offset_px,
             "仍然夹(AIM OK)" if ctrl.aim_fallback_ok else "停(AIM FAIL)",
             args.align_steps,
             ctrl.stop_repeat_s,
             "桶口也回OK" if ctrl.bucket_fallback_ok else "桶口可回FAIL",
             {"center": "靠中", "largest": "最大", "any": "任意"}[args.pick_mode],
             ctrl.pick_band * 100,
             {"largest": "最大", "lowest": "最下(最近)", "center": "靠中",
              "any": "任意"}[args.frustum_pick]
             if args.frustum_pick != "lowest"
             else ("最下/边缘%.0f%%忽略/面积>=%d"
                   % (ctrl.judge_band * 100, ctrl.judge_min_area)),
             ("%dpx" % args.track_px) if args.track_px > 0 else "关",
             {"left": "往左", "right": "往右", "both": "左右"}[args.search_dir],
             args.search_steps, args.search_step_ms,
             ("只对中一次" if ctrl.m4_center_once else "每次重新对中")
             + ("/第%d次夹" % ctrl.m4_grab_on if ctrl.m4_grab_on > 1
                else ""),
             cam_dev or "未找到"))
    ctrl.task_colors = task_colors
    ctrl.mode = args.mode
    if args.qr_path:
        ctrl.qr_paths = [args.qr_path]
    ctrl.qr_dev = args.qr_dev
    ctrl.qr_votes = args.qr_votes
    ctrl.qr_seconds = args.qr_seconds
    ctrl.arm_speed = args.arm_speed
    ctrl.arm_sign = args.arm_sign
    ctrl.coarse_ms = args.coarse_ms
    ctrl.fine_ms = args.fine_ms
    ctrl.ms_per_px = args.ms_per_px
    ctrl.tol_px = args.tol_px
    ctrl.align_steps = args.align_steps
    if task_colors.get("ball"):
        ctrl.target_word = task_colors["ball"]
    link.trace = args.trace
    if args.trace:
        print("帧级打印已开（TX/RX 每帧一行），不想看就加 --no-trace")
    print("主控启动（V1 协议：扫码二进制 + 识别 YES/NO）")
    print("目标 %s/%s，色板 %s，租约 %s"
          % (args.target, args.shape, ctrl.palette or "等扫码",
             "开" if lease else "关"))

    ctrl.run()


if __name__ == "__main__":
    main()
