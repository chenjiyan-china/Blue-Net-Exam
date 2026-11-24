#!/bin/bash
# 把 pi_main 装成开机自启的 systemd 服务
#
# 用法：
#   sudo bash install_service.sh                    # 用默认参数安装
#   sudo bash install_service.sh /dev/ttyUSB0       # 指定串口
#   sudo bash install_service.sh --uninstall        # 卸载
#   sudo bash install_service.sh --status           # 看状态
#
# 装完之后：
#   插电 → 树莓派开机 → 程序自动跑（不需要电脑、不需要网络）

set -u

SERVICE=car.service
DEST=/etc/systemd/system/$SERVICE
APP_DIR=/home/pi/projects/car/pi
LOG_DIR=/home/pi/projects/car/logs
PY=/home/pi/projects/hello/.venv/bin/python

if [ "${1:-}" = "--status" ]; then
    systemctl status "$SERVICE" --no-pager
    exit 0
fi

if [ "${1:-}" = "--uninstall" ]; then
    [ "$(id -u)" = "0" ] || { echo "请用 sudo"; exit 1; }
    systemctl disable --now "$SERVICE" 2>/dev/null
    rm -f "$DEST"
    systemctl daemon-reload
    echo "已卸载 $SERVICE"
    exit 0
fi

[ "$(id -u)" = "0" ] || { echo "请用 sudo 运行"; exit 1; }

PORT="${1:-/dev/ttyUSB0}"

[ -x "$PY" ] || { echo "找不到 venv 的 python: $PY"; exit 1; }
[ -f "$APP_DIR/pi_main.py" ] || { echo "找不到 $APP_DIR/pi_main.py"; exit 1; }
[ -e "$PORT" ] || echo "⚠ 现在没看到串口 $PORT（板子没插？装完仍会自启，插上就好）"

mkdir -p "$LOG_DIR"
chown pi:pi "$LOG_DIR" 2>/dev/null || true

cat > "$DEST" <<EOF
[Unit]
Description=Car vision main (pi_main)
After=multi-user.target

[Service]
Type=simple
User=pi
WorkingDirectory=$APP_DIR
ExecStart=$PY -u pi_main.py $PORT --lease --cam-role color
Restart=always
RestartSec=3
StandardOutput=append:$LOG_DIR/main.log
StandardError=append:$LOG_DIR/main.err

[Install]
WantedBy=multi-user.target
EOF

chmod 644 "$DEST"
systemctl daemon-reload
systemctl enable "$SERVICE"

echo "已安装并设为开机自启：$DEST"
echo "串口：$PORT"
echo "日志：$LOG_DIR/main.log"
echo
echo "现在启动一次？(y/n)"
read -r ans
if [ "$ans" = "y" ] || [ "$ans" = "Y" ]; then
    systemctl restart "$SERVICE"
    sleep 2
    systemctl status "$SERVICE" --no-pager | head -12
    echo
    echo "实时日志：journalctl -u $SERVICE -f   或   tail -f $LOG_DIR/main.log"
else
    echo "下次开机自动启动。手动启动：sudo systemctl start $SERVICE"
fi
