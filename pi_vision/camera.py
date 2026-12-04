"""摄像头采集线程。

每个相机一个 Camera 对象、一个线程。主循环只取"最新一帧"，
不取队列，避免拿到几百毫秒前的画面。
"""

import os
import threading
import time

import cv2

BY_ID_DIR = "/dev/v4l/by-id"


def resolve_device(spec):
    """把配置里的设备标识转成 VideoCapture 能用的东西。

    参数 spec: 0 / 2 这样的序号，"/dev/video0" 这样的路径，
               或者 "qr" 这样的关键字（去 /dev/v4l/by-id 里按名字找）

    为什么要按名字找：USB 插拔顺序一变，video0/video2 就会换，
    按名字找到的链接永远指向同一个相机。
    """
    if isinstance(spec, int):
        return spec

    s = str(spec)
    if s.startswith("/"):
        return s

    if os.path.isdir(BY_ID_DIR):
        for name in sorted(os.listdir(BY_ID_DIR)):
            if s.lower() in name.lower():
                return os.path.join(BY_ID_DIR, name)

    # 找不到就当成序号试试
    try:
        return int(s)
    except ValueError:
        return s


class Camera:
    """一个相机 + 一个采集线程。

    参数 cfg:   相机配置字典（device / width / height / fourcc / flip）
    参数 label: 打印日志时用，比如 "qr"、"task"
    """

    def __init__(self, cfg, label="cam"):
        self.cfg = cfg
        self.label = label
        self.flip = bool(cfg.get("flip", False))

        dev = resolve_device(cfg["device"])
        self.cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
        if not self.cap.isOpened():
            hint = ""
            if isinstance(cfg["device"], str) and not str(cfg["device"]).startswith("/"):
                if os.path.isdir(BY_ID_DIR):
                    hint = "\n可用的名字：\n  " + "\n  ".join(sorted(os.listdir(BY_ID_DIR)))
            raise RuntimeError(f"[{label}] 打不开相机 {dev}{hint}")

        # 顺序不能反：先定格式，再定分辨率
        self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*cfg["fourcc"]))
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, cfg["width"])
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, cfg["height"])
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        for _ in range(cfg.get("warmup_frames", 5)):
            self.cap.read()

        self.frame = None
        self.stamp = 0.0
        self.count = 0
        self.fps = 0.0
        self._lock = threading.Lock()
        self._alive = True
        self._t = threading.Thread(target=self._loop, daemon=True)
        self._t.start()

    def _loop(self):
        t_last = time.time()
        n = 0
        while self._alive:
            ok, frame = self.cap.read()
            if not ok:
                time.sleep(0.005)
                continue
            if self.flip:
                frame = cv2.rotate(frame, cv2.ROTATE_180)

            with self._lock:
                self.frame = frame
                self.stamp = time.time()
                self.count += 1

            n += 1
            now = time.time()
            if now - t_last >= 1.0:
                self.fps = n / (now - t_last)
                n = 0
                t_last = now

    def read(self):
        """取最新一帧。返回 (frame, 时间戳)；还没有帧时返回 (None, 0)。"""
        with self._lock:
            if self.frame is None:
                return None, 0.0
            return self.frame.copy(), self.stamp

    def set_exposure(self, value):
        """部分 UVC 相机支持手动曝光，不支持就静默失败。"""
        self.cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)
        self.cap.set(cv2.CAP_PROP_EXPOSURE, value)

    def close(self):
        self._alive = False
        time.sleep(0.05)
        try:
            self.cap.release()
        except Exception:
            pass
