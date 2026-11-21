# 树莓派 ⇄ 控制板 串口协议 v1.1

> 适用：树莓派 4B（视觉）↔ STM32/控制板（运动与机械臂）
> 物理层：UART，**115200 bps，8 数据位，1 停止位，无校验，无流控**
> 电平：3.3V TTL，**必须共地**
> **连接方式（v1.1）：树莓派 USB 口 → USB 转 TTL 模块 → 控制板**，
> 因为车内只为树莓派引出 2 个 USB 口（1 相机 + 1 数据）。
> 设备名：`/dev/ttyUSB0`（转接板）或 `/dev/ttyACM0`（控制板 CDC）

---

## 1. 帧格式

```
$TYPE,seq,field1,field2,...*CC\r\n
 │    │   │                 │  └─ 回车换行
 │    │   │                 └──── 校验：前面所有字符(不含$)的 XOR，两位大写十六进制
 │    │   └────────────────────── 参数，逗号分隔
 │    └────────────────────────── 序号 1~999，循环
 └─────────────────────────────── 消息类型，3 个字母
```

**示例**

```
$GRAB,7,123.5,45.0,30.0,R*5C\r\n
$ACK,3,7*2D\r\n
$DONE,9,OK*1B\r\n
```

**规则**

| 项 | 规定 |
|---|---|
| 帧首 | `$` |
| 帧尾 | `\r\n` |
| 最大长度 | 128 字节 |
| 编码 | ASCII，**不允许中文/全角字符** |
| 大小写 | 类型大写，参数小写/数字 |
| 非法帧 | 丢弃，不回复（避免雪崩） |

---

## 2. 消息表

### 2.1 树莓派 → 控制板

| TYPE | 参数 | 含义 | 需 ACK |
|---|---|---|---|
| `TGT` | color,shape | 任务目标（如 `R,B` 红球） | ✅ |
| `TASK` | A,B,C | **扫码结果**：排爆物/救援目标/安置区 | ✅ |
| `GRAB` | x,y,z,color | 抓取。x,y,z = **机械臂基座坐标，单位 mm** | ✅ |
| **`RSP`** | req_seq,ver,code,count,记录… | **多点结果帧**（见 §2.3），新代码优先用它 | ✅ |
| `PASS` | — | 本轮不抓，放行圆盘 | ✅ |
| `HALT` | reason | **请求立即停车**（`QR`/`MARK`/`SAFE`） | ✅ |
| `RESUME` | — | 允许继续前进 | ✅ |
| `ALIGN` | dx,dy | 相对标记的微调偏移（mm，可选） | ✅ |
| `PLACE` | slot | 放到第 slot 个位置 | ✅ |
| `DONE` | result | 树莓派侧流程完成 | ✅ |
| `ERR` | code,msg | 错误上报 | ❌ |
| `HB` | — | 心跳，每 500ms 一次 | ❌ |

### 2.2 控制板 → 树莓派

| TYPE | 参数 | 含义 | 需 ACK |
|---|---|---|---|
| `STOP` | idx | 圆盘已停稳，工位号 idx | ✅ |
| **`PREP`** | cam,uses,profile | **预热相机**（移动空档发，不阻塞）；`uses` 是**次数不是毫秒** | ✅ |
| `ARRIVED` | — | 小车已到位 | ✅ |
| `HALTED` | — | **已停稳**，可以拍照 | ✅ |
| `DONE` | result | 动作完成，`OK` / `FAIL` | ✅ |
| `STATE` | s | 当前状态广播 | ❌ |
| `ACK` | ack_seq | 确认收到 ack_seq 号消息 | ❌ |
| `NAK` | ack_seq,code | 拒绝，code 说明原因 | ❌ |
| `ERR` | code,msg | 错误上报 | ❌ |
| `HB` | — | 心跳，每 500ms 一次 | ❌ |

---

## 2.3 `RSP` 多点结果帧（v1.2 新增）

```
$RSP,<seq>,<req_seq>,<ver>,<code>,<count>,<color>,<x>,<y>,<z>,<conf>[,...]*CC
```

| 字段 | 说明 |
|---|---|
| `req_seq` | 被回应的那条请求的 seq —— **板子据此对上号**，防止迟到的结果被当成本轮的新结果 |
| `ver` | 帧版本，当前 `1`；以后加字段只升版本，**不靠长度猜** |
| `code` | `OK` / `PARTIAL` / `EMPTY` / `TIMEOUT` / `CAM` / `ABORT` |
| `count` | 后面有几条记录（0~N） |
| 记录 | `color` 颜色码；`x,y,z` = **0.1mm 整数**（1205 = 120.5mm）；`conf` 置信度 0~100 |

**示例（三颗球）**

```
$RSP,41,16,1,OK,3,R,1205,450,344,95,B,800,505,344,88,G,1200,510,344,71*XX
```

- 记录**按 x 升序**（= 图像从左到右），与板子的"最左优先"约定一致
- `EMPTY` = 确实什么也没看到（**不是错误**）；`PARTIAL` = 只认出部分，`count>0`
- **一条 RSP 代替 N 条 `GRAB`**：3 个目标从「3 个来回 + 138B」降到「1 个来回 + 约 75B」
- `GRAB` 保留给单点场景；新代码优先用 `RSP`

## 2.4 链路层行为（v1.2）

| 机制 | 行为 |
|---|---|
| **心跳独立线程** | `HB` 由后台线程每 500ms 发，**`send_reliable` 阻塞（最长 800ms）期间也不停发** |
| **重传去重** | 接收端记录最近 64 个 `(TYPE, seq)`；重复帧**只回 ACK、不再交给业务层**（防 `GRAB` 执行两次） |
| **重同步** | 一行里出现第二个 `$` 时，从**最后一个** `$` 重新解析（粘包/截断自愈） |

> 早期版本心跳只在主循环里发，`send_reliable` 一阻塞就可能撞上 1.5s 判死 —— 这是 v1.2 修的主要问题。

### 2.5 `PREP` 相机预热（v1.2）

```
$PREP,<seq>,<cam>,<uses>,<profile>*CC
```

| 字段 | 说明 |
|---|---|
| `cam` | `M` 主摄（预留 `A` 备用） |
| `uses` | 这台相机接下来要被**几次任务**消费（**次数，不是毫秒**） |
| `profile` | `main` / `color` / `qr`，对应 `webcam.py::CAMERA_PROFILES` |

- **板子应该在车移动的空档发**，Pi 收到后立刻在后台开相机并开始取帧，**不阻塞、不回结果**（只需 ACK）
- 实测冷开相机 + 等自动白平衡收敛 **1.5~2s**，而解码只要 0.2~0.6s —— 预热省的就是这 1.5s
- 空闲窗口 = `15s × uses`（`uses` 用完就释放，不会白占相机）

---

## 3. 字段取值

### color（颜色）

| 值 | 含义 |
|---|---|
| `R` | 红 |
| `G` | 绿 |
| `B` | 蓝 |
| `Y` | 黄 |
| `L` | 浅蓝（PLA，S 低 V 高） |
| `D` | 深蓝（ABS，S 高 V 低） |
| `K` | 黑 |
| `?` | 未识别 |

### shape（形状）

| 值 | 含义 |
|---|---|
| `B` | 球 ball |
| `F` | 圆台 frustum |
| `?` | 未知 |

### result

| 值 | 含义 |
|---|---|
| `OK` | 成功 |
| `FAIL` | 失败 |
| `BUSY` | 忙，稍后重试 |

### 错误码

| code | 含义 |
|---|---|
| `1` | 校验错误 |
| `2` | 未知类型 |
| `3` | 参数越界 |
| `4` | 执行超时 |
| `5` | 机械臂不可达 |
| `9` | 内部错误 |

---

## 4. 时序约定

| 项目 | 数值 | 说明 |
|---|---|---|
| 波特率 | 115200 | 一帧 ~20 字节 ≈ 1.7ms |
| ACK 超时 | 200ms | 超时重发 |
| 重发次数 | 3 次 | 3 次都失败 → 判定链路故障 |
| 心跳周期 | 500ms | 双向独立发送 |
| 链路判死 | 1500ms | 收不到对方心跳 → 安全停机 |
| 圆盘停车窗口 | 4~5s | 视觉检测必须在窗口内完成 |

**链路判死的动作**：双方各自进入安全状态——机械臂停在原地、圆盘不转、不放新的抓取。

---

## 5. 典型交互时序

### 5.1 上电握手

```
Pi  → MCU : $HB,1*xx
MCU → Pi  : $HB,1*xx
MCU → Pi  : $STATE,2,IDLE*xx
```

### 5.2 完成任务（扫码 → 抓取）

```
MCU → Pi  : $ARRIVED,10*xx
Pi  → MCU : $ACK,11,10*xx
Pi  → MCU : $TGT,12,R,B*xx
MCU → Pi  : $ACK,13,12*xx

（小车移动到任务点，圆盘转到一个圆台后停下）
MCU → Pi  : $STOP,14,3*xx
Pi  → MCU : $ACK,15,14*xx

（Pi 拍一帧，识别为红色圆台）
Pi  → MCU : $GRAB,16,120.5,45.0,30.0,R*xx
MCU → Pi  : $ACK,17,16*xx
（机械臂动作 2.5s）
MCU → Pi  : $DONE,18,OK*xx
Pi  → MCU : $ACK,19,18*xx
```

### 5.3 颜色不匹配

```
MCU → Pi  : $STOP,20,4*xx
Pi  → MCU : $ACK,21,20*xx
Pi  → MCU : $PASS,22*xx       ← 不抓，让圆盘继续转
MCU → Pi  : $ACK,23,22*xx
```

### 5.4 扫码停车（v1.1）

二维码立在 A 字架上、出发区正前方。如果车在出发区就能读到，可跳过停车直接发 `TASK`；
若必须靠近才能读，则：

```
Pi  → MCU : $HALT,30,QR*xx        ← 我看到二维码了，请停车
MCU → Pi  : $ACK,31,30*xx
MCU → Pi  : $HALTED,32*xx         ← 已停稳（含刹车距离）
Pi  → MCU : $ACK,33,32*xx

（Pi 用全分辨率解码，100~300ms）

Pi  → MCU : $TASK,34,G,D,K*xx     ← 绿排爆物 / 深蓝救援 / 黑安置区
MCU → Pi  : $ACK,35,34*xx
Pi  → MCU : $RESUME,36*xx         ← 可以继续走
MCU → Pi  : $ACK,37,36*xx
```

> `HALT` 发出到 `HALTED` 之间的时间 × 车速 = **刹车距离**，必须实测。

---

## 6. 状态机（双方）

```
        ┌────────┐
        │  IDLE  │
        └───┬────┘
            │ 收到任务
        ┌───▼────┐
        │MOVING  │ 小车前往任务点
        └───┬────┘
            │ ARRIVED
        ┌───▼────┐
        │WAIT_STOP│ 等圆盘停稳
        └───┬────┘
            │ STOP
        ┌───▼────┐
        │ DETECT │ Pi 识别（<200ms）
        └───┬────┘
       ┌────┴─────┐
  匹配 │          │ 不匹配
  ┌────▼───┐  ┌───▼────┐
  │ GRAB   │  │  PASS  │
  └────┬───┘  └───┬────┘
       │ DONE     │
  ┌────▼───┐  ┌───▼────┐
  │ PLACE  │  │ NEXT   │
  └────┬───┘  └────────┘
       │
  ┌────▼───┐
  │ FINISH │
  └────────┘
```

---

## 7. STM32 侧参考实现（伪代码）

```c
// ---- 发送 ----
void send_msg(const char *type, uint16_t seq, const char *fields) {
    char body[96];
    if (fields && strlen(fields))
        snprintf(body, sizeof(body), "%s,%u,%s", type, seq, fields);
    else
        snprintf(body, sizeof(body), "%s,%u", type, seq);

    uint8_t cs = 0;
    for (char *p = body; *p; p++) cs ^= (uint8_t)*p;

    printf("$%s*%02X\r\n", body, cs);     // 或 HAL_UART_Transmit
}

// ---- 接收（在 UART 中断里逐字节喂）----
void uart_rx_byte(uint8_t c) {
    static char buf[128];
    static uint16_t len = 0;

    if (c == '$') { len = 0; return; }        // 帧首，重置
    if (c == '\n') { buf[len] = 0; parse_frame(buf); len = 0; return; }
    if (len < sizeof(buf) - 1) buf[len++] = c;
}

// ---- 解析 ----
void parse_frame(char *s) {
    char *star = strrchr(s, '*');
    if (!star) return;
    uint8_t want = (uint8_t)strtol(star + 1, NULL, 16);

    uint8_t cs = 0;
    for (char *p = s; p < star; p++) cs ^= (uint8_t)*p;
    if (cs != want) { errors++; return; }     // 校验失败丢弃

    *star = 0;
    char *type = strtok(s, ",");
    char *seq  = strtok(NULL, ",");
    ...
}
```

---

## 8. 调试建议

1. **先只跑心跳**：双方各发 `$HB,n`，能稳定收发再往下做
2. **用 USB-TTL 抓包**：把 TX 线并到电脑的串口，用串口助手看原始字节
3. **准备一个"回环测试"**：PC 上用 `stm32_sim.py` 模拟控制板，Pi 端不用改
4. **务必加超时**：宁可停住，也不要让机械臂收不到指令还在动

---

## 9. 版本

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0 | 2026-11-12 | 初版：TGT / GRAB / PASS / STOP / ARRIVED / DONE / ACK / HB |
| v1.1 | 2026-11-12 | 新增 `TASK`（扫码结果）、`HALT` / `HALTED` / `RESUME`（扫码停车）、`ALIGN`（标记微调）；补充浅蓝 `L` / 深蓝 `D` 颜色码；物理层改为 USB 转串口 |
