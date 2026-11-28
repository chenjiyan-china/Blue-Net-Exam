#!/bin/bash
# 断电前请先跑这个（能 ssh 上去的时候）
#
#   bash safe_off.sh          # 刷盘 + 关机（推荐，最安全）
#   bash safe_off.sh --sync   # 只刷盘，不关机（马上要拔电源时用）
#
# 为什么：ext4 每 5 秒才真正把数据写到卡上，直接拔电可能丢掉
# "已写入但还没落盘"的那几 MB，最坏会把文件系统搞坏、开不了机。
# sync 一下只是几毫秒，能把这些数据全部落盘。

set -u

echo "[safe_off] 正在刷盘 ……"
sync
sync
sync
echo "[safe_off] 已经落盘 ✅"

if [ "${1:-}" = "--sync" ]; then
    echo "[safe_off] 只刷盘，不关机。可以拔电了。"
    exit 0
fi

echo "[safe_off] 3 秒后关机（Ctrl+C 取消）"
sleep 3
sudo poweroff
