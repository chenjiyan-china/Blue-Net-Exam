#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""协议自测：不需要任何硬件，用内存管道模拟两端

运行: python test_protocol.py
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "pi"))
sys.path.insert(0, os.path.join(HERE, "..", "sim"))

from serial_link import (SerialLink, build_frame, parse_line,
                         checksum, make_fake_pair)   # noqa: E402
from stm32_sim import McuSim                        # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, extra))


def test_codec():
    print("\n[1] 帧编解码")
    f = build_frame("GRAB", 7, ["120.5", "45.0", "30.0", "R"])
    print("     ", f)
    m = parse_line(f)
    check("可解析", m is not None)
    check("类型", m.type == "GRAB", m.type)
    check("序号", m.seq == "7", m.seq)
    check("参数", m.fields == ["120.5", "45.0", "30.0", "R"], str(m.fields))

    bad = f.replace(b"GRAB", b"GRAC")     # 改内容但不改校验
    check("坏校验被拒", parse_line(bad) is None)

    check("噪声被拒", parse_line(b"hello world\n") is None)

    # 校验值手算复核
    body = b"PASS,3"
    check("XOR 校验值", checksum(body) == (ord("P") ^ ord("A") ^ ord("S")
                                           ^ ord("S") ^ ord(",") ^ ord("3")))


def test_link():
    print("\n[2] 双向收发 + ACK")
    a, b = make_fake_pair()
    pi = SerialLink(a)
    mcu = McuSim(b, verbose=False)
    mcu.start()
    try:
        ok, seq = pi.send_reliable("TGT", "R", "B")
        check("TGT 收到 ACK", ok, "seq=%d" % seq)
        time.sleep(0.05)
        got = [m for m in mcu.received if m.type == "TGT"]
        check("MCU 收到 TGT", len(got) == 1, str(got))

        # MCU -> Pi
        mcu.stop_disc(3)
        time.sleep(0.05)
        msgs = pi.poll()
        stops = [m for m in msgs if m.type == "STOP"]
        check("Pi 收到 STOP", len(stops) == 1, str(stops))
        if stops:
            check("STOP 工位号", stops[0].field(0) == "3", stops[0].field(0))
            pi.ack(stops[0].seq)
    finally:
        mcu.stop()


def test_retry():
    print("\n[3] 丢包重传")
    a, b = make_fake_pair()
    pi = SerialLink(a, ack_timeout=0.15, retries=3)
    mcu = McuSim(b, verbose=False)
    mcu.start()
    try:
        mcu.drop_next = 1                  # 第一帧故意不 ACK
        ok, seq = pi.send_reliable("GRAB", "100", "50", "30", "R")
        check("重传后成功", ok, "seq=%d retry=%d" % (seq, pi.stats["retry"]))
        check("确实重传过", pi.stats["retry"] >= 1, str(pi.stats))
    finally:
        mcu.stop()


def test_timeout():
    print("\n[4] 对方不在线时的超时")
    a, b = make_fake_pair()
    pi = SerialLink(a, ack_timeout=0.1, retries=1)
    t0 = time.time()
    ok, seq = pi.send_reliable("PASS")
    dt = time.time() - t0
    check("超时返回失败", not ok, "耗时 %.2fs" % dt)
    check("耗时合理", 0.15 < dt < 0.6, "%.2fs" % dt)


def test_link_alive():
    print("\n[5] 心跳与链路检测")
    a, b = make_fake_pair()
    pi = SerialLink(a, dead_timeout=0.3)
    mcu = McuSim(b, verbose=False)
    mcu.start()
    try:
        time.sleep(0.65)                   # MCU 每 0.5s 发一次 HB
        pi.poll()
        check("链路存活", pi.link_alive(), "last_rx=%.2fs前"
              % (time.time() - pi.last_rx))
    finally:
        mcu.stop()
    time.sleep(0.5)
    pi.poll()
    check("断链被检测", not pi.link_alive())


def main():
    print("=" * 56)
    print(" 串口协议自测（纯软件，无需硬件）")
    print("=" * 56)
    test_codec()
    test_link()
    test_retry()
    test_timeout()
    test_link_alive()
    print("\n" + "=" * 56)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 56)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
