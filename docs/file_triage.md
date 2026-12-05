# 文件清单与清理计划

> **2026-11-28 变更**：`pi/qr/` 已删除 —— 扫码解码改用队友的 `pi_vision.qr`
> （任务 1 归她）；相机取帧和串口协议仍在我这边。
> 不再需要 `pi/qr/`、`webcam_qr.py`、`qrfocus.py`、`mission_test.py`、`dual_test.py`。
>
> 别误删：`pi/colors.py`（颜色表）、`pi/serial_link.py`（协议）、`pi/camera_conf.py`。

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
| `car.service` `install_service.sh` | 开机自启 |

### 🟡 一次性工具（配好就能删）

| 文件 | 什么时候删 |
|---|---|
| `cam_devices.py` | **相机绑定完成后**（`cameras.json` 生成了） |

> ⚠️ 重刷系统 / 换相机口时要重新绑定 → 建议先留着，最后再删（也就 20KB）

### 🔵 调试/预览（**上车可以删**）

| 文件 | 作用 | 删了影响 |
|---|---|---|
| `webcam.py` | 颜色相机网页预览 | 无（运行时不依赖它了） |
| `webcam_qr.py` | 二维码相机网页预览 | 无 |
| `qrfocus.py` | 拧镜头对焦辅助 | 无 |
| `mission_test.py` | 流程联调（先扫码再认球） | 无 |
| `dual_test.py` | 双相机带宽压测 | 无 |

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

## 上车清理：`cleanup_dev.py`

以前是一张固定清单，现在**先看自启动配置**再决定：

```bash
python3 cleanup_dev.py              # 只列清单（默认，不动）
python3 cleanup_dev.py --yes        # 真删
python3 cleanup_dev.py --yes --tools  # 连一次性工具一起删
```

规则：

| 情况 | 处理 |
|---|---|
| `car.service` / `crontab` 里引用到的文件 | 🔒 **保留**（删了开机就起不来）|
| `REQUIRED` 里的运行必需文件 | 🟢 **保留**（删完还会检查）|
| 其余调试/预览工具 | 🗑 删除 |
| `__pycache__` / `*.jpg` 等产物 | 🗑 删除 |

### 各 .sh 的去留

| 文件 | 上车留？ | 原因 |
|---|---|---|
| `cam_kill.py` | **必留** | `car.service` 的 `ExecStartPre` 用它清相机 |
| `safe_off.sh` | **必留** | 断电前 sync + 停服务，防 SD 卡坏 |
| `wifi_diag.sh` | 留 | 现场没网时排查 |
| `setup_sd_protect.sh` | 留（可选）| 只有几 KB，临时想开保护能用 |
| `start_car.sh` | 可删 | **只有用 crontab 自启才需要**；用 systemd 就不用了 |
| `install_cron.sh` | 可删 | 装 crontab 自启时用一次 |
| `install_service.sh` | 可删 | 装 systemd 服务时用一次（但重装 unit 时还要用）|
| `vscode_reset.sh` | 可删 | 清 VS Code 远程缓存 |

> `start_car.sh` 删了也没关系：`car.service` 是直接 `ExecStart=python pi_main.py`，
> 不经过它；而且仓库里有备份，要用时再拷回来。
### 诊断 / 扫描类工具

| 文件 | 上车留？ | 说明 |
|---|---|---|
| `diag_*.py` | **不留**（通配匹配）| 球识别 / 深蓝浅蓝 / 转盘转速 / 面积 / 转盘全景 / 判色 的现场诊断 |
| `check_undefined.py` | **不留** | 扫"用了但没定义"的名字，纯开发期工具 |
| `webcam.py` / `webcam_qr.py` | 不留 | 网页预览 |
| `cam_kill.py` | **必留** | `car.service` 的 `ExecStartPre` 引用它 → 清理脚本会自动保留 |

> 规则：`cleanup_dev.py` 会先读 `systemctl cat car` + `crontab -l`，
> **被自启动引用的一律保留**；没被引用的诊断工具全部删掉。