#!/bin/bash
# 树莓派部署脚本 —— 新卡刷好之后，把整个目录拷进 ~/projects，然后跑这个
#
#   cd ~/projects/pi_deploy
#   bash install.sh
#
# 它做四件事：
#   1. 检查系统（架构 / 内存 / 串口 / 相机）
#   2. 建 venv 并装依赖（优先用 apt 的 opencv，省 60MB 下载）
#   3. 装 udev 规则（相机固定名字，可选，要 sudo）
#   4. 跑 selfcheck
#
# 不会动你的数据，不会自动改 /boot。

set -u
HERE=$(cd "$(dirname "$0")" && pwd)
CAR="$HERE/car"
VENV="${VENV:-$HOME/projects/hello/.venv}"
PROJ="${PROJ:-$HOME/projects}"

say()  { printf "\n\033[1;36m== %s ==\033[0m\n" "$*"; }
ok()   { printf "  \033[32m✓\033[0m %s\n" "$*"; }
warn() { printf "  \033[33m!\033[0m %s\n" "$*"; }
bad()  { printf "  \033[31m✗\033[0m %s\n" "$*"; }

# 从 Windows 拷过来常见两个坑，先修掉（只动 car/ 下的脚本，不碰自己）
find "$CAR" -name "*.sh" -exec sed -i 's/\r$//' {} + 2>/dev/null || true
find "$CAR" -name "*.sh" -exec chmod +x {} + 2>/dev/null || true

# ---------------------------------------------------------------- 1
say "1/4 检查系统"
ARCH=$(uname -m)
MODEL=$(tr -d '\0' < /proc/device-tree/model 2>/dev/null || echo "unknown")
ok "架构 $ARCH"
ok "型号 $MODEL"
[ "$ARCH" = "aarch64" ] || warn "不是 64 位系统，OpenCV 可能装不上"

FREE_MB=$(df -m / | awk 'NR==2{print $4}')
ok "根分区可用 ${FREE_MB} MB"
[ "$FREE_MB" -lt 800 ] && warn "空间有点小，opencv 装完大概要 300MB"

if ls /dev/ttyUSB* /dev/ttyACM* /dev/serial0 >/dev/null 2>&1; then
    ok "串口: $(ls /dev/ttyUSB* /dev/ttyACM* /dev/serial0 2>/dev/null | tr '\n' ' ')"
else
    warn "没找到串口设备（板子还没插？）"
fi

if ls /dev/video* >/dev/null 2>&1; then
    ok "相机节点: $(ls /dev/video* | head -4 | tr '\n' ' ')"
else
    warn "没找到 /dev/video*（相机没插）"
fi

# ---------------------------------------------------------------- 2
say "2/4 依赖"
if [ ! -d "$VENV" ]; then
    mkdir -p "$(dirname "$VENV")"
    python3 -m venv --system-site-packages "$VENV" || {
        bad "建 venv 失败，先跑: sudo apt install -y python3-venv"
        exit 1
    }
    ok "建好 venv: $VENV"
else
    ok "venv 已存在: $VENV"
fi

PY="$VENV/bin/python"

# OpenCV：优先 apt（快、稳定），没有再 pip
if "$PY" -c "import cv2" >/dev/null 2>&1; then
    CV=$("$PY" -c 'import cv2;print(cv2.__version__)' 2>/dev/null)
    ok "opencv ${CV:-unknown}"
else
    warn "没有 opencv，尝试 apt 装 python3-opencv（要 sudo 密码）"
    if sudo apt-get install -y python3-opencv; then
        ok "apt 装好 opencv"
    else
        warn "apt 失败，改用 pip（要下载 60MB 左右）"
        "$PY" -m pip install --upgrade pip >/dev/null 2>&1
        "$PY" -m pip install opencv-python-headless || {
            bad "opencv 装不上，检查网络"; exit 1; }
    fi
fi

"$PY" -m pip install --quiet pyserial || warn "pyserial 装不上"
"$PY" -c "import numpy" 2>/dev/null || "$PY" -m pip install --quiet numpy
ok "pyserial / numpy 就绪"

# ---------------------------------------------------------------- 3
say "3/4 udev 规则（相机固定名字，可选）"
if [ -f "$CAR/pi/99-cam-roles.rules" ]; then
    if [ -f /etc/udev/rules.d/99-cam-roles.rules ]; then
        ok "udev 规则已经装过了"
    else
        echo "  这条能让相机不随插拔改编号（要 sudo 密码）"
        read -r -p "  现在装吗？[y/N] " ans
        if [ "${ans:-n}" = "y" ] || [ "${ans:-n}" = "Y" ]; then
            sudo cp "$CAR/pi/99-cam-roles.rules" /etc/udev/rules.d/
            sudo udevadm control --reload-rules && sudo udevadm trigger
            ok "装好了，之后可以跑 cam_devices.py --map 绑定角色"
        else
            warn "跳过。想装就: sudo cp $CAR/pi/99-cam-roles.rules /etc/udev/rules.d/"
        fi
    fi
fi

# ---------------------------------------------------------------- 4
say "4/4 自检"
if [ -f "$CAR/pi/selfcheck.py" ]; then
    ( cd "$CAR/pi" && "$PY" selfcheck.py )
else
    bad "找不到 $CAR/pi/selfcheck.py —— 目录结构不对，请确认 car/ 和 install.sh 在同一层"
fi

cat <<EOF

────────────────────────────────────────
 装完了。目录位置：

   代码   $CAR
   解释器 $PY

 跑起来：

   cd $CAR/pi
   $PY pi_main.py /dev/ttyUSB0

 跑测试：

   cd $CAR/sim
   for t in test_*.py; do $PY "\$t"; done

 连不上热点时：

   bash $CAR/pi/wifi_diag.sh
   拔电前： bash $CAR/pi/safe_off.sh --sync
────────────────────────────────────────
EOF
