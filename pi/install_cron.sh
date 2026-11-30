#!/bin/bash
# 用 crontab 的 @reboot 实现开机自启（**不需要 sudo**）
#
#   bash install_cron.sh            # 装 / 更新
#   bash install_cron.sh --remove   # 卸载
#   bash install_cron.sh --status   # 看装没装
#
# 和 systemd 版的区别：
#   crontab：不用密码，但不能"崩了自动拉起"——所以包装脚本里自带重启循环
#   systemd：更规范（Restart=always + 日志接管），但要 sudo
# 两个只能装一个，否则会抢串口。

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
LINE="@reboot $HERE/start_car.sh"

case "${1:-}" in
    --status)
        echo "当前 @reboot 条目："
        crontab -l 2>/dev/null | grep -n "start_car.sh" || echo "  （没有）"
        systemctl is-enabled car.service 2>/dev/null && echo "⚠ 同时装了 systemd 的 car.service，会抢串口！"
        exit 0
        ;;
    --remove)
        crontab -l 2>/dev/null | grep -v "start_car.sh" | crontab -
        echo "已移除 @reboot 条目"
        exit 0
        ;;
esac

if systemctl is-enabled car.service >/dev/null 2>&1; then
    echo "⚠ 检测到 systemd 的 car.service 已经启用，两个一起开会抢串口。"
    echo "  先执行: sudo systemctl disable --now car"
    exit 1
fi

chmod +x "$HERE/start_car.sh" 2>/dev/null || true

# 先删旧的同类条目，再追加
( crontab -l 2>/dev/null | grep -v "start_car.sh" ; echo "$LINE" ) | crontab -

echo "✅ 已装开机自启（crontab @reboot）"
echo "   条目: $LINE"
echo "   日志: ~/projects/car/logs/main.log"
echo
echo "手动测试（不重启也能试）："
echo "   bash $HERE/start_car.sh        # Ctrl+C 停"
echo "停掉后台在跑的那个："
echo "   pkill -f pi_main.py; pkill -f start_car.sh"
echo "看状态："
echo "   bash $HERE/install_cron.sh --status"
