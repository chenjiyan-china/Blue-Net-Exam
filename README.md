# 蓝网三轮车 · 视觉节点（树莓派 4B）

> 比赛任务二（排爆小球识别/夹取/入桶）与任务三（救援圆台判色/对中）的视觉部分。
> 电控（底盘/云台/夹爪/转盘）与扫码、安置区模块由队友负责，代码一并收录在本仓库。

---

## 一、这是什么

一台树莓派 4B + 两个 USB 相机，挂在三轮车上，通过一根 USB 转串口和 STM32 电控通信。
视觉只回答两个问题：**「眼前这个是不是目标」** 和 **「对准了没有」**，不做任何运动规划。

```
        ┌──────────────┐   串口 115200 8N1   ┌────────────────┐
        │  STM32 电控   │ ◄─────────────────► │ 树莓派 4B       │
        │ 底盘/云台/     │   自定义二进制+ASCII │ 视觉节点(Python)│
        │ 夹爪/转盘      │                      └───────┬────────┘
        └──────────────┘                              │ USB/UVC
                                                ┌─────┴──────┐
                                          颜色相机         扫码相机
                                        (/dev/video2)   (/dev/video0)
```

| 项 | 值 |
|---|---|
| 系统 | Raspberry Pi OS trixie（Debian 13）aarch64 |
| Python | 3.13.5，虚拟环境 `~/projects/hello/.venv`（`--system-site-packages`）|
| 视觉库 | OpenCV 5.1.0（pip 装）、numpy 2.2.4 |
| 相机 | 2× USB UVC，MJPG 640×480 |
| 部署 | systemd `car.service`，开机自启，日志 `~/projects/car/logs/main.log` |

---

## 二、目录结构

```
car/
├── pi/                 树莓派端（上车运行的代码，我们写的）
├── pi_vision/          队友的视觉模块（扫码 / 安置区 / 转盘 / 循迹）
├── sim/                10 套离线测试，265 项断言，不需要硬件
├── docs/               协议、对中原理、掉电保护、排障文档
├── demo/               工位演示脚本、假树莓派
├── deploy/             部署脚本（install.sh / sync.py / 版本说明）
├── handoff/            给电控的参考代码（arm_handler.c 等）
└── dist/               历史交付包
```

---

## 三、我们写的部分（`pi/`）

| 文件 | 作用 |
|---|---|
| `pi_main.py` | **主控**：串口状态机 + 视觉决策（约 1800 行）。收 STOP → 判色 → 对中 → 回 RSP/AIM |
| `serial_link.py` | 协议编解码（ASCII `$TYPE,seq,args*CC` + 二进制 `AA55…CRC8`）、ACK 重发、帧打印 |
| `vision.py` | 识别总入口：两路检测合并、色板校正、多候选挑选（`_pick` / `filter_want`）|
| `ball_color.py` | 小球检测 v2：泛色掩码 → 开闭 → 轮廓 → 圆度 → 按 H 定色 |
| `detect_scene_v3.py` | 逐色掩码检测器：分球/圆台（锥度 w20/w80）、浅蓝深蓝按 V 分 |
| `bucket.py` | 排爆桶识别（黑色圆筒）|
| `camera_conf.py` | 相机角色绑定（按 USB 口）、曝光/白平衡预设、画面翻转 |
| `camera_lease.py` | 相机租约：常开流 + 启动预热，避免每次拍照 4.6 秒冷启动 |
| `stabilizer.py` | 目标位置稳定器（去抖）|
| `calib_arm.py` | 标定 `--ms-per-px`：转多少毫秒，目标挪 1 像素 |
| `calib_gripper.py` | 标定 `--aim-offset-px`：相机光轴与夹爪竖直线差多少像素 |
| `cam_devices.py` | 相机分配工具：列出设备 / 绑定角色 / 自检 |
| `cam_kill.py` | 清掉占着相机的残留进程（`car.service` 的 `ExecStartPre` 会调用）|
| `selfcheck.py` | 一条命令看环境缺什么（库、相机、串口、队友模块）|
| `colors.py` | 颜色名字 → BGR/HSV 的公共常量（画框、日志用）|
| `vscode_reset.sh` | 清 VS Code 远程缓存（远程连不上时用）|
| `network-config.pi` | 网络配置模板（静态 IP / 热点）|
| `cleanup_dev.py` | 上车前清理调试文件；会自动保护"被自启动引用"的文件 |
| `diag_ball.py` | 球识别诊断：连拍多帧，打印两路检测各自看到什么 |
| `diag_blue.py` | 浅蓝/深蓝标定：打印 V 中位数，判断该把分界定在哪 |
| `diag_spin.py` | 转盘转速标定：打印圆台漂移速度（px/s），用来定 `--m4-spin-px-s` |
| `webcam.py` / `webcam_qr.py` | 网页实时预览（调试用，上车会删）|
| `start_car.sh` / `install_cron.sh` / `install_service.sh` | 三种自启动方式（systemd 优先）|
| `safe_off.sh` | 断电前 sync + 停服务，防 SD 卡损坏 |
| `setup_sd_protect.sh` | SD 卡保护：fstab `commit=600`、关 swap |
| `wifi_diag.sh` | 现场没网时的排查脚本 |
| `car.service` / `99-cam-roles.rules` / `cameras.json` | systemd 单元、udev 规则、相机绑定表 |

---

## 四、队友的模块（`pi_vision/`）

> 队友负责**任务一（扫码）**和**任务四（安置区）**，另外写了一套转盘标定和循迹工具。
> 我们的 `pi_main.py` 通过 `qr.py` / `zone.py` 直接调用她的实现。

### 4.1 核心链路

| 文件 | 作用（她的原话 + 我补的说明）|
|---|---|
| `qr.py` | **二维码识别**：「先定位，裁出来放大再解，实在不行再找 A4 纸摆正」。三级解码：微信 WeChat QR → pyzbar → OpenCV，再不行用几何法（找定位角摆正）。对外提供 `Reader`（多帧投票）与 `decode()`。 |
| `zone.py` | **安置区**：找三个环，看圈里有没有球、什么颜色。核心函数 `judge_here()`——停在某个球前面时判断"眼前这个球是不是目标色"：① 红/蓝/黑三种球都找出来 ② 形状分不够的丢掉 ③ 夹爪里夹着的（`carry_color` + 画面上方）去掉 ④ 取半径最大的（离相机最近）⑤ 颜色对才算 YES。另有 `find_rings` / `pick_row` 等找环工具。 |
| `config.py` | 全部可调参数集中在一个文件（相机、颜色阈值、几何），改参数不用翻代码。 |
| `camera.py` | 摄像头采集线程：按名字/口 resolve 设备，后台取帧。 |
| `proto.py` | 与 STM32 的串口协议（V1）：CRC8、XOR 校验、二进制帧、T_QR 载荷。与我们的 `serial_link.py` 兼容同一套协议。 |
| `link.py` | 协议 v2 版封装：编解码 + 后台收线程（她的 `main.py` 用，V1 固件场景下不启用）。 |
| `judge.py` | M3/M4 判定：「正前方这个东西，是不是二维码指定的那个？」颜色 + 工位判断的纯函数版。 |
| `objects.py` | 颜色分类 + 目标定位 + 单目测距（`classify_patch` / `_mask_by_color` / 白平衡）。 |
| `turntable.py` | 转盘三点自标定：拟合相似变换，算出转盘圆心与三点角度（用于预测目标位置）。 |
| `line.py` | 黑线循迹：暗区掩膜 + 峰值提取。 |
| `ground.py` | `objects.py` 的补充：地面距离换算 + 黑区（坡道/终点）检测。 |
| `node.py` | 她的 V1 协议视觉节点（扫码 + M3/M4 YES/NO），是我们 `pi_main.py` 的"早期小号版本"。 |
| `main.py` | 她的协议 v2 主程序（STATE/DETECT/TRACK 状态机），V1 固件不用。 |
| `run_my_part.py` | **独立小工具**：只跑"二维码 + 安置区"，不接主控、不接车也能用（现场校她自己的部分）。 |
| `__init__.py` / `install.sh` / `requirements.txt` / `systemd/dsh-vision.service` | 包初始化、依赖安装、她的服务定义。 |
| `models/wechat_qrcode/` | 微信二维码解码模型（`detect.caffemodel` 942 KB + `sr.caffemodel` 24 KB）——`qr.py` 优先用它，识别率最高。 |
| `calib/colors.json`、`calib/report.*` | 她标定出来的颜色参数与报告。 |

### 4.2 她的调试工具（`pi_vision/tools/`）

| 文件 | 作用 |
|---|---|
| `selftest.py` | 不需要相机和主控的合成图自测 |
| `demo_flow.py` | 一张二维码照片 + 一张安置区照片，走完整链路 |
| `web_preview.py` | 带识别的实时网页预览（她自己一套，不依赖我们的 `webcam.py`）|
| `show_steps.py` | 把识别过程拆成 12 张中间图拼成一张，看"卡在哪一步" |
| `make_hard_qr.py` | 造"远处小码"测试图并跑分 |
| `bench_qr_decoders.py` / `bench_qr_vs.py` | 三种解码引擎跑分对比 |
| `calibrate_colors.py` | 现场标定颜色 |
| `probe_cameras.py` | 检查两个相机：认到没有、能不能同时跑、多少帧 |
| `zone_live_check.py` / `zone_snap.py` | 在实时画面上看她安置区代码认没认出小球 / 抓一帧把"看见了什么"全打出来 |
| `make_report.py` | 生成视觉标定报告 |

### 4.3 我们和她的接口

```python
# pi_main.py 里这样用她的模块（路径：~/projects/car/pi_vision）
qr   = ctrl._qr_module()        # -> pi_vision.qr    扫码
zone = ctrl._zone_module()      # -> pi_vision.zone  安置区

# 安置区：停三次，每次问一句
yes, info = zone.judge_here(frame, cfg, want_color, carry_color=手里拿的颜色)
```

> `carry_color` 是"夹爪里夹着的那颗救援物"的颜色 ——
> 它会出现在画面里，撞色时要去掉它，否则会把手里那颗当成地上的目标。

---

## 五、协议速查

| 方向 | 帧 | 含义 |
|---|---|---|
| 板 → Pi | `AA 55 20 …` | 开始扫码 |
| Pi → 板 | `AA 55 06 …`（a,b,c,conf）| 扫码结果 |
| 板 → Pi | `$STOP,seq,req,station,idx` | 停车提问 |
| Pi → 板 | `$RSP,seq,req,YES\|NO` | 是不是目标色 |
| Pi → 板 | `$ARM,seq,Y,速度,时长ms` | 转一下（对中用）|
| 板 → Pi | `$DONE,seq,OK\|FAIL` | 动作完成 |
| Pi → 板 | `$AIM,seq,req,OK\|FAIL` | 对准了没有 |
| 板 → Pi | `$HELLO` / Pi → 板 `$ACK` | 开机握手（不回 ACK 车不动）|

站位编号用板子的锚点：`3`=M3 排爆球（idx 1~3 球位、0 桶口）、`4`=M4 转盘（0 对中、1 判色）、`5`=M5 安置区。

详见 `docs/serial_protocol.md`、`docs/protocol_cheatsheet.md`。

---

## 六、怎么跑

### 车上

```bash
cd ~/projects/car/pi
~/projects/hello/.venv/bin/python pi_main.py /dev/ttyUSB0          # 手动
sudo systemctl start car                                          # 或服务方式
tail -f ~/projects/car/logs/main.log
```

### 离线测试（不需要硬件）

```bash
cd ~/projects/car/sim
for t in test_*.py; do ~/projects/hello/.venv/bin/python "$t" | tail -1; done
```

| 测试 | 项数 | 覆盖 |
|---|---|---|
| `test_protocol.py` | 66 | 帧编解码、校验、ACK 重发、粘包 |
| `test_interop.py` | 56 | 与板子的完整对话（M3/M4/M5 各分支）|
| `test_demo_compat.py` | 43 | 演示脚本与主控一致性 |
| `test_servo.py` | 29 | 对中：方向、限幅、收敛、偏移 |
| `test_lease.py` | 14 | 相机租约与直连回退 |
| `test_stabilizer.py` | 11 | 目标稳定器 |
| `test_judge_settle.py` | 5 | M4 判色保护时间 |
| `test_pick.py` | 19 | 多候选挑选、判色=对中同一颗 |
| `test_m4_spin.py` | 10 | 转盘在转时不对中 |
| `test_grab_on.py` | 12 | 第几次识别成功才夹 |
| **合计** | **265** | |

---

## 七、关键设计（踩过坑才有）

| 设计 | 为什么 |
|---|---|
| 球**不看形状** | 同一颗球锥度实测 0.94~3.50 乱跳，按形状过滤会丢球 |
| 圆台**看锥度 + 面积最大** | 转盘在转，远端圆台会从画面中心飘过，按位置挑必被骗 |
| 判色与对中**必须同一颗** | 否则"判的是中间那颗，夹的是边上的" |
| 相机与夹爪不共线 → `--aim-offset-px` | 对"画面正中"没用，现场标定 −38 px |
| 对中容差 20 px | 50 px 时夹爪会顶到球 |
| 转盘**在转就不对中** | 追移动靶永远追不上，还会追到旁边那颗 |
| 判色 1 帧 + 0.15 s 保护 | 转盘只停 5 秒，省下的都是板子能夹的时间 |
| 三条兜底都回"继续" | 对中失败/桶口找不到/安置区认不出，都不让整车停在任务点 |

---

## 八、文档索引

| 文档 | 内容 |
|---|---|
| `docs/serial_protocol.md` | 协议全文（帧格式、校验、时序）|
| `docs/protocol_cheatsheet.md` | 一页速查 |
| `docs/visual_servo.md` | 视觉对中原理、参数推导、现场标定 |
| `docs/power_loss.md` | 掉电保护与 SD 卡只读方案 |
| `docs/file_triage.md` | 哪些文件上车要留、哪些可删 |
| `docs/todo_fault_tolerance.md` | 流程容错（已落地）|
| `docs/stm32_todo.md` | 电控侧待改清单 |
| `docs/new_card_no_network.md` | 新卡没网时的部署流程 |

---

## 九、致谢

`pi_vision/` 下全部代码、模型与工具由队友（扫码 + 安置区负责人）编写，
本仓库只是把它与主控一起备份、并补充了接口说明。
