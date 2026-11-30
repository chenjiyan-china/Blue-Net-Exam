#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""相机租约：预热 + 后台取流 + 空闲自动释放

为什么需要它
------------
实测冷开一台相机 + 等自动曝光/白平衡收敛要 **1.5~2 秒**，而解码只要 0.2~0.6 秒。
所以控制板应该在车移动的空档先发 `PREP` 预热：相机在后台开好、持续取最新帧，
任务真正到来时直接读当前帧，省掉开相机的时间。

用法
----
    lease = CameraLease("/dev/video0", profile="color")
    lease.warm(uses=2)          # 不阻塞，立刻返回
    ...
    h = lease.acquire()         # 任务来了：拿到句柄（通常是热流，立刻可用）
    ok, frame = h.read()
    h.release()                 # 只续期，不关相机
    ...
    lease.release_now()         # 真关（退出/换设备时）

参数
----
uses         这一轮要用几次相机（空闲窗口 = idle_timeout × uses）
settle       开相机后丢多少帧等收敛（全局快门相机约 40 帧）
idle_timeout 单次空闲窗口秒数
"""
import threading
import time

DEFAULT_SETTLE = 40
DEFAULT_IDLE = 15.0


def _flip(frame):
    """相机倒装：取到的帧统一翻一下（配置在 camera_conf / cameras.json）"""
    try:
        from camera_conf import flip_frame
        return flip_frame(frame)
    except Exception:
        return frame


def _profile_dict(name):
    """按名字找档位：main/color/qr 都在 camera_conf 里"""
    if isinstance(name, dict):
        return name
    try:
        from camera_conf import PROFILES
        if name in PROFILES:
            return PROFILES[name]
    except Exception:
        pass
    try:
        from camera_conf import QR_PROFILE
        if name == "qr":
            return QR_PROFILE
    except Exception:
        pass
    return None


class LeaseHandle:
    """任务侧句柄：read() 拿最新帧，release() 只续期"""

    def __init__(self, lease):
        self._lease = lease

    def read(self, timeout=0.5):
        """读一帧：返回 (True, frame) 或 (False, None)。"""
        return self._lease._read_latest(timeout)

    def release(self):
        """归还句柄（不会立刻关相机，只是标记为「用完」）。"""
        self._lease.touch()


class CameraLease:
    """相机租约：让"取帧"这件事只开一次相机、并且能在空闲时自动关掉。
    
    为什么需要
    ----------
    两台相机抢 USB 带宽，而且开相机后要丢 ~40 帧等自动曝光/白平衡收敛
    （约 1.5 秒）。如果每次识别都现开相机，光收敛就吃掉 1.5 秒。
    
    所以这里常驻一个后台线程持续取帧（"热流"），识别时直接拿最新一帧；
    一段时间没人用（``idle_s`` 超过 ``idle_s`` 参数）就自动关掉相机让给别人。
    
    参数
    ----
    dev        : 相机设备，如 "/dev/video0"
    profile    : 相机档位名（main/color/qr），决定曝光/白平衡等参数
    size       : 取流分辨率 (宽, 高)
    fps        : 目标帧率
    settle     : 开流后先丢多少帧（默认 40，等收敛）
    idle_s     : 多少秒没人用就自动关相机
    verbose    : 打印开关
    
    典型用法::
    
        lease = CameraLease("/dev/video0", profile="color")
        lease.warm(uses=2)              # 板子发 PREP 时提前热起来
        h = lease.acquire(wait_s=1.5)   # 拿一个句柄
        ok, frame = h.read()
        h.release()                     # 归还（不会立刻关相机）"""
    def __init__(self, dev="/dev/video0", profile="main",
                 settle=DEFAULT_SETTLE, idle_timeout=DEFAULT_IDLE,
                 opener=None, size=(640, 480), verbose=False):
        """初始化。只记参数，不打开相机（第一次 acquire/warm 才真开）。"""
        self.dev = dev
        self.profile = profile
        self.settle = settle
        self.idle_timeout = idle_timeout
        self.want_size = size
        self.verbose = verbose

        self._opener = opener or self._default_opener
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        self._cap = None
        self._latest = None
        self._latest_t = 0.0
        self._ready = False
        self._last_use = time.time()
        self._uses = 1
        self.stats = {"warm": 0, "open_fail": 0, "frames": 0, "expire": 0}
        self.last_error = None       # 相机打不开时记一句原因，给上层打印

    # ---------- 打开相机 ----------
    def _default_opener(self):
        import cv2
        try:
            cap = cv2.VideoCapture(self.dev, cv2.CAP_V4L2)
        except Exception as e:
            # 相机被别的进程占着、设备拔了、驱动坏了 —— cv2 会直接抛异常。
            # 以前不接住，异常从后台线程里穿出去，整个进程 SIGABRT。
            self.last_error = "打开 %s 失败: %s" % (self.dev, e)
            return None
        if not cap.isOpened():
            self.last_error = "%s 打不开（被占用？线松了？）" % self.dev
            cap.release()
            return None
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.want_size[0])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.want_size[1])
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    def _apply_profile(self):
        try:
            from camera_conf import apply_profile
            preset = _profile_dict(self.profile)
            if preset:
                apply_profile(self.dev, preset, verbose=False)
        except Exception as e:
            if self.verbose:
                print("[租约] 套档位失败:", e)

    # ---------- 后台线程 ----------
    def _worker(self):
        """后台取帧线程的壳：出什么异常都别让它穿出去。

        线程里没接住的异常会把进程带崩（OpenCV 那边会打
        "FATAL: exception not rethrown" 然后 SIGABRT），
        所以这里统一兜住，记一句原因就退出。
        """
        try:
            self._worker_body()
        except BaseException as e:          # noqa: BLE001 —— 兜底，不能让它穿出去
            self.last_error = "取帧线程异常: %s" % e
            self.stats["open_fail"] += 1
            with self._lock:
                self._ready = False
            if self.verbose:
                print("[租约] 取帧线程退出:", e)

    def _worker_body(self):
        """后台取帧线程：一直读 cap.read()，把最新一帧存进 self._latest。
        
        只在状态是"运行中"时取帧；空闲超时后自己关相机、退出线程。"""
        cap = self._opener()
        if cap is None:
            with self._lock:
                self._ready = False
            self.stats["open_fail"] += 1
            return
        with self._lock:
            self._cap = cap
            self._last_use = time.time()

        self._apply_profile()
        for _ in range(self.settle):          # 丢掉收敛帧
            cap.read()

        # 读到第一帧才算"就绪"——否则 acquire() 返回了句柄却读不到帧
        for _ in range(20):
            ok, frame = cap.read()
            if ok:
                with self._lock:
                    self._latest = frame
                    self._latest_t = time.time()
                    self._ready = True
                    self._last_use = time.time()
                break
            time.sleep(0.01)
        else:
            self.stats["open_fail"] += 1
            self._close()
            return

        while not self._stop.is_set():
            ok, frame = cap.read()
            now = time.time()
            if ok:
                frame = _flip(frame)
                with self._lock:
                    self._latest = frame
                    self._latest_t = now
                    self.stats["frames"] += 1
            else:
                time.sleep(0.01)

            # 空闲超时：uses 用完就关，别白占相机
            with self._lock:
                idle = now - self._last_use
                limit = self.idle_timeout * max(self._uses, 1)
            if idle > limit:
                self.stats["expire"] += 1
                break

        self._close()

    def _close(self):
        with self._lock:
            cap, self._cap = self._cap, None
            self._ready = False
            self._latest = None
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass

    # ---------- 对外 ----------
    def warm(self, uses=1, profile=None):
        """预热相机（板子发 PREP 时调用）：提前开流、开始丢帧收敛。
        
        参数
        ----
        uses    : 这台相机之后要被几次任务用到（只是延长空闲窗口）
        profile : 临时换档位，不填用构造时的"""
        """预热：不阻塞。已在跑就只续期。"""
        if profile:
            self.profile = profile
        self._uses = max(int(uses), 1)
        self.touch()
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop.clear()
        self.stats["warm"] += 1
        self._thread = threading.Thread(target=self._worker, daemon=True,
                                        name="cam-lease")
        self._thread.start()
        return True

    def acquire(self, wait_s=1.5):
        """拿一个帧句柄；返回 None 表示相机没就绪（打不开/还没出帧）。
        
        参数
        ----
        wait_s : 最多等多少秒让相机出第一帧
        
        用法::
        
            h = lease.acquire()
            if h:
                ok, frame = h.read()
                h.release()"""
        """等就绪后返回句柄；超时返回 None"""
        deadline = time.time() + wait_s
        while time.time() < deadline:
            if self._ready:
                self.touch()
                return LeaseHandle(self)
            if self._thread is not None and not self._thread.is_alive():
                return None            # 打开失败/已过期
            time.sleep(0.02)
        return None

    def _read_latest(self, timeout=0.5):
        """拿最新帧；没有新帧就短暂等一下"""
        t0 = time.time()
        last_t = 0.0
        while time.time() - t0 < timeout:
            with self._lock:
                if self._latest is not None and self._latest_t > last_t:
                    return True, self._latest
            time.sleep(0.005)
        with self._lock:
            if self._latest is not None:
                return True, self._latest
        return False, None

    def touch(self):
        """刷新最近使用时间，防止空闲超时把相机关掉。"""
        with self._lock:
            self._last_use = time.time()

    def release_now(self):
        """立刻关相机（要切到扫码相机、或程序退出时用）。"""
        self._stop.set()
        t = self._thread
        if t is not None:
            t.join(timeout=1.5)
            self._thread = None
        self._close()

    def release(self):
        """任务用完：只续期（相机保持热着等下个任务）"""
        self.touch()

    @property
    def ready(self):
        """相机是不是已经出过帧了（True = 可以 acquire）。"""
        return self._ready

    def idle_s(self):
        """距离上次使用过了多少秒（空闲超时判断用）。"""
        with self._lock:
            return time.time() - self._last_use
