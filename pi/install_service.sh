#!/bin/bash
# 把 pi_main 装成开机自启的 systemd 服务
#
#   sudo bash install_service.sh                 # 装 + 设开机自启（默认 /dev/ttyUSB0）
#   sudo bash install_service.sh /dev/serial0    # 指定串口
#   sudo bash install_service.sh --uninstall     # 卸载
#   sudo bash install_service.sh --status        # 看状态
#
# 装完：插电 → 派开机 → 程序自动跑（不用电脑、不用网络）
#
# 注意：服务跑着的时候串口被它占着，想手动跑就得先
#       sudo systemctl stop car

set -u

SERVICE=car.service
DEST=/etc/systemd/system/$SERVICE
APP_DIR=/home/pi/projects/car/pi
LOG_DIR=/home/pi/projects/car/logs
PY=/home/pi/projects/hello/.venv/bin/python

case "${1:-}" in
    --status)
        systemctl status "$SERVICE" --no-pager
        echo
        echo "--- 最近的日志 ---"
        tail -n 20 "$LOG_DIR/main.log" 2>/dev/null || echo "(还没有日志)"
        exit 0
        ;;
    --log)
        tail -f "$LOG_DIR/main.log"
        exit 0
        ;;
    --uninstall)
        [ "$(id -u)" = "0" ] || { echo "请用 sudo"; exit 1; }
        systemctl disable --now "$SERVICE" 2>/dev/null
        rm -f "$DEST"
        systemctl daemon-reload
        echo "已卸载 $SERVICE（日志还在 $LOG_DIR）"
        exit 0
        ;;
esac

[ "$(id -u)" = "0" ] || { echo "请用 sudo 运行：sudo bash $0"; exit 1; }

PORT="${1:-/dev/ttyUSB0}"

[ -x "$PY" ] || { echo "找不到 venv 的 python: $PY"; echo "先跑 bash ~/projects/car/install.sh"; exit 1; }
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
Group=pi
WorkingDirectory=$APP_DIR
ExecStartPre=$PY cam_kill.py --all
ExecStartPre=/bin/sh -c 'echo waiting for $PORT; while [ ! -e $PORT ]; do sleep 2; done; echo board connected'
TimeoutStartSec=infinity
# 想关掉「在线评估 ms/px」就在这行末尾加 --no-ms-learn
ExecStart=$PY -u pi_main.py $PORT --lease --cam-role color --wait-port 0
Restart=on-failure
RestartSec=10
KillSignal=SIGINT
TimeoutStopSec=8
StandardOutput=append:$LOG_DIR/main.log
StandardError=append:$LOG_DIR/main.err
LogRateLimitIntervalSec=0

[Install]
WantedBy=multi-user.target
EOF

chmod 644 "$DEST"
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null

echo "✅ 已安装并设为开机自启"
echo "   服务文件: $DEST"
echo "   串口    : $PORT"
echo "   日志    : $LOG_DIR/main.log"
echo
read -r -p "现在启动一次？[Y/n] " ans
if [ "${ans:-y}" != "n" ] && [ "${ans:-y}" != "N" ]; then
    : > "$LOG_DIR/main.log" 2>/dev/null || true
    systemctl restart "$SERVICE"
    sleep 3
    systemctl --no-pager status "$SERVICE" | head -14
    echo
    echo "实时看日志:  tail -f $LOG_DIR/main.log"
else
    echo "下次开机自动启动。手动启动: sudo systemctl start $SERVICE"
fi

echo
echo "⚠ 服务跑着的时候串口被它占用，想手动跑 pi_main 先执行:"
echo "     sudo systemctl stop car"
