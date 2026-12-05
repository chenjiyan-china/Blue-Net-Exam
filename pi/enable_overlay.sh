#!/bin/bash
# 把树莓派根分区改成只读（Overlay FS）
#
#   sudo bash enable_overlay.sh          # 开启（改完要重启才生效）
#   sudo bash disable_overlay.sh         # 关闭
#
# 原理：/boot/firmware/cmdline.txt 开头加 overlayroot=tmpfs
#       （需要 overlayroot 包；开启后所有写操作进内存，断电不坏卡）
#
# ⚠️ 开启后：**重启前**在卡上改的任何东西都会丢（代码、配置、日志都一样）
#    要留东西就拷到 /boot/firmware（启动分区不受 overlay 影响）

set -e
CMDLINE=/boot/firmware/cmdline.txt
BAK=${CMDLINE}.bak-overlay

echo "=== 1/3 安装 overlayroot ==="
if dpkg -l overlayroot >/dev/null 2>&1; then
    echo "已经装了"
else
    apt-get update -qq || true
    apt-get install -y overlayroot
fi
dpkg -l overlayroot | tail -1

echo
echo "=== 2/3 改 cmdline.txt ==="
mount -o remount,rw /boot/firmware 2>/dev/null || true
[ -f "$BAK" ] || cp "$CMDLINE" "$BAK"
if grep -q "overlayroot=tmpfs" "$CMDLINE"; then
    echo "已经是 overlayroot=tmpfs，不用改"
else
    sed -i 's/^/overlayroot=tmpfs /' "$CMDLINE"
    echo "已写入 overlayroot=tmpfs"
fi
mount -o remount,ro /boot/firmware 2>/dev/null || true

echo
echo "=== 3/3 结果 ==="
cat "$CMDLINE"
echo
echo "备份（要还原就 cp 回去）：$BAK"
echo
echo "✅ 配置完成。**重启后生效**："
echo "     sudo reboot"
echo
echo "⚠️ 重启后根分区变只读："
echo "   · 想临时改代码/配置，先关掉 overlay（bash disable_overlay.sh）再重启"
echo "   · 要保留日志： cp ~/projects/car/logs/main.log /boot/firmware/"
echo "   · 断电就恢复成卡上原来的状态（这正是我们要的）"
