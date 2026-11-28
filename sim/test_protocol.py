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

from serial_link import (SerialLink, Message, build_frame, parse_line,
                         checksum, build_result_fields,
                         make_fake_pair)                # noqa: E402
from stm32_sim import McuSim, parse_result              # noqa: E402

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


def test_rsp():
    print("\n[6] RSP 多点结果帧")
    fields = build_result_fields(16, "OK", [
        ("R", 120.5, 45.0, 34.4, 95),
        ("B", 80.0, 50.5, 34.4, 88),
    ])
    m = Message("RSP", "41", [str(x) for x in fields])
    r = parse_result(m)
    check("能解析", r is not None)
    check("请求号回传", r and r["req_seq"] == 16, str(r and r["req_seq"]))
    check("结果码", r and r["code"] == "OK", str(r and r["code"]))
    check("条数", r and len(r["items"]) == 2, str(r and len(r["items"])))
    if r:
        check("坐标 0.1mm 精度", abs(r["items"][0][1] - 120.5) < 0.06,
              str(r["items"][0][1]))
        check("颜色", r["items"][1][0] == "B", r["items"][1][0])

    # 走一遍真实链路
    a, b = make_fake_pair()
    pi = SerialLink(a)
    mcu = McuSim(b, verbose=False)
    mcu.start()
    try:
        ok, _ = pi.send_result(7, "OK", [("G", 100.0, 20.0, 34.4, 90)])
        time.sleep(0.05)
        check("链路送达", ok and len(mcu.results) == 1, str(mcu.results))
        if mcu.results:
            check("送达内容", mcu.results[0]["req_seq"] == 7)
    finally:
        mcu.stop()

    # 空结果（没识别到）
    f2 = build_result_fields(8, "EMPTY", [])
    r2 = parse_result(Message("RSP", "42", [str(x) for x in f2]))
    check("EMPTY 帧可解析", r2 is not None and len(r2["items"]) == 0)


def test_dedup():
    print("\n[7] 重传去重（同一 seq 只执行一次）")
    a, b = make_fake_pair()
    pi = SerialLink(a)
    f = build_frame("STOP", 5, ["1"])
    a.rx.extend(f + f)              # 同一帧收到两次（模拟重传）
    msgs = pi.poll()
    stops = [m for m in msgs if m.type == "STOP"]
    check("只交付一次", len(stops) == 1, str(stops))
    check("重复被计数", pi.stats["dup"] == 1, str(pi.stats["dup"]))


def test_resync():
    print("\n[8] 粘包/截断后重同步")
    a, b = make_fake_pair()
    pi = SerialLink(a)
    good = build_frame("STOP", 6, ["2"])
    a.rx.extend(b"$STOP,5" + good)   # 半截帧 + 完整帧（行里出现两个 '$'）
    msgs = pi.poll()
    stops = [m for m in msgs if m.type == "STOP"]
    check("粘连后仍能解出好帧", len(stops) == 1, str(stops))
    if stops:
        check("解出的是完整帧", stops[0].field(0) == "2", stops[0].field(0))


def test_hb_thread():
    print("\n[9] 阻塞发送期间心跳不停")
    a, b = make_fake_pair()          # 没有对端 ACK，send_reliable 会阻塞
    pi = SerialLink(a, ack_timeout=0.2, retries=3, hb_period=0.2)
    pi.start_heartbeat()
    time.sleep(0.05)
    try:
        before = a.tx.count(b"$HB")
        ok, _ = pi.send_reliable("PASS")      # 阻塞约 0.8s
        after = a.tx.count(b"$HB")
        check("阻塞期间仍在发心跳", after > before, "%d -> %d" % (before, after))
        check("发送确实超时", not ok)
    finally:
        pi.stop_heartbeat()


def test_place():
    print("\n[10] PLACE 放球点（排爆桶）")
    a, b = make_fake_pair()
    pi = SerialLink(a)
    mcu = McuSim(b, verbose=False)
    mcu.start()
    try:
        ok, _ = pi.send_place(3, 215.0, -40.5, 65.0, 88)
        time.sleep(0.05)
        check("送达", ok and len(mcu.places) == 1, str(mcu.places))
        if mcu.places:
            p = mcu.places[0]
            check("请求号回传", p["req_seq"] == 3, str(p["req_seq"]))
            check("坐标 0.1mm 精度",
                  abs(p["x"] - 215.0) < 0.06 and abs(p["y"] + 40.5) < 0.06
                  and abs(p["z"] - 65.0) < 0.06, str(p))
            check("可信度", p["conf"] == 88, str(p["conf"]))
        # 桶不进 RSP 抓取列表
        pi.send_result(3, "EMPTY", [])
        time.sleep(0.05)
        check("EMPTY 结果不带桶", mcu.results and mcu.results[-1]["code"] == "EMPTY",
              str(mcu.results[-1] if mcu.results else None))
    finally:
        mcu.stop()


def test_clear():
    print("\n[11] CLEAR 安置区清场点（先把环里小球拱出去）")
    a, b = make_fake_pair()
    pi = SerialLink(a)
    mcu = McuSim(b, verbose=False)
    mcu.start()
    try:
        ok, _ = pi.send_clear(5, 180.0, 95.0, 12.0, 77)
        time.sleep(0.05)
        check("送达", ok and len(mcu.clears) == 1, str(mcu.clears))
        if mcu.clears:
            p = mcu.clears[0]
            check("请求号回传", p["req_seq"] == 5, str(p["req_seq"]))
            check("坐标 0.1mm 精度",
                  abs(p["x"] - 180.0) < 0.06 and abs(p["y"] - 95.0) < 0.06
                  and abs(p["z"] - 12.0) < 0.06, str(p))
            check("可信度", p["conf"] == 77, str(p["conf"]))
        # CLEAR 和 PLACE 互不混淆
        pi.send_place(6, 181.0, 96.0, 10.0, 70)
        time.sleep(0.05)
        check("PLACE 不串到 CLEAR 里", len(mcu.clears) == 1 and len(mcu.places) == 1,
              "clears=%d places=%d" % (len(mcu.clears), len(mcu.places)))
    finally:
        mcu.stop()


def test_judge():
    print("\n[12] V1 短回包 RSP,seq,req,YES/NO")
    a, b = make_fake_pair()
    pi = SerialLink(a)
    mcu = McuSim(b, verbose=False)
    mcu.start()
    try:
        ok, _ = pi.send_judge(7, True)
        time.sleep(0.05)
        check("YES 送达并收到 ACK", ok)
        check("板子解析成 YES",
              mcu.results and mcu.results[-1].get("answer") == "YES",
              str(mcu.results[-1] if mcu.results else None))
        ok, _ = pi.send_judge(8, False)
        time.sleep(0.05)
        check("NO 送达", ok)
        check("板子解析成 NO",
              mcu.results and mcu.results[-1].get("answer") == "NO",
              str(mcu.results[-1] if mcu.results else None))
        # 帧里只有 4 个字段（板子 CarMaxFields=4）
        frame = build_frame("RSP", 51, (7, "YES"))
        check("帧就是 4 个字段", frame.count(b",") == 3, frame.decode().strip())
    finally:
        mcu.stop()


def test_qr_binary():
    print("\n[13] V1 扫码：二进制帧构造与接收")
    from serial_link import (T_QR, T_STATE, S_AT_TASK, S_SCAN,
                             build_qr_frame, build_qr_payload, crc8)
    # 和电控文档里的示例逐字节比对
    got = build_qr_frame(T_QR, 3, build_qr_payload(1, 5, 2, 100))
    want = bytes.fromhex("AA550603040105026 4FF".replace(" ", ""))
    check("T_QR 帧与文档一致", got == want,
          "%s vs %s" % (got.hex(" ").upper(), want.hex(" ").upper()))

    # 板子发的两条 T_STATE 能被解析
    a, b = make_fake_pair()
    link = SerialLink(a)
    got_states = []
    link.on_state = lambda st, arg: got_states.append((st, arg))
    b.write(build_qr_frame(T_STATE, 1, bytes([S_AT_TASK, 1, 0]))
            + build_qr_frame(T_STATE, 2, bytes([S_SCAN, 0, 0])))
    link.poll()
    check("两条状态都收到", len(got_states) == 2, str(got_states))
    check("S_AT_TASK 参数=1", got_states and got_states[0] == (S_AT_TASK, 1),
          str(got_states[:1]))
    check("S_SCAN 参数=0", got_states and got_states[1] == (S_SCAN, 0),
          str(got_states[1:2]))

    # 坏 CRC 的帧要被丢掉
    bad = bytearray(build_qr_frame(T_STATE, 3, bytes([S_SCAN, 0, 0])))
    bad[-1] ^= 0xFF
    link2 = SerialLink(make_fake_pair()[0])
    seen = []
    link2.on_state = lambda st, arg: seen.append(st)
    link2.tr.write(bytes(bad))
    link2.poll()
    check("坏 CRC 被丢弃", not seen, str(seen))
    check("CRC8 多项式正确", crc8(bytes([0x06, 0x03, 0x04, 0x01, 0x05, 0x02, 0x64]))
          == 0xFF)


def test_mixed_stream():
    print("\n[14] 二进制 + ASCII 混在同一条线上")
    from serial_link import T_STATE, S_SCAN, build_qr_frame
    a, b = make_fake_pair()
    link = SerialLink(a)
    states = []
    link.on_state = lambda st, arg: states.append(st)
    # 中间还夹了垃圾字节
    stream = (b"\x00\x13junk"
              + build_qr_frame(T_STATE, 9, bytes([S_SCAN, 0, 0]))
              + b"\x07"
              + build_frame("DONE", 13, ("OK",)))
    b.write(stream)
    msgs = link.poll()
    check("二进制帧没打乱 ASCII 解析",
          len(msgs) == 1 and msgs[0].type == "DONE", str(msgs))
    check("二进制状态也收到了", states == [S_SCAN], str(states))


def test_arm():
    print("\n[15] ARM 指令：转云台 → 板子回 DONE")
    a, b = make_fake_pair()
    pi = SerialLink(a)
    mcu = McuSim(b, verbose=False)
    mcu.start()
    try:
        ok, _ = pi.send_arm("Y", 30, 120)
        time.sleep(0.05)
        check("ARM 送达并收到 ACK", ok)
        check("板子收到指令", len(mcu.arms) == 1, str(mcu.arms))
        if mcu.arms:
            arm = mcu.arms[0]
            check("轴/速度/时长都对",
                  arm["axis"] == "Y" and arm["speed"] == 30 and arm["ms"] == 120,
                  str(arm))
        done = pi.wait_done(timeout=1.0)
        check("等到 DONE", done)
        # 负速度也要能传
        pi.send_arm("Y", -30, 60)
        time.sleep(0.05)
        check("负速度不乱码",
              len(mcu.arms) == 2 and mcu.arms[1]["speed"] == -30,
              str(mcu.arms[1:]))
    finally:
        mcu.stop()


def test_aim():
    print("\n[16] AIM：对中结果和识别结果分开")
    a, b = make_fake_pair()
    pi = SerialLink(a)
    mcu = McuSim(b, verbose=False)
    mcu.start()
    try:
        ok, _ = pi.send_judge(11, True)
        time.sleep(0.03)
        ok2, _ = pi.send_aim(11, True)
        time.sleep(0.05)
        check("RSP + AIM 都送达", ok and ok2)
        check("板子收到 RSP YES",
              mcu.results and mcu.results[-1].get("answer") == "YES",
              str(mcu.results[-1] if mcu.results else None))
        check("板子收到 AIM OK",
              mcu.aims and mcu.aims[-1]["result"] == "OK",
              str(mcu.aims[-1] if mcu.aims else None))
        check("两个请求号对得上",
              mcu.aims[-1]["req_seq"] == 11 and mcu.results[-1]["req_seq"] == 11,
              "%s / %s" % (mcu.results[-1], mcu.aims[-1]))
        # AIM FAIL 也要能传
        pi.send_aim(12, False)
        time.sleep(0.05)
        check("AIM FAIL 传得过来",
              mcu.aims[-1]["result"] == "FAIL", str(mcu.aims[-1]))
        # 字段数：AIM 是 4 个（类型、帧序号、请求号、结果）
        frame = build_frame("AIM", 60, (11, "OK"))
        check("AIM 是 4 个字段", frame.count(b",") == 3, frame.decode().strip())
    finally:
        mcu.stop()


def main():
    print("=" * 56)
    print(" 串口协议自测（纯软件，无需硬件）")
    print("=" * 56)
    test_codec()
    test_link()
    test_retry()
    test_timeout()
    test_link_alive()
    test_rsp()
    test_dedup()
    test_resync()
    test_hb_thread()
    test_place()
    test_clear()
    test_judge()
    test_qr_binary()
    test_mixed_stream()
    test_arm()
    test_aim()
    print("\n" + "=" * 56)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 56)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
