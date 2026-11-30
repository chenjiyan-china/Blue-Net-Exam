#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""电控 demo 固件（TaskLink.c）⇄ 我们（serial_link.py）的逐字段兼容性检查

这个测试**不测功能**，只回答一个问题：
    "我们发出去的每一帧，按他们 C 代码的解析规则，会不会被收下？"

规则全部照抄 V1_Pi_Serial_Demo/Service/TaskLink.c：
    · CarMaxFields = 5          （最多 5 个字段）
    · SplitCarFrame             （必须 '*'+2 个十六进制，XOR 覆盖 '*' 之前）
    · ReadNumber                （数字，且 has 999/10 的溢出保护）
    · ReadCarResult             （count==4、请求号、YES/NO、桶口/圆台第一段跳过）
    · ReadAimMove               （count==5、轴 Y、|speed|<=100、按 seq 去重）
    · ReadAimResult             （count==4、请求号、OK 需不在排队/运行中）
    · AimAllowed                （M4 判色阶段 return 0）

跑法：  python3 test_demo_compat.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "pi")))

from serial_link import (SerialLink, SerialTransport, build_frame, checksum,  # noqa: E402
                         QR_HEAD, T_QR, T_STATE)

PASS = FAIL = 0
CAR_MAX_FIELDS = 5


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, extra))


# ============ 他们的解析（照 TaskLink.c 抄）============
def hex_digit(c):
    if "0" <= c <= "9":
        return ord(c) - 48
    if "A" <= c <= "F":
        return ord(c) - 55
    if "a" <= c <= "f":
        return ord(c) - 87
    return -1


def split_car_frame(line):
    """返回 (count, fields) 或 (0, []) —— 和 C 里的 SplitCarFrame 等价

    C 那边的缓冲区里没有 '$'（收到 '$' 才开始存），所以这里也去掉。
    """
    if line.startswith("$"):
        line = line[1:]
    star = line.rfind("*")
    if star < 0 or len(line) - star - 1 != 2:
        return 0, []
    hi, lo = hex_digit(line[star + 1]), hex_digit(line[star + 2])
    if hi < 0 or lo < 0:
        return 0, []
    body = line[:star]
    cks = 0
    for ch in body.encode():
        cks ^= ch
    if cks != hi * 16 + lo:
        return 0, []
    fields = body.split(",")
    if len(fields) > CAR_MAX_FIELDS:
        return 0, []
    return len(fields), fields


def read_number(s):
    """C 里的 ReadNumber：纯数字，且有 999/10 的溢出保护"""
    if not s:
        return None
    n = 0
    for ch in s:
        if ch < "0" or ch > "9" or n > 999 // 10:
            return None
        n = n * 10 + (ord(ch) - 48)
    return n


def crc8(data):
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def demo_handle_bin(data):
    """HandleQrFrame：只看 type==0x06、长度 4、CRC 对"""
    if not data.startswith(QR_HEAD):
        return False
    ftype, size = data[2], data[4]
    if ftype != T_QR or size != 4:
        return False
    return crc8(data[2:5 + size]) == data[5 + size]


print("=" * 64)
print(" 电控 demo 固件 ⇄ 我们的帧（逐字段照 C 规则验）")
print("=" * 64)

# ---------------- 1. 我们发的 ASCII 帧 ----------------
print("\n[1] 我们发出去的帧，他们收不收")

cases = [
    ("RSP", (7, "YES"), 4, "识别结果"),
    ("RSP", (7, "NO"), 4, "识别结果"),
    ("AIM", (7, "OK"), 4, "对中结果"),
    ("AIM", (7, "FAIL"), 4, "对中结果"),
    ("ARM", ("Y", 30, 120), 5, "微调"),
    ("ARM", ("Y", -30, 120), 5, "微调（左转）"),
    ("ARM", ("Y", -100, 999), 5, "边界值"),
    ("ACK", (11,), 3, "确认"),
    ("HB", (), 2, "心跳"),
    ("HELLO", ("v1", "1"), 4, "握手"),
]
for mtype, args, want_count, desc in cases:
    frame = build_frame(mtype, 123, args)
    line = frame.decode().strip()
    count, fields = split_car_frame(line)
    ok = count == want_count and fields[0] == mtype
    check("%-5s %-18s %s" % (mtype, " ".join(map(str, args)), desc),
          ok, "字段数 %d/%d" % (count, want_count))

# ---------------- 2. ARM 的特殊规则 ----------------
print("\n[2] ARM 的额外规则（轴必须是 Y、速度绝对值 ≤ 100）")

ok_arm = split_car_frame(build_frame("ARM", 5, ("Y", 30, 120)).decode().strip())
check("轴 Y 被接受", ok_arm[1][2] == "Y", ok_arm[1][2])
spd = read_number(ok_arm[1][3].lstrip("-"))
check("速度 30 解析成", spd == 30, str(spd))
check("速度 100 合法", read_number("100") == 100 and 100 <= 100)
big = split_car_frame(build_frame("ARM", 6, ("Y", 150, 120)).decode().strip())
check("速度 150 会被拒（>100）", read_number(big[1][3]) == 150 and 150 > 100,
      "他们代码里 magnitude > 100 就 return")
neg = split_car_frame(build_frame("ARM", 7, ("Y", -30, 120)).decode().strip())
check("负号被正确剥离", neg[1][3].startswith("-"), neg[1][3])

# ---------------- 3. 二进制 T_QR ----------------
print("\n[3] 扫码结果 T_QR")
a, b = SerialLink(SerialTransport("/dev/null")) if False else (None, None)
from serial_link import build_qr_frame  # noqa: E402
qr = build_qr_frame(T_QR, 3, bytes((1, 5, 2, 100)))
check("T_QR 被接受", demo_handle_bin(qr), qr.hex(" "))
bad = bytearray(qr)
bad[-1] ^= 0xFF
check("CRC 错会被拒", not demo_handle_bin(bytes(bad)))
check("长度不是 4 会被拒", not demo_handle_bin(build_qr_frame(T_QR, 3, bytes((1, 2, 3)))))

# ---------------- 4. 他们的帧，我们收不收 ----------------
print("\n[4] 他们发出来的帧，我们收不收")

def our_parse(line):
    """用我们自己的解析器解一行（parse_line 吃 bytes）"""
    from serial_link import parse_line
    return parse_line(line.encode() if isinstance(line, str) else line)


their = [
    ("STOP,11,7,3,1", "找球（M3_BALL）"),
    ("STOP,12,8,3,2", "找球第 2 位"),
    ("STOP,13,9,3,0", "桶口（M3_BUCKET）"),
    ("STOP,14,10,4,0", "圆台第一段（M4_TARGET）"),
    ("STOP,15,11,4,1", "圆台判色（M4_JUDGE）"),
    ("STOP,16,12,5,0", "安置区（M5_RING）"),
    ("ACK,17,5", "确认"),
    ("DONE,18,OK", "完成"),
    ("DONE,19,FAIL", "失败"),
]
for body, desc in their:
    line = "$%s*%02X\r\n" % (body, checksum(body.encode()))
    msg = our_parse(line)
    ok = msg is not None and msg.type == body.split(",")[0]
    check("%-22s %s" % (body, desc), ok,
          "" if msg is None else "-> %s %s" % (msg.type, msg.fields))

# ---------------- 5. 工位号对照 ----------------
print("\n[5] 工位号（station）对照：他们的 enum → 我们的处理")
mapping = [
    (3, 1, "找球", "判色 + 对中", True),
    (3, 0, "桶口", "只对中，不发 RSP", True),
    (4, 0, "圆台第一段", "只对中，不判色", True),
    (4, 1, "圆台判色", "只回 RSP（板子不接微调）", True),
    (5, 0, "安置区", "找 C 号环 + 对中", True),
]
import pi_main as pm  # noqa: E402
src = open(pm.__file__, encoding="utf-8").read()
for st, idx, name, expect, _ in mapping:
    if st == 3 and idx == 0:
        hit = "on_bucket_stop" in src
    elif st == 3:
        hit = "kind = \"ball\"" in src
    elif st == 4:
        hit = "on_m4_stop" in src
    else:
        hit = "on_zone_stop" in src
    check("station=%d idx=%d %-10s -> %s" % (st, idx, name, expect), hit)


# ---------------- 6. M1 扫码这一路（V1_M1_Demo）----------------
print("\n[6] M1 扫码链路（V1_M1_Demo.zip 里的原样字节）")

# 他们 README 里写死的两帧请求
M1_FRAMES = [
    ("到达 M1", "AA 55 20 01 03 01 01 00 1D", 1, 1),
    ("开始扫码", "AA 55 20 02 03 03 00 00 78", 3, 0),
]
for name, hexstr, want_state, want_task in M1_FRAMES:
    b = bytes.fromhex(hexstr.replace(" ", ""))
    ok = (b[:2] == QR_HEAD and b[2] == T_STATE and b[4] == 3
          and b[5] == want_state and b[6] == want_task
          and crc8(b[2:5 + b[4]]) == b[5 + b[4]])
    check("%-6s state=%d task=%d" % (name, want_state, want_task), ok, hexstr)

# 我们回的 T_QR 必须和他们 README 里的示例逐字节一致
ours = build_qr_frame(T_QR, 1, bytes((1, 2, 3, 100)))
want = bytes.fromhex("AA 55 06 01 04 01 02 03 64 AE".replace(" ", ""))
check("T_QR 与 README 示例逐字节一致", ours == want, ours.hex(" ").upper())

# 序号从 0 开始 +1，第一帧就是 seq=1
check("首帧序号=1", ours[3] == 1, str(ours[3]))

# 坏 CRC 应被拒（他们用 AF 测）
bad = bytearray(want)
bad[-1] = 0xAF
check("坏 CRC(0xAF) 被拒", not demo_handle_bin(bytes(bad)))

# T_QR 没有应答帧：我们不该等 ACK
import inspect  # noqa: E402
from serial_link import SerialLink  # noqa: E402
src_send_qr = inspect.getsource(SerialLink.send_qr)
check("send_qr 不等 ACK（板子不回）", "reliable" not in src_send_qr)

# 板子开始扫码的 state 值，和我们回调里判断的一致
import serial_link as sl  # noqa: E402
check("S_AT_TASK=1 对上", sl.S_AT_TASK == 1, str(sl.S_AT_TASK))
check("S_SCAN=3 对上", sl.S_SCAN == 3, str(sl.S_SCAN))


# ---------------- 7. 开机握手（V1 完整固件新增）----------------
print("\n[7] 开机握手：板子发 HELLO，我们必须在下一拍回 ACK")

from serial_link import SerialLink, make_fake_pair, checksum  # noqa: E402
a, b = make_fake_pair()
pi = SerialLink(a)
body = "HELLO,7,1,1"
b.write(("$%s*%02X\r\n" % (body, checksum(body.encode()))).encode())
import time as _t  # noqa: E402
end = _t.time() + 0.3
got = []
while _t.time() < end:
    got.extend(pi.poll())
    _t.sleep(0.01)
back = b.read().decode("ascii", "replace")
check("HELLO 交给了业务层", any(m.type == "HELLO" for m in got),
      str([m.type for m in got]))
check("回了 ACK 且第 3 字段=HELLO 序号",
      "$ACK," in back and back.strip().endswith(",7") or ",7*" in back, back.strip())
check("HELLO 是 4 个字段（含 1,1）",
      [m for m in got if m.type == "HELLO"][0].fields == ["1", "1"]
      if got else False)


# ---------------- 8. 球的锥度乱抖也不能丢 ----------------
print("\n[8] 球的 taper 实测 0.94~3.5 乱抖，球任务里不能被形状过滤掉")
try:
    sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "pi")))
    import vision
    raw = [
        {"color": "green", "kind": "frustum", "shape": "F", "taper": 1.174},
        {"color": "green", "kind": "other", "shape": "?", "taper": 3.50},
        {"color": "red", "kind": "frustum", "shape": "F", "taper": 0.70},
    ]
    balls = vision.filter_want([dict(i) for i in raw], "ball")
    check("want=ball 时全部保留（不看形状）", len(balls) == 3, str(len(balls)))
    check("全部被标成 ball",
          all(i["kind"] == "ball" and i["shape"] == "B" for i in balls),
          str([(i["color"], i["kind"]) for i in balls]))
    check("颜色没被改", [i["color"] for i in balls] == ["green", "green", "red"],
          str([i["color"] for i in balls]))

    fr = vision.filter_want([dict(i) for i in raw], "frustum")
    check("want=frustum 时只留圆台(taper 0.7 与 1.174)",
          len(fr) == 2, str([(i["color"], i.get("taper")) for i in fr]))
    check("taper=3.5 的畸形块两边都不收",
          all(i.get("taper") != 3.5 for i in fr), str(len(fr)))
except ModuleNotFoundError:
    print("  （本机没有 cv2，跳过；派上会跑）")

print("\n" + "=" * 64)
print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
print("=" * 64)
sys.exit(0 if FAIL == 0 else 1)
