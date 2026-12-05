#!/bin/bash
# 关掉只读根分区（Overlay FS），恢复到"可以正常写盘"的状态
#
#   sudo bash disable_overlay.sh
#   sudo reboot
#
# 说明：overlayroot 的开关就是 cmdline.txt 里有没有 overlayroot=tmpfs。
#       启动分区不受 overlay 影响，所以这个脚本在只读模式下也能跑。

set -e
CMDLINE=/boot/firmware/cmdline.txt
BAK=${CMDLINE}.bak-overlay

echo "=== 关掉 overlay ==="
mount -o remount,rw /boot/firmware 2>/dev/null || true
if grep -q "overlayroot=tmpfs" "$CMDLINE"; then
    sed -i 's/overlayroot=tmpfs //g' "$CMDLINE"
    echo "已从 cmdline.txt 移除 overlayroot=tmpfs"
else
    echo "cmdline.txt 里本来就没有 overlayroot=tmpfs"
fi
mount -o remount,ro /boot/firmware 2>/dev/null || true

echo
echo "现在的 cmdline："
cat "$CMDLINE"
echo
echo "✅ 重启后就是可写模式："
echo "     sudo reboot"
echo
echo "（之前存到 /boot/firmware 的日志/文件还在；overlay 期间的改动本来就没落盘）"
