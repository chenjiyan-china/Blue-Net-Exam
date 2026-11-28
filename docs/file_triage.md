# 文件清单与清理计划

> ⚠️ **2026-11-28 补记**：清理时 pi/qr/ 被删过一次，导致扫码那一路直接报
> ModuleNotFoundError: No module named 'qr'。已恢复。
> **pi/qr/ 是 pi_main 扫码要用的（必留）**，除非改成让队友的程序独占串口。
> 同理不要删：pi/colors.py（颜色表）、pi/serial_link.py（协议）。

> 上车跑之前，把目录收干净：**只留运行时必需的**。
> 现在先标记，调试全部完成后再统一删（用 `pi/cleanup_dev.py`）。

---

## 一、分类

图例：🟢 上车必需 · 🟡 一次性工具 · 🔵 调试/预览 · ⚪ 现场维护 · ❌ 产物

### 🟢 运行时必需（**永远别删**）

| 文件 | 作用 |
|---|---|
| `pi_main.py` | 主控状态机 |
| `serial_link.py` | 串口协议（RSP/PLACE/HELLO/去重/心跳） |
| `camera_conf.py` | 相机角色解析 + 相机档位 |
| `camera_lease.py` | 相机预热/复用 |
| `vision.py` | 视觉总入口（球/圆台/桶） |
| `ball_color.py` | 色球识别 |
| `detect_scene_v3.py` | 球/圆台分类 |
| `bucket.py` | 排爆桶识别（放球点校验用） |
| `vision_to_arm.py` | 像素 → 机械臂坐标 |
| `place_point.py` | 读 `place.json`（pi_main 依赖） |
| `qr/__init__.py` `qr/task.py` `qr/auto.py` | 二维码解析与解码 |
| `qr/scan.py` | 里面定义 `QR_PROFILE`，被 camera_lease 用 |
| `car.service` `install_service.sh` | 开机自启 |

### 🟡 一次性工具（配好就能删）

| 文件 | 什么时候删 |
|---|---|
| `cam_devices.py` | **相机绑定完成后**（`cameras.json` 生成了） |
| `calibrate.py` | **标定完成后**（`calib.json` 生成了） |
| `qr/README.md` `qr/samples/` | 二维码模块交付给别人之后 |

> ⚠️ 重刷系统 / 换相机口时要重新绑定 → 建议先留着，最后再删（也就 20KB）

### 🔵 调试/预览（**上车可以删**）

| 文件 | 作用 | 删了影响 |
|---|---|---|
| `webcam.py` | 颜色相机网页预览 | 无（运行时不依赖它了） |
| `webcam_qr.py` | 二维码相机网页预览 | 无 |
| `qrfocus.py` | 拧镜头对焦辅助 | 无 |
| `mission_test.py` | 流程联调（先扫码再认球） | 无 |
| `dual_test.py` | 双相机带宽压测 | 无 |
| `qr/analyze.py` | 批量分析二维码照片 | 无 |
| `qr/bench.py` | 新旧解码链路跑分 | 无 |

### ⚪ 现场维护（很小，建议留）

| 文件 | 作用 |
|---|---|
| `selfcheck.py` | 一条命令查环境（依赖/模块/配置/相机/串口） |
| `cam_kill.py` | 杀掉占着相机的进程 |
| `vscode_reset.sh` | 清理残留的 VSCode Server |
| `setup_sd_protect.sh` | 断电保护（commit=600 等） |
| `99-cam-roles.rules` | udev 固定相机名字（可选） |

### ❌ 产物（随手删）

| 路径 | 说明 |
|---|---|
| `__pycache__/` `qr/__pycache__/` | Python 缓存 |
| `qr_annotated.jpg` | 扫码工具的输出 |
| `out_*/` `qr_out/` | 分析产物 |

### 配置/数据（**在，但不进 git**）

| 文件 | 作用 |
|---|---|
| `cameras.json` | 相机绑定（每台车不同） |
| `calib.json` | 单应矩阵标定结果 |
| `place.json` | 放球点坐标 |

---

## 二、一键清理

```bash
cd ~/projects/car/pi

# 先看会删什么（默认只看不动）
python3 cleanup_dev.py

# 真的删（调试/预览 + 缓存产物）
python3 cleanup_dev.py --yes

# 连一次性工具一起删（标定/绑定都完成之后）
python3 cleanup_dev.py --yes --tools
```

**`--yes` 删的东西**：🔵 调试/预览 + ❌ 产物
**`--tools` 额外删**：`cam_devices.py`、`calibrate.py`、`qr/samples/`

删之前它会打印每个文件的路径和大小，并检查运行必需文件是否齐全（缺了就报错不删）。

---

## 三、上车前的最终形态

```
pi/
├── pi_main.py
├── serial_link.py
├── camera_conf.py
├── camera_lease.py
├── vision.py
├── ball_color.py
├── detect_scene_v3.py
├── bucket.py
├── vision_to_arm.py
├── place_point.py
├── qr/
│   ├── __init__.py
│   ├── task.py
│   ├── auto.py
│   └── scan.py
├── car.service
├── install_service.sh
├── selfcheck.py          （留着，现场排障）
├── cam_kill.py           （留着，很小）
├── cameras.json          （必需）
├── calib.json            （必需）
└── place.json            （必需）
```

大约 **16 个 .py + 3 个 json**，比现在少一半。

---

## 四、清理检查表

删完跑一遍：

```bash
python3 selfcheck.py
```

应该只剩三类提示（都正常）：

```
[!] calib.json / place.json  → 这两个必须在！没有就说明删错了
[!] 没找到 /dev/ttyUSB*      → 板子没插
```

然后：

```bash
sudo systemctl restart car.service
tail -f ~/projects/car/logs/main.log
```

看到 `[Pi] 握手成功` 就成了。
