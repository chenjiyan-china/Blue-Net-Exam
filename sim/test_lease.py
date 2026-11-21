#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""相机租约自测（不需要真相机）

运行: python test_lease.py
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "pi"))

from camera_lease import CameraLease        # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, extra))


class FakeCam:
    def __init__(self):
        self.n = 0
        self.released = False

    def read(self):
        self.n += 1
        time.sleep(0.004)
        return True, self.n

    def release(self):
        self.released = True


def make(settle=2, idle=15.0):
    cams = []

    def opener():
        c = FakeCam()
        cams.append(c)
        return c

    lease = CameraLease(opener=opener, settle=settle, idle_timeout=idle)
    return lease, cams


def test_warm_acquire():
    print("\n[1] 预热后立刻能取帧")
    lease, cams = make()
    try:
        t0 = time.time()
        lease.warm(uses=1)
        check("warm 不阻塞", time.time() - t0 < 0.1, "%.3fs" % (time.time() - t0))
        h = lease.acquire(wait_s=1.0)
        check("能拿到句柄", h is not None)
        ok, frame = h.read()
        check("能读到帧", ok and frame is not None, str(frame))
        h.release()
        check("相机还热着", lease.ready)
    finally:
        lease.release_now()


def test_reuse():
    print("\n[2] 第二个任务直接命中（不重开）")
    lease, cams = make()
    try:
        lease.warm(uses=3)
        h1 = lease.acquire(1.0)
        ok1, _ = h1.read()
        h1.release()
        time.sleep(0.05)
        h2 = lease.acquire(1.0)
        ok2, _ = h2.read()
        h2.release()
        check("两次都能读", ok1 and ok2)
        check("只开了一次相机", len(cams) == 1, "open=%d" % len(cams))
    finally:
        lease.release_now()


def test_idle_expire():
    print("\n[3] 空闲超时自动释放")
    lease, cams = make(idle=0.2)
    try:
        lease.warm(uses=1)
        h = lease.acquire(1.0)
        check("先就绪", h is not None)
        time.sleep(0.55)                 # 超过 0.2s 窗口
        check("已自动释放", not lease.ready)
        check("相机被 release", cams and cams[0].released)
        check("统计记了过期", lease.stats["expire"] >= 1, str(lease.stats))
    finally:
        lease.release_now()


def test_uses_multiplier():
    print("\n[4] uses 放宽空闲窗口")
    lease, cams = make(idle=0.2)
    try:
        lease.warm(uses=4)               # 窗口 = 0.2 × 4 = 0.8s
        lease.acquire(1.0)
        time.sleep(0.5)
        check("0.5s 时还热着", lease.ready)
        time.sleep(0.45)                 # 累计 0.95s
        check("0.95s 后已释放", not lease.ready)
    finally:
        lease.release_now()


def test_open_fail():
    print("\n[5] 打不开相机时不卡死")
    lease = CameraLease(opener=lambda: None, settle=2, idle_timeout=1.0)
    try:
        lease.warm(uses=1)
        h = lease.acquire(wait_s=0.5)
        check("返回 None", h is None)
        check("统计记了失败", lease.stats["open_fail"] == 1, str(lease.stats))
    finally:
        lease.release_now()


def main():
    print("=" * 56)
    print(" 相机租约自测（假相机，无需硬件）")
    print("=" * 56)
    test_warm_acquire()
    test_reuse()
    test_idle_expire()
    test_uses_multiplier()
    test_open_fail()
    print("\n" + "=" * 56)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 56)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
