#!/bin/bash
# 开机自启包装：释放相机 -> 等串口 -> 跑 pi_main -> 挂了自动重启
#
# 用法：
#   bash start_car.sh                 # 前台跑（Ctrl+C 停）
#   bash start_car.sh --no-camkill    # 不先清相机进程
#   nohup bash start_car.sh &         # 后台跑
#   crontab 里 @reboot 指向它         # 开机自动跑（install_cron.sh 会装）
#
# 日志：~/projects/car/logs/main.log

set -u
APP_DIR=/home/pi/projects/car/pi
PY=/home/pi/projects/hello/.venv/bin/python
LOG_DIR=/home/pi/projects/car/logs
PORT="${1:-/dev/ttyUSB0}"
CAM_KILL=1
[ "${1:-}" = "--no-camkill" ] && CAM_KILL=0 && PORT="${2:-/dev/ttyUSB0}"

mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/main.log"

# 只允许跑一个实例（防止手动跑 + 开机自启撞一起抢串口）
exec 9>"$LOG_DIR/.lock"
if ! flock -n 9; then
    echo "已经有一个 start_car.sh 在跑了，退出"
    exit 0
fi

cd "$APP_DIR" || { echo "找不到 $APP_DIR"; exit 1; }
echo "启动：$PY pi_main.py $PORT （日志 $LOG，清相机=$CAM_KILL）"

while true; do
    # 日志太大就切一份，别把 SD 卡写满
    if [ -f "$LOG" ] && [ "$(stat -c%s "$LOG" 2>/dev/null || echo 0)" -gt 20000000 ]; then
        mv -f "$LOG" "$LOG.1"
    fi

    # ① 先把占着相机的进程清掉（上一个 pi_main / webcam.py / 卡死的残留）
    if [ "$CAM_KILL" = "1" ]; then
        echo "=== $(date '+%F %T') 释放相机 ===" >> "$LOG"
        "$PY" cam_kill.py --all >> "$LOG" 2>&1 || true
    fi

    # ② 跑主程序
    echo "=== $(date '+%F %T') 启动 pi_main ===" >> "$LOG"
    "$PY" -u pi_main.py "$PORT" --lease --cam-role color >> "$LOG" 2>&1
    code=$?
    echo "=== $(date '+%F %T') pi_main 退出（code=$code），3 秒后重启 ===" >> "$LOG"
    sleep 3
done
