#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
串口协议 Demo —— 用来给电控看「数据包到底长什么样」
====================================================

这个文件不依赖任何第三方库（接真实串口时才需要 pyserial）。

用法
----
1) 打印所有消息的样例 + 逐字节解析（不用接硬件）:
       python demo_protocol.py
       python demo_protocol.py --show

2) 模拟一段完整对话，看收发字节:
       python demo_protocol.py --sim

3) 接真实串口，发一条示例帧并打印收到的所有数据:
       python demo_protocol.py --port COM5          (Windows)
       python demo_protocol.py --port /dev/ttyUSB0  (Linux/Mac)
       python demo_protocol.py --port COM5 --send "GRAB,1,120.5,45.0,30.0,R"

4) 只监听（当串口助手用，把所有收到的字节按帧解析并打印）:
       python demo_protocol.py --port COM5 --listen

协议要点
--------
    帧:  $TYPE,seq,arg1,arg2,...*CC\r\n
    CC :  从 '$' 之后到 '*' 之前所有字符的 XOR，两位大写十六进制
"""
import argparse
import sys
import time

# ---------------------------------------------------------------- 编解码

START = "$"


def checksum(payload):
    c = 0
    for ch in payload:
        c ^= ord(ch)
    return c


def build(mtype, seq, *args):
    body = ",".join([mtype, str(seq)] + [str(a) for a in args])
    return ("$%s*%02X\r\n" % (body, checksum(body))).encode("ascii")


def parse(line):
    """返回 (type, seq, args) 或 None"""
    try:
        s = line.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    if not s.startswith("$") or "*" not in s:
        return None
    star = s.rfind("*")
    body = s[1:star]
    try:
        want = int(s[star + 1:], 16)
    except ValueError:
        return None
    if checksum(body) != want:
        return None
    parts = body.split(",")
    if len(parts) < 2:
        return None
    return parts[0], parts[1], parts[2:]


def hexdump(b):
    return " ".join("%02X" % x for x in b)


# ---------------------------------------------------------------- 展示

EXAMPLES = [
    # (说明, 方向, 帧)
    ("心跳",             "双向",   ("HB", 1,)),
    ("启动握手",         "Pi→板",  ("HELLO", 1, "1", "1")),
    ("扫码结果",         "Pi→板",  ("TASK", 40, "G", "D", "K")),
    ("请求停车",         "Pi→板",  ("HALT", 31, "QR")),
    ("已停稳",           "板→Pi",  ("HALTED", 32)),
    ("继续前进",         "Pi→板",  ("RESUME", 33)),
    ("任务目标",         "Pi→板",  ("TGT", 12, "R", "F")),
    ("小车到位",         "板→Pi",  ("ARRIVED", 10)),
    ("圆盘停稳(3号工位)", "板→Pi",  ("STOP", 14, "3")),
    ("抓取(基座坐标mm)",  "Pi→板",  ("GRAB", 16, "120.5", "45.0", "30.0", "R")),
    ("多点结果(3颗球)",    "Pi→板",  ("RSP", 41, "16", "1", "OK", "3",
                                     "R", "1205", "450", "344", "95",
                                     "B", "800", "505", "344", "88",
                                     "G", "1200", "510", "344", "71")),
    ("没识别到",         "Pi→板",  ("RSP", 42, "17", "1", "EMPTY", "0")),
    ("放球点(排爆桶)",    "Pi→板",  ("PLACE", 43, "17", "2100", "-2150", "650", "100")),
    ("放行(不抓)",        "Pi→板",  ("PASS", 22)),
    ("动作完成",         "板→Pi",  ("DONE", 18, "OK")),
    ("确认收到",         "双向",   ("ACK", 17, "16")),
    ("错误上报",         "双向",   ("ERR", 5, "3", "timeout")),
]


def show_all():
    print("=" * 78)
    print(" 协议帧样例")
    print("=" * 78)
    print("%-18s %-6s %-34s %s" % ("含义", "方向", "ASCII", "HEX"))
    print("-" * 78)
    for desc, direction, frame in EXAMPLES:
        f = build(*frame)
        ascii_part = f.decode("ascii").replace("\r", "\\r").replace("\n", "\\n")
        print("%-18s %-6s %-34s %s" % (desc, direction, ascii_part, hexdump(f)))
    print("-" * 78)

    print("\n" + "=" * 78)
    print(" 逐字节解析：$GRAB,16,120.5,45.0,30.0,R*??")
    print("=" * 78)
    f = build("GRAB", 16, "120.5", "45.0", "30.0", "R")
    body = f.decode().strip()[1:f.decode().strip().rfind("*")]
    print("  帧     : %r" % f)
    print("  十六进制: %s" % hexdump(f))
    print()
    print("  $            帧头")
    print("  GRAB         消息类型（抓取）")
    print("  16           序号（1~999 循环）")
    print("  120.5,45.0   机械臂基座坐标，单位 mm")
    print("  30.0         抓取高度 z，单位 mm")
    print("  R            颜色（R/G/B/Y/K）")
    print("  *%02X          校验：前面所有字符的 XOR" % checksum(body))
    print("  \\r\\n         帧尾（CR LF）")
    print()
    print("  校验示例: '%s'" % body)
    print("    XOR 逐字符 = 0x%02X" % checksum(body))
    print()
    print("  注意: 校验范围 **不含 $，不含 ***，也不含 \\r\\n")


def show_sim():
    """模拟一段对话，打印线上真实字节"""
    print("=" * 78)
    print(" 模拟对话：到位 → 停稳 → 抓取 → 完成")
    print("=" * 78)

    def line(who, frame):
        txt = frame.decode().replace("\r", "\\r").replace("\n", "\\n")
        print("  %-4s → %-40s [%s]" % (who, txt, hexdump(frame)))

    line("板", build("ARRIVED", 10))
    line("Pi", build("ACK", 11, "10"))
    line("Pi", build("TASK", 12, "G", "D", "K"))
    line("板", build("ACK", 13, "12"))
    line("Pi", build("TGT", 14, "R", "F"))
    line("板", build("ACK", 15, "14"))
    line("板", build("STOP", 16, "3"))
    line("Pi", build("ACK", 17, "16"))
    line("Pi", build("GRAB", 18, "120.5", "45.0", "30.0", "R"))
    line("板", build("ACK", 19, "18"))
    line("板", build("DONE", 20, "OK"))
    line("Pi", build("ACK", 21, "20"))
    print()
    print("  说明：每一条业务消息都要回 ACK；ACK 的第一个参数是被确认的序号。")
    print("        心跳（HB）不回复、不确认，每 500ms 发一次。")


# ---------------------------------------------------------------- 真实串口

def open_port(port, baud=115200):
    try:
        import serial
    except ImportError:
        print("需要 pyserial:  pip install pyserial")
        sys.exit(1)
    return serial.Serial(port, baud, timeout=0.05)


def send_one(port, text):
    """--send 模式：把用户给的字段拼成帧发出去"""
    parts = text.split(",")
    frame = build(parts[0], parts[1], *parts[2:])
    ser = open_port(port)
    print("发送: %r" % frame)
    print("HEX : %s" % hexdump(frame))
    ser.write(frame)
    ser.flush()
    print("等待回应 2 秒...")
    t0 = time.time()
    buf = b""
    while time.time() - t0 < 2.0:
        data = ser.read(256)
        if data:
            buf += data
            for line in buf.split(b"\n"):
                if line.strip():
                    print("  收到原始: %r" % line)
                    print("  解析    : %s" % (parse(line) or "校验失败/格式错误",))
            buf = b""
    ser.close()


def listen(port):
    ser = open_port(port)
    print("监听 %s @115200，Ctrl+C 退出" % port)
    buf = b""
    try:
        while True:
            data = ser.read(256)
            if not data:
                continue
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                raw = line + b"\n"
                parsed = parse(raw)
                print("原始: %-40r 解析: %s" % (raw, parsed))
    except KeyboardInterrupt:
        pass
    finally:
        ser.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true", help="打印所有帧样例（默认）")
    ap.add_argument("--sim", action="store_true", help="模拟一段对话")
    ap.add_argument("--port", help="真实串口，如 COM5 / /dev/ttyUSB0")
    ap.add_argument("--send", help='发送自定义帧，如 "GRAB,1,120.5,45.0,30.0,R"')
    ap.add_argument("--listen", action="store_true", help="只监听")
    args = ap.parse_args()

    if args.port and args.send:
        send_one(args.port, args.send)
    elif args.port and args.listen:
        listen(args.port)
    elif args.sim:
        show_sim()
    else:
        show_all()


if __name__ == "__main__":
    main()
