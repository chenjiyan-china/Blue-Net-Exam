# 反恐排爆救援机器人 · 视觉与控制

树莓派 4B + USB 摄像头，负责**二维码识别、目标识别、坐标换算**，通过串口与控制板（机械臂/底盘）通信。

---

## 目录结构

```
.
├── README.md                 本文件
├── requirements.txt          Python 依赖
├── .gitignore
├── docs/
│   ├── protocol_cheatsheet.md   串口协议速查表（给电控看）
│   ├── serial_protocol.md       串口协议完整规范
│   ├── power_loss.md            断电保护与 VSCode 排障
│   └── file_triage.md           文件分类与上车前清理计划
├── pi/                       ★ 树莓派上运行的代码
│   ├── pi_main.py                状态机主控
│   ├── serial_link.py            串口协议（RSP 多点帧/去重/独立心跳）
│   ├── camera_conf.py            相机角色解析（颜色/扫码）+ 参数写入
│   ├── camera_lease.py           相机租约（PREP 预热 + 后台取流 + 空闲释放）
│   ├── ball_color.py             色球识别（v2=先找球再定色 / 多帧投票）
│   ├── vision_to_arm.py          像素→机械臂坐标（含高度补偿）
│   ├── calibrate.py              单应矩阵标定工具
│   ├── detect_scene_v3.py        球/圆台识别（颜色+形状，**带实时模式**）
│   ├── vision.py                 视觉总入口（球/圆台/排爆桶一次出结果）
│   ├── bucket.py                 排爆桶识别（黑色圆筒）
│   ├── webcam.py                 颜色相机网页直播
│   ├── webcam_qr.py              二维码相机网页直播
│   ├── qr/                       二维码识别子包（详见 qr/README.md）
│   │   ├── task.py                   A+B+C 解析
│   │   ├── auto.py                   解码引擎：先定位→紧裁→放大→多阈值
│   │   ├── scan.py                   扫码工具（实时/图片）
│   │   ├── analyze.py                批量分析二维码照片
│   │   └── bench.py                  新旧链路跑分
│   ├── cam_devices.py            相机绑定/自检工具（一次性）
│   ├── cam_kill.py               杀掉占用相机的进程
│   ├── mission_test.py           流程联调（先扫码→再认球）
│   ├── dual_test.py              双相机硬件联调（测带宽）
│   ├── car.service               开机自启（systemd 单元）
│   ├── install_service.sh        安装/卸载自启服务
│   ├── selfcheck.py              环境自检（依赖/模块/配置/相机/串口）
│   ├── cleanup_dev.py            上车前清理调试文件
│   ├── setup_sd_protect.sh       断电保护（commit=600 等）
│   └── vscode_reset.sh           清理残留的 VSCode Server
├── sim/                      本地测试（不需要硬件）
│   ├── stm32_sim.py              控制板模拟器
│   ├── test_protocol.py          协议自测（32 项）
│   ├── test_lease.py             相机租约自测（14 项）
│   └── test_vision.py            坐标变换数值验证
├── demo/
│   ├── demo_protocol.py      串口数据包演示（给电控）
│   ├── fake_pi.py            假树莓派（电脑上模拟 Pi，给电控测解析）
│   ├── parse_ref.c           C 语言帧解析参考实现
│   └── README.md             串口交付包自述（协议讲解 + 上手步骤）
└── data/
    ├── feat_extract2.py          特征提取（不依赖 OpenCV）
    ├── train_eval2.py            分类规则评估
    └── features2.csv             153 条样本特征表
```

---

## 快速开始（树莓派）

```bash
# 1. 装依赖（建议虚拟环境）
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. 看摄像头画面
python pi/webcam.py            # 浏览器打开 http://<IP>:8080

# 3. 扫二维码
python pi/qr_scan.py           # 实时
python pi/qr_scan.py --image qr.jpg

# 4. 测串口协议（不需要硬件）
python sim/test_protocol.py    # 应该 17 项全过
python demo/demo_protocol.py --show

# 5. 验证坐标变换
python sim/test_vision.py
```

> 如果脚本之间互相 import 报错，在 `pi/` 目录下运行即可（同目录导入）。

---

### 支持的分辨率（硬件上限 1280×720）

| 分辨率 | 支持 | 建议用途 |
|---|---|---|
| **1280×720** | ✅ 30fps | **扫码**（码要像素，越高越好） |
| 848×480 / 800×600 | ✅ 30fps | 介于两者之间 |
| **640×480** | ✅ 30fps | **颜色识别 / 预览**（够用且快） |
| 640×360 / 352×288 / 320×240 / 160×120 | ✅ 30fps | 调试用小图 |

**改分辨率**（三种方式）：

```bash
# ① 命令行（推荐，临时改）
python3 webcam.py --width 1280 --height 720
python3 qr_scan.py --width 640 --height 480

# ② 改脚本默认值
#    webcam.py            --width/--height 默认 640x480
#    webcam_qr.py         --width/--height 默认 1280x720
#    ball_color.py        --width/--height 默认 640x480
#    qr_scan.py           --width/--height 默认 1280x720
#    dual_test.py / mission_test.py 里的 COLOR_SIZE / QR_SIZE 常量

# ③ 查某台相机到底支持哪些
python3 -c "import camera_conf as cc; print(cc.support_sizes(cc.device_for('qr')))"
```

> ⚠️ 设成不支持的分辨率时，驱动会**静默换成最接近的**。
> 现在各脚本会打印实际值：`⚠ 扫码 不支持 1920x1080，实际输出 1280x720`。

---

## 两台相机：颜色相机 / 扫码相机
车上装了**两台同型号 USB 相机**，各管一件事：

| 角色 | 用途 | 档位 |
|---|---|---|
| `color` | 色球识别、预览 | `webcam.py::PROFILES["color"]`（饱和度 100） |
| `qr` | 二维码解码 | `qr_scan.py::QR_PROFILE`（对比度 62、饱和度 55） |

**设备编号会随插拔顺序变**，所以不要写死 `video0`。按下面顺序找设备：

1. `/dev/cam_color` `/dev/cam_qr`（udev 按 USB 口生成的稳定链接，最可靠）
2. 仓库里的 `cameras.json`
3. 环境变量 `CAM_COLOR` / `CAM_QR`
4. 默认 `color=0` / `qr=1`

### 第一次插上第二台相机后，做一次绑定

```bash
cd ~/projects/car/pi
python3 cam_devices.py --map        # 向导：一次只插一台，自动记下 USB 口
```

向导会依次让你只插颜色相机、只插扫码相机，然后**按 USB 口**写进 `cameras.json`
（插拔顺序变了也不会认错）：

```json
{
  "color": {"port": "1-1.1"},
  "qr":    {"port": "1-1.3"}
}
```

也可以手工绑：

```bash
python3 cam_devices.py --list        # 看两台分别在哪个 USB 口
python3 cam_devices.py --set color 0 # 颜色相机绑到第 0 台
python3 cam_devices.py --set qr 1    # 扫码相机绑到第 1 台
python3 cam_devices.py --check       # 确认两台都能出图
```

### 两个预览可以同时开

```bash
python3 webcam.py            # 颜色相机  :8080
python3 webcam_qr.py         # 二维码相机 :8081
```

### 任务流程：**先扫码，再认球**（不是同时）
比赛流程是顺序的：开局扫一次二维码 → 拿到 A+B+C → 后面全靠颜色相机。

## 分工（重要）

| # | 任务 | 谁做 | 我的代码 |
|---|---|---|---|
| 1 | 二维码识别 → A/B/C 三个颜色 | **队友** | 解码调她的 `pi_vision.qr`（`--qr-path`）|
| **2** | 小球识别 + 抓取 + 排爆桶识别 + 放球 | **我** | `pi_main` `ball_color` `bucket` |
| **3** | 圆台识别 + 抓取 | **我** | `pi_main` `detect_scene_v3` `vision` |
| 4 | 安置区三个黑环 + 清场 + 放圆台 | **队友** | 不含，见 `handoff/` |

**接口**：扫码由我的 `pi_main` 打开扫码相机取帧，**解码调她 `pi_vision.qr.Reader`**
（默认从 `~/projects/qr_zone` 找，可用 `--qr-path` 指定）。
扫到三位码后我自己转成颜色，再回板子 `T_QR`。

> 我原来那份 `pi/qr/` 已删除（任务 1 全归她）。

我给队友的交接说明在 [`handoff/README.md`](handoff/README.md)。

**二维码三个颜色的含义**：

| 位 | 含义 | 用在哪 |
|---|---|---|
| **A** | 排爆物 = **小球**的颜色 | 任务 2：抓哪个球 |
| **B** | 救援目标 = **圆台**的颜色 | 任务 3：抓哪个圆台 |
| **C** | 安置区 = **环里那颗小球的颜色** | 任务 4 用 |

```
任务2（我）
① 读 task.json → A（小球颜色）
② 到球区：三个球在**管子上** → RSP 回坐标
③ 抓 A 色小球 → 臂收回，车不动
④ 转到对面 → 把球放进**排爆桶**（place.json 常量）

任务3（我，到抓取为止）
① 读 task.json → B（圆台颜色）
② 到转盘：三个圆台 120° → RSP 回坐标
③ 板子抓 B 色圆台 ← 我的活到此结束

任务4（队友）
④ 开到安置区 → 认三个黑环 → 找 C 对应的环
   → CLEAR 把环里小球拱出去 → PLACE 把圆台放进去
```

一条命令就能跑完 ①→②（不用板子）：

```bash
python3 mission_test.py               # 完整流程（扫码 + 认球）
python3 mission_test.py --qr-only     # 只扫码
```

上真车时（**任务 2/3 一条命令**）：

```bash
python3 pi_main.py /dev/serial0 --lease
```

V1 协议（电控 2026-11-27 版）：

- **扫码**：板子发二进制 `T_STATE(S_SCAN)` → Pi 扫一次码 → 回 `T_QR(a,b,c,conf)`
- **识别**：板子发 `$STOP,seq,请求号,任务点,球位` → Pi 回 `$RSP,seq,请求号,YES|NO`
- **不需要坐标、不需要标定**（板子自己走位、自己放）

```
任务点 3（小球）：车停在每个球位前 → Pi 判"眼前这颗是不是 A 色" → YES 就抓
任务点 4（圆台）：停在转盘前 → Pi 判"最近那个是不是 B 色" → NO 就待机等下一个
```

`--scan-qr` 就是流程的 ①：扫一次、发 TASK、把 `A/B/C` 自动设成色板、
并把 `C` 记成安置区颜色；扫完立刻释放扫码相机。

同一时刻只有一台相机开着 —— 这也是车上的真实状态，省带宽也省 CPU。

> `dual_test.py` 是**硬件联调**（两台同时开，测带宽/帧率），不是比赛流程，
> 只在怀疑两台抢 USB 时用。

各脚本按角色自动取设备：

```bash
python3 ball_color.py        # 自动用 color
python3 qr_scan.py           # 自动用 qr
```

### 小球只有红 / 绿 / 蓝

`ball_color.py` 的色表就三个：`red` / `green` / `blue`。
深蓝、浅蓝、黄、黑属于**圆台**，在 `detect_scene_v3.py` 里。

> 现场光偏暖，**红球实测 H=24~26**（看着发橙）。所以红的区间放宽到 `0~35`，
> 兜底路径给出的 lightblue/darkblue 也会被强制并回 blue —— 小球这边永远只有三种颜色。

### 实时识别（三个工具，都能看网页）

```bash
# 圆台（只认圆台，球和桶都不管），默认 8093
python3 detect_scene_v3.py --live --serve --colors D,L,Y

# 小球，默认 8093（复用 ball_color 的预览服务）
python3 ball_color.py --serve

# 排爆桶，默认 8094
python3 bucket.py --live --serve

# 只跑几秒存一张图
python3 detect_scene_v3.py --live --duration 5 --save fr.jpg
python3 bucket.py         --live --duration 5 --save bucket.jpg
```

**`--colors` 很重要**：现场光线偏暖时"黄"会落到 H≈5（红的范围里），
给出本局颜色集合（如 `D,L,Y` 或 `R,D,K`）后，程序会把红+黄合成一个"暖色"掩膜，
既框得全又不会把黄认成红。`pi_main` 用同样的机制：`--palette D,L,Y`。

**黑色怎么认**：黑色物体实测是 `S=255, V=6` —— 又暗又"色彩饱和"，
所以黑只按亮度判（`V ≤ 60`），不限制饱和度。

**浅蓝/深蓝怎么分**：两者的 V 会随自动曝光大幅漂移（同一个深蓝实测 90~158），
所以有 `--colors` 时按色板定：本局只有深蓝就全算深蓝，两种都有才按亮度分。

**挡掉夹爪**：画面最下面 10%（`IGNORE_BOTTOM_FRAC`）默认不参与识别，
机械臂夹爪的手指就压在那条线上。

> ⚠️ **画面上下翻转**：相机倒装，`camera_conf.FLIP = "v"` 已默认打开，
> 所有工具和运行时都会自动翻转。换成正装就把 `FLIP` 改成 `"none"`，
> 或临时加 `--flip none`。也可以在 `cameras.json` 里写 `{"flip": "v"}`。

### 框为什么会闪？怎么稳住

实时画面里框闪/抖的根因是**自动曝光**：目标亮度卡在阈值附近，这一帧进来、下一帧掉出去。

三层处理：

| 层 | 做法 |
|---|---|
| 实时工具 | `stabilizer.py`：连续 2 帧才显示、丢 5 帧内保持、位置做 EMA 平滑 |
| 关掉稳定器 | `--no-smooth`（想看原始检测时用） |
| 运行时（`pi_main`） | 每次 `STOP` 连拍 **3 帧**，取"命中目标色最多"的那帧再回 RSP |

> 黑色目标最容易闪（亮度和阴影都贴阈值），实测连拍 3 帧后"整颗丢"的概率大幅下降。

### 想更稳：用 udev 固定名字

`pi/99-cam-roles.rules` 里有模板，把两台相机的 USB 口填进去，装到 `/etc/udev/rules.d/`，
以后插拔都不会认错。

---

## 串口协议 v1.2 摘要

```
$TYPE,seq,arg1,arg2,*CC\r\n      CC = '$' 与 '*' 之间所有字符的 XOR
```

| 方向 | 消息 |
|---|---|
| Pi → 板 | `TASK`（扫码结果）、`TGT`、`RSP`（多点结果）、`GRAB`、`PASS`、`PLACE`、`HALT`、`RESUME`、`ALIGN` |
| 板 → Pi | `STOP`、`ARRIVED`、`PREP`（预热相机）、`HALTED`、`DONE`、`ACK`、`NAK` |

- 115200 8N1，3.3V TTL，**必须共地**
- 走 USB 转串口（`/dev/ttyUSB0` 或 `/dev/ttyACM0`）
- ACK 超时 200ms，重传 3 次；心跳 500ms，1.5s 判死

详见 [docs/protocol_cheatsheet.md](docs/protocol_cheatsheet.md)。

---

## 视觉方案要点

| 项目 | 参数 |
|---|---|
| 相机安装 | 车体前部固定，高 25~28cm，俯角 30° |
| 二维码 | 80mm，停车距离 35~40cm，约 130px 宽 |
| 目标高度 | 排爆球 34.4mm / 转盘目标 110mm / 安置区 0mm |
| 坐标补偿 | `x = Cx + (x0-Cx)·(H-h)/H` |

高度补偿不可省略：不补偿时，10cm 高的目标在 30cm 处会偏 48mm，转盘目标会偏 259mm。

---

## 状态

- ✅ 串口协议 v1.1 + 双向 ACK/重传/心跳（自测通过）
- ✅ 扫码工具 + A+B+C 解析
- ✅ 球/圆台识别（实测 97.6% / 88.9%，加合理性闸门后 100%）
- ✅ 坐标变换 + 高度补偿（数值验证 0 误差）
- ⏳ 机械臂基座原点确定后做正式标定
- ⏳ 实车联调
