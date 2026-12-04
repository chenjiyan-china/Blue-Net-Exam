#!/bin/bash
# install.sh —— 树莓派一键部署（在树莓派上以普通用户运行，会 sudo）
# 用法：  cd ~/pi_vision/.. && bash pi_vision/install.sh
set -e

echo "== 1. 安装依赖 =="
sudo apt update
sudo apt install -y python3-opencv python3-numpy python3-serial v4l-utils

echo "== 2. 打开串口（禁用串口控制台，保留硬件 UART）=="
sudo raspi-config nonint do_serial_hw 0 || true
sudo raspi-config nonint do_serial_cons 1 || true

echo "== 3. 关闭无线与蓝牙（规程要求）=="
CONF=/boot/firmware/config.txt
[ -f "$CONF" ] || CONF=/boot/config.txt
grep -q "disable-wifi" "$CONF" || echo "dtoverlay=disable-wifi" | sudo tee -a "$CONF"
grep -q "disable-bt"   "$CONF" || echo "dtoverlay=disable-bt"   | sudo tee -a "$CONF"
sudo systemctl disable bluetooth hciuart 2>/dev/null || true

echo "== 4. 安装开机自启服务 =="
sudo cp "$(dirname "$0")/systemd/pi-vision.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable pi-vision

echo "== 5. 自检 =="
cd "$(dirname "$0")/.."
python3 -m pi_vision.main --selftest || {
    echo "自检失败，先解决再开机自启"; exit 1; }

echo
echo "完成。手动启动：  sudo systemctl start pi-vision"
echo "查看日志：        tail -f ~/pi_vision/logs/service.log"
echo "开机耗时：        systemd-analyze blame | head"
echo "记得重启一次让串口与无线设置生效： sudo reboot"

