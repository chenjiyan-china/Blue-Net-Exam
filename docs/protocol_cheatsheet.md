# 串口协议速查表 v1.1

> 树莓派（视觉） ⇄ 控制板（运动/机械臂）
> **115200 bps，8 数据位，1 停止位，无校验，无流控**
> 3.3V TTL，**必须共地**

**连接方式（v1.1 变更）**：车里只留了 2 个 USB 口——1 个给相机，1 个给数据。
所以串口走 **USB 转 TTL**，不是树莓派的 GPIO 排针。

| 平台 | 设备名 |
|---|---|
| 树莓派 + CH340/CP2102 转接板 | `/dev/ttyUSB0` |
| 树莓派 + 控制板 USB CDC 虚拟串口 | `/dev/ttyACM0` |
| Windows 调试 | `COM5`（以设备管理器为准） |

---

## 一、一帧长什么样

```
$GRAB,16,120.5,45.0,30.0,R*45\r\n
 │    │  │              │  └── 校验：前面所有字符的 XOR，两位大写十六进制
 │    │  │              └───── 参数，逗号分隔
 │    │  └──────────────────── 序号 1~999 循环
 │    └─────────────────────── 消息类型
 └──────────────────────────── 帧头
```

**校验范围：`$` 之后、`*` 之前的所有字符（不含 `$`、不含 `*`、不含 `\r\n`）。**

```c
uint8_t cs = 0;
for (char *p = body; *p; p++) cs ^= (uint8_t)*p;   // body = "GRAB,16,120.5,45.0,30.0,R"
// cs == 0x45
```

---

## 二、消息表

### 树莓派 → 控制板

| 类型 | 参数 | 含义 | 需 ACK |
|---|---|---|---|
| `TGT` | color,shape | 当前要抓的目标 | ✅ |
| **`TASK`** | A,B,C | **扫码结果**：排爆物/救援目标/安置区 | ✅ |
| `GRAB` | x,y,z,color | 抓取，**机械臂基座坐标 mm**（单点，旧写法） | ✅ |
| **`RSP`** | req_seq,ver,code,count,记录… | **多点结果帧**（推荐）：一条回 N 个目标 | ✅ |
| `PASS` | — | 本轮不抓，放行圆盘 | ✅ |
| `PLACE` | req,x,y,z,conf | **放置点**（排爆桶 / 安置区环心，0.1mm） | ✅ |
| `CLEAR` | req,x,y,z,conf | **安置区清场**：把环里小球拱出去（v1.4） | ✅ |
| **`HALT`** | reason | **请求立即停车**（`QR` / `MARK` / `SAFE`） | ✅ |
| **`RESUME`** | — | 允许继续前进 | ✅ |
| **`ALIGN`** | dx,dy | 相对标记的微调偏移（mm），可选 | ✅ |
| `DONE` | result | Pi 侧流程完成 | ✅ |
| **`HELLO`** | ver,caps | **启动握手**：Pi 起来先发，板子 ACK 后才开跑 | ✅ |
| `ERR` | code,msg | 错误上报 | ❌ |
| `HB` | — | 心跳，500ms | ❌ |

### 控制板 → 树莓派

| 类型 | 参数 | 含义 | 需 ACK |
|---|---|---|---|
| `STOP` | idx | 圆盘已停稳，工位号 | ✅ |
| **`PREP`** | cam,uses,profile | **预热相机**（`uses`=次数，不是毫秒） | ✅ |
| `ARRIVED` | — | 小车到位 | ✅ |
| **`HALTED`** | — | **已停稳**，可以拍照 | ✅ |
| `DONE` | result | 动作完成 `OK`/`FAIL` | ✅ |
| `STATE` | s | 当前状态广播 | ❌ |
| `ACK` | ack_seq | 确认收到 ack_seq 号消息 | ❌ |
| `NAK` | ack_seq,code | 拒绝 | ❌ |
| `ERR` | code,msg | 错误上报 | ❌ |
| `HB` | — | 心跳，500ms | ❌ |

### 字段取值

| 字段 | 可选值 |
|---|---|
| color | `R` 红 / `G` 绿 / `B` 蓝 / `Y` 黄 / `L` 浅蓝 / `D` 深蓝 / `K` 黑 / `?` 未知 |
| shape | `B` 球 / `F` 圆台 / `?` 未知 |
| result | `OK` / `FAIL` / `BUSY` |
| reason | `QR` 扫码 / `MARK` 到标记 / `SAFE` 安全 |

> **`TASK` 的三个参数直接对应二维码 `A+B+C`**：
> 例 `$TASK,40,G,D,K*41` = 排爆物绿、救援目标深蓝、安置区黑

### `RSP` 多点结果帧（v1.2）

```
$RSP,<seq>,<req_seq>,<ver>,<code>,<count>,<color>,<x>,<y>,<z>,<conf>[,...]*CC
```

| 字段 | 说明 |
|---|---|
| `req_seq` | 回的是哪条请求（**防迟到结果被当新结果**） |
| `ver` | 版本，当前 1 |
| `code` | `OK` / `PARTIAL` / `EMPTY` / `TIMEOUT` / `CAM` / `ABORT` |
| `count` | 记录条数 |
| 记录 | 颜色, x,y,z（**0.1mm 整数**）, 置信度 0~100 |

```
$RSP,41,16,1,OK,3,R,1205,450,344,95,B,800,505,344,88,G,1200,510,344,71
→ 3 个目标，坐标按 x 升序（图像从左到右）
```

> 一条 RSP 顶 N 条 GRAB：3 个目标从「3 来回 138B」降到「1 来回 75B」。

### 链路层（v1.2）

- `HB` 由**独立线程**每 500ms 发，`send_reliable` 阻塞期间不停发
- 重传帧**只回 ACK 不重复执行**（去重表 64 条）
- 行内出现第二个 `$` 时从**最后一个** `$` 重解（粘包自愈）

---

## 三、真实数据包（可直接对照抓包）

| 含义 | 方向 | ASCII | HEX |
|---|---|---|---|
| 心跳 | 双向 | `$HB,1*17\r\n` | `24 48 42 2C 31 2A 31 37 0D 0A` |
| 任务目标 | Pi→板 | `$TGT,12,R,F*7C\r\n` | `24 54 47 54 2C 31 32 2C 52 2C 46 2A 37 43 0D 0A` |
| **扫码结果** | Pi→板 | `$TASK,40,G,D,K*41\r\n` | `24 54 41 53 4B 2C 34 30 2C 47 2C 44 2C 4B 2A 34 31 0D 0A` |
| 小车到位 | 板→Pi | `$ARRIVED,10*72\r\n` | `24 41 52 52 49 56 45 44 2C 31 30 2A 37 32 0D 0A` |
| **请求停车** | Pi→板 | `$HALT,31,QR*10\r\n` | `24 48 41 4C 54 2C 33 31 2C 51 52 2A 31 30 0D 0A` |
| **已停稳** | 板→Pi | `$HALTED,32*3D\r\n` | `24 48 41 4C 54 45 44 2C 33 32 2A 33 44 0D 0A` |
| **继续前进** | Pi→板 | `$RESUME,33*35\r\n` | `24 52 45 53 55 4D 45 2C 33 33 2A 33 35 0D 0A` |
| 圆盘停稳 | 板→Pi | `$STOP,14,3*2E\r\n` | `24 53 54 4F 50 2C 31 34 2C 33 2A 32 45 0D 0A` |
| **抓取** | Pi→板 | `$GRAB,16,120.5,45.0,30.0,R*45\r\n` | `24 47 52 41 42 2C 31 36 2C 31 32 30 2E 35 2C 34 35 2E 30 2C 33 30 2E 30 2C 52 2A 34 35 0D 0A` |
| 放行 | Pi→板 | `$PASS,22*3D\r\n` | `24 50 41 53 53 2C 32 32 2A 33 44 0D 0A` |
| 动作完成 | 板→Pi | `$DONE,18,OK*0D\r\n` | `24 44 4F 4E 45 2C 31 38 2C 4F 4B 2A 30 44 0D 0A` |
| 确认 | 双向 | `$ACK,17,16*48\r\n` | `24 41 43 4B 2C 31 37 2C 31 36 2A 34 38 0D 0A` |

---

## 四、ACK / 重传 / 心跳

| 规则 | 值 |
|---|---|
| 业务消息 | 必须回 `ACK,<自己的序号>,<对方的序号>` |
| ACK 超时 | 200 ms |
| 重传次数 | 3 次 |
| 心跳 | 每 500 ms 一次，不回复 |
| 链路判死 | 1500 ms 收不到对方任何帧 |
| 断链动作 | **双方停止动作，机械臂停在原地** |

> ACK 帧自己也要带序号，第一个参数才是"我在确认谁"。

---

## 五、典型时序

### 5.1 扫码（v1.1 新增）

```
Pi → 板 : $HALT,31,QR*10        ← 我看到二维码了，停车
板 → Pi : $ACK,32,31*XX
板 → Pi : $HALTED,32*3D         ← 停稳了（含刹车距离）
Pi → 板 : $ACK,33,32*XX
（Pi 用全分辨率解码，约 100~300ms）
Pi → 板 : $TASK,40,G,D,K*41     ← 排爆物绿 / 救援目标深蓝 / 安置区黑
板 → Pi : $ACK,41,40*XX
Pi → 板 : $RESUME,42*XX         ← 可以继续走了
板 → Pi : $ACK,43,42*XX
```

> 如果车停在出发区就能读到 QR，这一整段可以省掉——直接发 `TASK` 即可。

### 5.2 排爆

```
板 → Pi : $ARRIVED,50*XX        ← 到达排爆区
Pi → 板 : $ACK,51,50*XX
Pi → 板 : $TGT,52,G,B*XX        ← 目标是绿色排爆物（球状）
板 → Pi : $ACK,53,52*XX
（机械臂抓取、放入排爆桶）
板 → Pi : $DONE,54,OK*XX
Pi → 板 : $ACK,55,54*XX
```

### 5.3 救援（转盘）

```
板 → Pi : $STOP,60,2*XX         ← 转盘停稳，2 号位
Pi → 板 : $ACK,61,60*XX
Pi → 板 : $GRAB,62,120.5,45.0,30.0,D*XX   ← 深蓝
板 → Pi : $ACK,63,62*XX
板 → Pi : $DONE,64,OK*XX
Pi → 板 : $ACK,65,64*XX
```

颜色不匹配时：

```
板 → Pi : $STOP,66,3*XX
Pi → 板 : $ACK,67,66*XX
Pi → 板 : $PASS,68*XX
板 → Pi : $ACK,69,68*XX
```

---

## 六、STM32 参考实现

```c
/* ---------- 发送 ---------- */
static uint16_t g_seq = 0;

void proto_send(const char *type, const char *args)
{
    char body[96];
    if (args && *args) snprintf(body, sizeof body, "%s,%u,%s", type, ++g_seq, args);
    else               snprintf(body, sizeof body, "%s,%u",    type, ++g_seq);

    uint8_t cs = 0;
    for (char *p = body; *p; p++) cs ^= (uint8_t)*p;

    char out[128];
    int n = snprintf(out, sizeof out, "$%s*%02X\r\n", body, cs);
    HAL_UART_Transmit(&huart2, (uint8_t *)out, n, 100);
}

/* ---------- 接收 ---------- */
void proto_rx_byte(uint8_t c)
{
    static char buf[128];
    static uint16_t len = 0;

    if (c == '$') { len = 0; return; }
    if (c == '\n') { buf[len] = 0; proto_parse(buf); len = 0; return; }
    if (len < sizeof(buf) - 1) buf[len++] = c;
}

/* ---------- 解析 ---------- */
void proto_parse(char *s)
{
    char *star = strrchr(s, '*');
    if (!star) return;

    uint8_t want = (uint8_t)strtol(star + 1, NULL, 16);
    uint8_t cs = 0;
    for (char *p = s; p < star; p++) cs ^= (uint8_t)*p;
    if (cs != want) { stat_crc_err++; return; }

    *star = 0;
    char *type = strtok(s, ",");
    char *seq  = strtok(NULL, ",");
    if (!type || !seq) return;

    proto_ack(atoi(seq));

    if (!strcmp(type, "TASK")) {
        char *a = strtok(NULL, ",");   /* 排爆物颜色 R/G/B */
        char *b = strtok(NULL, ",");   /* 救援目标 R/Y/G/L/D/K */
        char *c = strtok(NULL, ",");   /* 安置区 R/B/K */
    } else if (!strcmp(type, "HALT")) {
        /* 立即停车，停稳后回 $HALTED */
    } else if (!strcmp(type, "RESUME")) {
        /* 继续循迹 */
    } else if (!strcmp(type, "GRAB")) {
        /* x,y,z,color */
    } else if (!strcmp(type, "PASS")) {
        /* 放行圆盘 */
    } else if (!strcmp(type, "HB")) {
        /* 刷新心跳时间戳，不回 ACK */
    }
}

void proto_ack(uint16_t ack_seq)
{
    char args[16];
    snprintf(args, sizeof args, "%u", ack_seq);
    proto_send("ACK", args);
}
```

---

## 七、怎么自测

```bash
# 打印所有数据包样例（不需要硬件）
python demo_protocol.py --show

# 模拟一段对话
python demo_protocol.py --sim

# 接上 USB-TTL 当串口助手用
python demo_protocol.py --port COM5 --listen

# 主动发一条测试帧
python demo_protocol.py --port COM5 --send "HALT,1,QR"
```

---

## 八、最容易踩的三个坑

| 坑 | 现象 | 解决 |
|---|---|---|
| 校验算错（把 `$` 或 `*` 算进去） | 对方全部丢帧 | 只算 `$` 和 `*` **之间**的字符 |
| TX/RX 没交叉 | 能发不能收 | Pi TX→板 RX，Pi RX→板 TX |
| 忘记共地 | 时好时坏、随机丢字节 | GND 必须连 |

---

## 九、版本

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0 | 2026-11-12 | 初版：TGT/GRAB/PASS/STOP/ARRIVED/DONE/ACK/HB |
| v1.1 | 2026-11-12 | 新增 TASK / HALT / HALTED / RESUME / ALIGN；明确 USB 转串口 |
