# 频繁断电怎么办（纯软件方案）

> 适用场景：车上调试时经常直接拔电/掉线，暂时不能加 UPS、不能加开关。
> 结论先行：**断电丢数据无法根除，但能把"坏卡"的概率压到很低**，三个脚本搞定。

---

## 一、先搞清楚：断电到底坏在哪

树莓派跑的是 **ext4 文件系统 + 日志（journal）**：

```
你写文件 → 先写进内存（page cache）→ 每 5 秒刷一次到 SD 卡
                                        ↑
                                   断电就断在这个窗口里
```

| 情况 | 后果 |
|---|---|
| 断电时刚好在刷盘 | 可能写坏**元数据**（目录结构），严重时卡起不来 |
| 断电时数据还在内存里 | 最多丢最近 5 秒的改动，**文件系统本身没事** |
| 反复断电 | SD 卡的写入寿命被消耗，坏块增多 |

所以目标不是"不丢数据"，而是：

1. **缩小刷盘窗口**（5 秒 → 10 分钟）
2. **减少写卡总量**（日志、swap）
3. **把零散小写入攒成批**

---

## 二、一条命令搞定（三个手段）

```bash
cd ~/projects/car/pi

# 先看要改什么（不改任何东西）
bash setup_sd_protect.sh --dry-run

# 确认没问题再真改
sudo bash setup_sd_protect.sh

# 重启生效
sudo reboot
```

它做了三件事：

| 手段 | 效果 |
|---|---|
| `/etc/fstab` 根分区加 `commit=600` | 强制刷盘从 **5 秒 → 10 分钟**，危险窗口缩小 120 倍 |
| journald 改 `Storage=volatile` | 系统日志写内存，不再写卡 |
| `vm.dirty_*` 调大 + `swappiness=10` | 小写入攒批、少往 swap 搬 |

> ⚠️ 改 fstab 有风险（改错开不了机）。脚本会**先备份**成 `/etc/fstab.bak-时间戳`，
> 真开不了机就把 SD 卡插电脑上，把备份改回 `/etc/fstab`。
>
> 撤销：`sudo bash setup_sd_protect.sh --revert`

### 关于 swap

这台机器实测 **swap 已用 600MB+**（VSCode 很吃内存）。所以脚本**默认不关 swap**，只把
`swappiness` 从 60 降到 10。

比赛前一晚确认不连 VSCode 了，可以真关掉：

```bash
sudo bash setup_sd_protect.sh --swap-off
```

---

## 三、比赛日终极方案：只读根分区（Overlay FS）

前面那些手段只是"降低概率"。**真正能免疫断电的是把根分区变只读**：

```
根分区只读  →  所有写入都进内存  →  断电最多丢内存里的东西，文件系统结构动不了
```

开启：

```bash
sudo raspi-config
#  → 4 Performance Options → P2 Overlay File System → 启用
#  重启后根分区变成只读
```

**代价**（所以平时别开）：

| 影响 | 说明 |
|---|---|
| 改的代码**重启就没了** | 所有写入都在内存里 |
| 装包/改配置**不保存** | 同 |
| 关闭后恢复正常 | `raspi-config` 里再关掉，或拔卡改 `cmdline.txt` |

**推荐用法**：

```
平时：正常读写，随便改代码
比赛前：代码定稿 → 备份到 U 盘/电脑 → 开 Overlay → 之后怎么断电都不怕
```

> ⚠️ 开 Overlay 前务必把最终代码 **push 到 GitHub**，因为卡上改的东西重启就没了。

---

## 四、附带问题：断电后 VSCode 连不上

### 现象

```
终端 ssh pi@xxx        ✅ 能连
VSCode Remote-SSH      ❌ 一直卡 "Setting up SSH Host" / 重连失败
```

### 原因：**不是文件系统坏了**，是 VSCode 的服务进程没退

VSCode 在树莓派上常驻一整套进程（`code-server` + 主 node + extensionHost + fileWatcher + 终端 shell）。
**异常断开（断电、拔网线、关电脑）时这些进程不会自己退出。**

实测这台机器上现在还挂着 **两套**：

```
2089  .../Stable-8a14f0cc.../code-server     ← 19:45 启动的旧实例（已经没用了）
3565  .../Stable-69047191.../code-server     ← 21:34 启动的当前实例
```

两套一起跑：
- 吃掉 1GB+ 内存（所以 swap 才用了 600MB）
- 旧实例还占着 socket（`/tmp/code-xxxxxxxx`），新连接可能连到"看起来还在"的旧会话 → 卡住

### 解法：跑一个脚本

```bash
cd ~/projects/car/pi

bash vscode_reset.sh --check    # 只看现在有几套、占着哪些 socket
bash vscode_reset.sh            # 杀掉残留，下次连接会重新拉一份干净的
bash vscode_reset.sh --logs     # 顺便清旧日志（占空间）
```

然后回电脑上重连即可。

**它不会删** `~/.vscode-server/cli/servers`（那是 600MB 的程序本体，删了要重新下载，
2Mbps 热点下要十几分钟）。

### 怎么少踩这个坑

| 做法 | 说明 |
|---|---|
| 断电/拔线后**先跑一次 `vscode_reset.sh`** | 一劳永逸 |
| 不用 VSCode 时**关掉它** | 它一直在后台吃内存和 IO |
| 车上的程序用 **systemd 启动** | 这样 VSCode 掉线不影响程序跑（见 README） |

---

## 五、两个问题别混在一起

| | 断电保护 | VSCode 连不上 |
|---|---|---|
| 根因 | ext4 刷盘窗口 | 残留的 server 进程 |
| 表现 | 卡起不来 / 文件损坏 | ssh 能连，VSCode 卡住 |
| 解决 | `setup_sd_protect.sh` | `vscode_reset.sh` |
| 能根治吗 | 概率降到很低（Overlay 可免疫） | 能（杀进程就好） |

---

## 六、检查清单

上车前/断电后，按顺序跑：

```bash
# 1. 系统层面
findmnt -no OPTIONS /              # 应该看到 commit=600,noatime
free -h                            # swap 用得少才健康

# 2. VSCode 层面（连不上时）
bash vscode_reset.sh --check

# 3. 程序层面
python3 cam_devices.py --check     # 两台相机都在
python3 mission_test.py            # 流程能跑通
```

---

## 五、2026-11-28 复查（要经常断电了，先看这里）

当时的实测数据：

| 项 | 数值 | 说明 |
|---|---|---|
| 根分区挂载 | `rw,noatime` | **没有 `commit=600`** —— `setup_sd_protect.sh` 还没跑 |
| journald | `/var/log/journal` 只有 4 KB | 基本等于"日志写内存"，问题不大 |
| swappiness | 60（默认） | 偏高，可以调 10 |
| 回写间隔 | 5 秒（默认 500） | 危险窗口就是这个 5 秒 |
| 开机 33 分钟写入 | **约 38 MB** | 大头是 `.vscode-server`（3.8 GB，5 个版本） |
| 健康 | `throttled=0x0`、30 °C、40% 占用 | 供电和温度都正常 |
| mmc 报错 | 无 | 卡还没坏，但型号是杂牌 SK32G（2023-09） |

**结论：会。** 只要"拔电时正在写盘"，就还是可能像上次那样卡死（绿
灯常亮、ssh 连不上）。而且现在要频繁断电，撞上的机会变多了。

### 按性价比做这三件（都不影响比赛）

1. **跑一次保护脚本**（要 sudo 密码，只能你自己来）

   `ash
   cd ~/projects/car/pi
   sudo bash setup_sd_protect.sh --dry-run   # 先看
   sudo bash setup_sd_protect.sh             # 再改
   sudo reboot
   `

   改完 `/proc/mounts` 里应该能看到 `commit=600`。

2. **断开 vscode 再删旧版本**（省 2.6 GB，写入明显变少）

   `ash
   # 保留最近用的那个，其余四个删掉（VS Code 需要时会自己重下）
   ls -1dt ~/.vscode-server/cli/servers/Stable-* | tail -n +2 | xargs rm -rf
   `

3. **拔电前 3 秒**：能 ssh 就执行

   `ash
   bash ~/projects/car/pi/safe_off.sh --sync   # 只刷盘
   bash ~/projects/car/pi/safe_off.sh          # 刷盘 + 关机
   `

   连不上就**等灯不闪了再拔**（绿灯常亮=在写卡，这时拔最危险）。

### 我们自己的程序会不会写卡？

不会。`pi_main` 跑起来只在内存里处理，除非显式 `--save`；
串口日志只打到终端。所以**断电风险来自系统（vscode / 日志 / 更新），
不是来自我们的代码**。
## 现成脚本（2026-12-05）

```bash
# 开启只读根分区（装 overlayroot + 改 cmdline，重启后生效）
sudo bash ~/projects/car/pi/enable_overlay.sh
sudo reboot

# 想临时改代码/配置：先关掉，改完再开
sudo bash ~/projects/car/pi/disable_overlay.sh
sudo reboot
```

开关的本质就是 `/boot/firmware/cmdline.txt` 里有没有 `overlayroot=tmpfs`；
启动分区不受 overlay 影响，所以这两个脚本在只读模式下也能跑。

**开启后要注意：**
- 重启前在卡上做的任何修改都会丢（包括 VS Code 远程保存的文件）
- 日志写进内存（`~/projects/car/logs/main.log`），重启就没了 —— 要留就
  `cp ~/projects/car/logs/main.log /boot/firmware/`（启动分区不 overlay）
- 断电恢复成卡上原来的状态，这正是我们想要的