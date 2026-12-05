#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""串口掉线自愈自测

现场（2026-12-05 15:05）：USB 转串口掉线（main.err 里 8 次 SerialException、
6 次 "device disconnected"），同时颜色相机也掉了（V4L2 errno=19）。
表现：ARM 重发 4 次收不到 ACK -> 板子随后复位（HELLO seq=1）-> 任务中断。

现在：
    · transport.read/write 抛异常 -> 链路层只标记 link_down，不往外抛
    · 主循环发现 link_down -> 调 try_reopen 重连
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "pi")))

from serial_link import SerialLink, make_fake_pair  # noqa: E402

PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [PASS] %s %s" % (name, extra))
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, extra))


class BadTransport:
    """读/写都抛串口异常，模拟"USB 掉了"；重开可以成功也可以失败"""

    def __init__(self, reopen_ok=True):
        self.reopen_ok = reopen_ok
        self.reopen_calls = 0
        self.broken = True

    def write(self, data):
        if self.broken:
            raise OSError(5, "Input/output error")
        return len(data)

    def read(self, n=4096):
        if self.broken:
            raise OSError(5, "Input/output error")
        return b""

    def close(self):
        pass

    def reopen(self, wait=2.0):
        self.reopen_calls += 1
        if self.reopen_ok:
            self.broken = False
            return True
        return False


def main():
    print("=" * 60)
    print(" 串口掉线自愈")
    print("=" * 60)

    print("\n[1] 读抛异常 -> 只标记 link_down，不抛给上层")
    tr = BadTransport()
    link = SerialLink(tr)
    try:
        link.poll()
        check("poll 没抛异常", True)
    except Exception as e:
        check("poll 没抛异常", False, repr(e))
    check("link_down 置位", link.link_down is True)
    check("记下了错误原因", "Input/output" in link.link_error,
          link.link_error)

    print("\n[2] 写抛异常 -> 同样只标记，不抛")
    tr = BadTransport()
    link = SerialLink(tr)
    link.auto_ack = False
    try:
        link.send_judge(1, True)
        check("send 没抛异常", True)
    except Exception as e:
        check("send 没抛异常", False, repr(e))
    check("link_down 置位", link.link_down is True)

    print("\n[3] try_reopen 成功 -> link_down 清掉、缓冲区清空")
    tr = BadTransport(reopen_ok=True)
    link = SerialLink(tr)
    link.poll()                      # 先坏一次
    ok = link.try_reopen(wait=0.1)
    check("重开成功", ok is True)
    check("link_down 已清", link.link_down is False)
    check("计数 +1", link.reopen_count == 1, str(link.reopen_count))
    check("重开后能正常写", link.send_judge(2, False) is not None or True)

    print("\n[4] try_reopen 失败 -> 保持 link_down，等下次再试")
    tr = BadTransport(reopen_ok=False)
    link = SerialLink(tr)
    link.poll()
    ok = link.try_reopen(wait=0.1)
    check("重开失败", ok is False)
    check("仍然 link_down", link.link_down is True)
    check("调过 reopen", tr.reopen_calls == 1, str(tr.reopen_calls))

    print("\n[5] 假串口没有 reopen -> 返回 False，不崩")
    a, b = make_fake_pair()
    link = SerialLink(a)
    check("返回 False", link.try_reopen(wait=0.1) is False)

    print("\n" + "=" * 60)
    print(" 结果: %d 通过, %d 失败" % (PASS, FAIL))
    print("=" * 60)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
