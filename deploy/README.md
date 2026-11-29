# 树莓派部署包 v1.8（2026-11-29）

> 新卡刷好之后：**把整个目录拷到 `~/projects/`，跑 `bash install.sh`，三步就能跑起来。**

---

## 一、拷进去之后做什么

```bash
# 1. 拷目录（U 盘 / scp / 读卡器都行），假设落在 ~/projects/pi_deploy
# 2. 一键安装
cd ~/projects/pi_deploy
bash install.sh

# 3. 跑起来
cd ~/projects/pi_deploy/car/pi
~/projects/hello/.venv/bin/python pi_main.py /dev/ttyUSB0
```

`install.sh` 会：查系统 → 建 venv（`~/projects/hello/.venv`）→ 装 opencv/pyserial →
问你要不要装 udev 相机规则 → 跑 `selfcheck.py`。

---

## 二、目录里都是什么

```
pi_deploy/
├── install.sh          一键安装
├── README.md           本文件
├── VERSION             版本
└── car/
    ├── pi/             跑在树莓派上的代码
    ├── sim/            纯软件测试（不需要硬件）
    ├── docs/           协议 / 对中 / 断电 / 待办
    ├── demo/           给电控的协议交付物（fake_pi、parse_ref.c）
    └── handoff/        板子侧参考实现 arm_handler.c
```

### `car/pi/` 里每个文件干什么

| 文件 | 作用 | 上车必需 |
|---|---|---|
| `pi_main.py` | **主程序**：串口状态机 + 所有识别/对中决策 | ✅ |
| `serial_link.py` | 串口协议：ASCII + 二进制、ACK/重发/心跳 | ✅ |
| `vision.py` | 视觉总入口：两路检测合并 | ✅ |
| `ball_color.py` | 小球颜色识别（先找球再定色） | ✅ |
| `detect_scene_v3.py` | 圆台识别（逐色掩膜 + 形状闸门） | ✅ |
| `bucket.py` | 排爆桶识别（黑色圆筒） | ✅ |
| `stabilizer.py` | 实时画面去抖（只在预览用） | ✅ |
| `colors.py` | 颜色名 ↔ 字母 ↔ 二维码编号 | ✅ |
| `camera_conf.py` | 相机角色分配、档位参数、翻转 | ✅ |
| `camera_lease.py` | 相机租约（常驻热流，省 1.5 秒收敛） | ✅ |
| `cameras.json` | 角色 → USB 口 的绑定 | ✅ |
| `selfcheck.py` | 环境自检 | 工具 |
| `cam_devices.py` | 列出相机、绑定角色（`--map`） | 工具 |
| `cleanup_dev.py` | 上车前清理调试文件 | 工具 |
| `webcam.py` | 网页预览颜色相机 | 调试 |
| `cam_kill.py` | 杀掉占用相机的进程 | 排障 |
| `setup_sd_protect.sh` | 防断电损坏 SD 卡（要 sudo） | 建议 |
| `safe_off.sh` | 拔电前刷盘 | 建议 |
| `wifi_diag.sh` | 连不上热点时诊断 | 排障 |
| `car.service` + `install_service.sh` | 开机自启（可选） | 可选 |
| `99-cam-roles.rules` | 相机固定名字的 udev 规则 | 可选 |
| `network-config.pi` | bootfs 里 Wi-Fi 配置的模板 | 参考 |

---

## 三、新卡必须重新做的三件事

新系统 = 没有旧的 venv、没有相机绑定、没有网络配置。

### ① 依赖

`install.sh` 已经做了。手工的话：

```bash
sudo apt update
sudo apt install -y python3-venv python3-opencv
python3 -m venv --system-site-packages ~/projects/hello/.venv
~/projects/hello/.venv/bin/pip install pyserial
```

### ② 相机绑定（两台同型号，靠 USB 口区分）

```bash
cd ~/projects/pi_deploy/car/pi
~/projects/hello/.venv/bin/python cam_devices.py            # 看现在插在哪个口
~/projects/hello/.venv/bin/python cam_devices.py --map      # 交互式绑定 color / qr
```

绑定结果写进 `cameras.json`。插口变了就要重绑。

### ③ 网络

`bootfs` 里的 `network-config` 决定连哪个 Wi-Fi。
模板见 `car/pi/network-config.pi`（**建议把手机热点改成纯英文名**，emoji 名字很容易连不上）。

连不上时跑 `bash car/pi/wifi_diag.sh`，把输出发我。

---

## 四、跑测试（不用硬件）

```bash
cd ~/projects/pi_deploy/car/sim
PY=~/projects/hello/.venv/bin/python
for t in test_*.py; do echo "== $t"; $PY $t; done
```

| 测试 | 测什么 | 期望 |
|---|---|---|
| `test_protocol.py` | 编解码、ACK、重发、二维码二进制 | 66 |
| `test_interop.py` | 模拟板子跑真实代码路径（含 M3 桶口/M4 两段/M5） | 44 |
| `test_demo_compat.py` | 照电控 `TaskLink.c` 的规则验每一帧 | 32 |
| `test_servo.py` | 视觉对中收敛 | 21 |
| `test_lease.py` | 相机租约 | 14 |
| `test_stabilizer.py` | 去抖 | 11 |

---

## 五、队友的代码（不在这个包里）

`qr_zone/pi_vision`（任务 1 扫码、任务 4 安置区）是**她的**，单独拷。

我们的 `pi_main` 会**按顺序自动找**（不用改任何代码）：

```
1. --qr-path 指定的目录
2. ~/projects/qr_zone
3. car/            ← 直接把 pi_vision 丢进 car/ 也行（推荐）
4. car/pi/
```

也就是说：**把 `pi_vision` 放进 `car/` 或 `~/projects/qr_zone` 都能被找到。**

拷过去之后验证：

```bash
cd ~/projects/pi_deploy/car/pi
~/projects/hello/.venv/bin/python selfcheck.py | grep pi_vision
# 期望：
#   [✓] pi_vision.qr (扫码)      有 Reader/decode
#   [✓] pi_vision.zone (安置区)   有 detect/pick
```

---

## 六、上车前 3 分钟检查

```bash
cd ~/projects/pi_deploy/car/pi
PY=~/projects/hello/.venv/bin/python

$PY selfcheck.py                     # 全部通过？
$PY pi_main.py /dev/ttyUSB0          # 板子复位，看有没有 TX/RX
sudo bash setup_sd_protect.sh --dry-run   # 防断电保护（可选但建议）
```

板子发 `STOP`、我们回 `RSP`、`ARM`、`AIM`，终端都会一行一行打出来。
看扫码成没成功就找：

```
[Pi] ✅ 扫码成功：'153' -> a=1 b=5 c=3
```

---

## 七、版本

| 版本 | 内容 |
|---|---|
| v1.7 | 协议 AIM、M3 桶口、M4 两段、M5 安置区 |
| **v1.8** | 部署包整理：一键安装、目录说明、测试清单 |
