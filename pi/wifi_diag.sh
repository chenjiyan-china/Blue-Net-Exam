#!/bin/bash
# 派连不上热点时，在派上（键盘+屏幕，或者 ssh 能用的时候）跑这个
#
#   bash wifi_diag.sh
#
# 它只读不写，把"为什么连不上"需要的证据一次全打出来。

set -u
echo "===== 1. 网卡与驱动 ====="
ip -brief link | head -5
iw dev 2>/dev/null | head -20 || echo "没有 iw 命令"

echo
echo "===== 2. 有没有被 rfkill 关掉 ====="
rfkill list 2>/dev/null || echo "(没有 rfkill)"

echo
echo "===== 3. 国家码（中国才能用 1-13 信道）====="
iw reg get 2>/dev/null | head -6

echo
echo "===== 4. 附近能扫到哪些热点（重点看你的名字在不在）====="
if command -v nmcli >/dev/null 2>&1; then
    nmcli -f SSID,SIGNAL,FREQ,SECURITY dev wifi list --rescan yes 2>/dev/null | head -20
else
    iwlist wlan0 scan 2>/dev/null | grep -E "ESSID|Frequency|Encryption" | head -30
fi

echo
echo "===== 5. 已保存的连接和状态 ====="
if command -v nmcli >/dev/null 2>&1; then
    nmcli -f NAME,TYPE,DEVICE,AUTOCONNECT connection show 2>/dev/null
    echo "--- 当前状态 ---"
    nmcli -f DEVICE,STATE,CONNECTION dev status 2>/dev/null
fi

echo
echo "===== 6. 最近一次失败的原因（journal 里搜）====="
journalctl -u NetworkManager -n 40 --no-pager 2>/dev/null \
    | grep -iE "fail|error|deauth|assoc|ssid|sae|handshake|timeout|not found" | tail -15 \
    || echo "(读不到 journal)"

echo
echo "===== 7. 无线接口的物理信息（6GHz 不支持是硬限制）====="
iw phy 2>/dev/null | grep -E "Band [0-9]|Frequencies" | head -8

echo
echo "===== 8. 有没有 USB 网卡 / 手机 USB 共享 ====="
ip -brief addr | grep -vE "^lo|wlan0"
lsusb 2>/dev/null | grep -iE "rndis|ethernet|tether" || echo "(没有 USB 网卡)"

echo
echo "===== 9. 供电与温度（顺便看一眼）====="
vcgencmd get_throttled 2>/dev/null
vcgencmd measure_temp 2>/dev/null
