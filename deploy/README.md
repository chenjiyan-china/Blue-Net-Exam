# 树莓派部署包 v1.9（2026-11-30）

> 新卡刷好之后，**把整个目录拷到 `~/projects/pi_deploy`**，跑 `bash install.sh` 就能用。
> 里面包含：**我们的车视觉代码 + 队友的 pi_vision（扫码/安置区）**。

---

## 一、拷上去之后做什么（三步）

```bash
# 1. 整包拷到 ~/projects/pi_deploy
# 2. 一键安装（建 venv、装 opencv/pyserial、可选 udev、自检）
cd ~/projects/pi_deploy
bash install.sh

# 3. 跑
cd ~/projects/pi_deploy/car/pi
~/projects/hello/.venv/bin/python pi_main.py /dev/ttyUSB0
```

> 习惯用 `~/projects/car` 这个路径的话，把 `pi_deploy/car` 整个挪过去也行：
> `mv ~/projects/pi_deploy/car ~/projects/car`

---

## 二、包里有什么

```
pi_deploy/
├── install.sh            一键安装
├── README.md             本文件
├── VERSION
├── requirements.txt
└── car/
    ├── pi/               我们的视觉主程序（24 个文件）
    ├── pi_vision/        ★队友的扫码 + 安置区模块（含模型，可直接用）
    ├── sim/              6 套测试，不需要硬件
    ├── docs/             协议 / 对中 / 断电 / 新卡排查
    ├── demo/             工位 Demo、fake_pi、协议交付物
    └── handoff/          板子侧参考实现
```

### `car/pi/` 关键文件

| 文件 | 作用 |
|---|---|
| `pi_main.py` | **主程序**：串口状态机 + 判色 / 对中 / 扫码 / 安置区 |
| `serial_link.py` | 串口协议（ASCII + 二进制、ACK、重发、心跳、自动 ACK）|
| `vision.py` `ball_color.py` `detect_scene_v3.py` `bucket.py` | 识别 |
| `camera_conf.py` `camera_lease.py` `cameras.json` | 相机分配 / 租约 / 绑定 |
| `colors.py` `stabilizer.py` | 颜色映射、去抖 |
| `calib_arm.py` | **对中比例标定**（可选，不标也能自动学）|
| `selfcheck.py` `cam_devices.py` `cleanup_dev.py` | 自检 / 相机绑定 / 清理 |
| `webcam.py` `webcam_qr.py` | 网页预览（调试用）|
| `safe_off.sh` `setup_sd_protect.sh` `wifi_diag.sh` | 断电保护 / 网络诊断 |
| `car.service` `install_service.sh` | 开机自启 |

### `car/pi_vision/`（队友的）

| 文件 | 我们用它做什么 |
|---|---|
| `qr.py` | 扫码：`Reader(budget_ms, votes, window).read(frame)` → `(code, (a,b,c), info)` |
| `zone.py` | 安置区：`detect(frame, cfg)` + `pick(res, C)` |
| `config.py` | 她的参数（`ZONE` 阈值等）|
| `models/wechat_qrcode/` | 微信解码模型（**必须要**，1 MB）|

> ⚠️ 这是 **11-28 的快照**。如果她这两天又改过，把她的新 `pi_vision/` 整个覆盖上来即可
> （路径：`car/pi_vision/`），我们的代码会自动用新的。

---

## 三、新卡必须重做的三件事

### ① 依赖

`install.sh` 会做。手工等价：

```bash
sudo apt update
sudo apt install -y python3-venv python3-opencv
python3 -m venv --system-site-packages ~/projects/hello/.venv
~/projects/hello/.venv/bin/pip install pyserial
```

### ② 相机绑定（两台同型号，靠 USB 口区分）

```bash
cd ~/projects/car/pi
~/projects/hello/.venv/bin/python cam_devices.py            # 看两台插在哪个口
~/projects/hello/.venv/bin/python cam_devices.py --map      # 交互绑定 color / qr
```

> `cameras.json` 里现在是 `color=1-1.3`、`qr=1-1.1`（上一套的绑定）。
> 插口没变就直接能用；变了一定要重绑。

### ③ 网络

`bootfs` 的 `network-config` 决定连哪个 Wi-Fi。
**建议手机热点用纯英文名**（emoji 名字很容易连不上）。
连不上时跑 `bash car/pi/wifi_diag.sh`。

---

## 四、装完自检

```bash
cd ~/projects/car/pi
~/projects/hello/.venv/bin/python selfcheck.py
```

期望（除了"串口没插 / 相机没插"）全绿：

```
[✓] cv2                      4.x
[✓] ball_color / vision / bucket
[✓] pi_vision.qr (扫码)        有 Reader/decode
[✓] pi_vision.zone (安置区)     有 detect/pick
```

---

## 五、不用硬件也能验（跑测试）

```bash
cd ~/projects/car/sim
PY=~/projects/hello/.venv/bin/python
for t in test_*.py; do echo "== $t"; $PY $t; done
```

| 测试 | 内容 | 期望 |
|---|---|---|
| `test_protocol.py` | 编解码 / ACK / 重发 / 二维码二进制 | 66 |
| `test_interop.py` | 模拟板子跑真实路径（M3 桶口 / M4 两段 / M5）| 47 |
| `test_demo_compat.py` | 照电控 `TaskLink.c` 逐字段验 | 43 |
| `test_servo.py` | 对中收敛 / 方向自学习 / 盲夹 | 24 |
| `test_lease.py` | 相机租约 | 14 |
| `test_stabilizer.py` | 去抖 | 11 |

---

## 六、上车前 3 分钟

```bash
cd ~/projects/car/pi
PY=~/projects/hello/.venv/bin/python

$PY selfcheck.py                      # 全绿？
$PY pi_main.py /dev/ttyUSB0           # 板子复位，看有没有 TX/RX
sudo bash setup_sd_protect.sh --dry-run   # 防断电（可选但建议）
```

正常会看到：

```
对中设置：mode=servo  容差 ±50px  对不上时=仍然夹(AIM OK)  最多 10 步  相机=/dev/video2
TX $HELLO,1,1,1*5C
[Pi] 握手成功（HELLO seq=1）
```

---

## 七、版本变更

| 版本 | 内容 |
|---|---|
| v1.7 | AIM、M3 桶口、M4 两段、M5 安置区 |
| v1.8 | 部署包整理、开机自启、对中方向自学习、盲夹默认 |
| **v1.9** | **把队友的 pi_vision 一起打进来**（扫码/安置区开箱可用）|
