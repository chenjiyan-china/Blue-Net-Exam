# 电控侧待办（等对方问"还有什么没完成"时再提）

> 来源：`V1_树莓派联调包`（2026-11-27）代码审阅。这些**不是我的活**，
> 先记下来，联调前逐条跟电控确认。

## 一、会卡死流程的（优先）

| # | 位置 | 问题 | 建议 |
|---|---|---|---|
| 0 | `TaskLink.c` `#define CarMaxFields 4U` | **ARM 帧有 5 个字段**（类型、帧序号、轴、速度、时长），`SplitCarFrame()` 见到第 5 个逗号就 `return 0` → ARM 帧被整条丢弃、连 ACK 都没有 | 改成 `5U`（ACK/DONE/STOP/RSP 都不超过 4，改大不影响） |
| 1 | `TaskLink.c::HandleQrFrame` | `T_QR` 收到就 `qr_waiting=0`，**没有 ACK、没有重发**。这一帧丢半个字节，板子永远停在 `M1_Wait_Qr` | 板子加 2s 超时重发 `S_SCAN`；或 Pi 连发 2~3 次（我已做成连发 2 次） |
| 2 | `CarApp.c::M4_Mission_Work_Run` | `MISS` 后**无条件**再 `RequestDetect`，没有次数上限。Pi 若一直回 NO（颜色不对/镜头糊），原地死循环 | 加最多 5 次，超时 `Mission_Stopped` + `TaskLink_ReportArmDone(0)` |
| 3 | `TaskLink.c` 全文 | **没有心跳/断链检测**：Pi 挂了板子不知道，只会一直等 | 加"发出 STOP 后 N 秒没 RSP → `DONE,FAIL`" |

## 二、联调会误导的

| # | 位置 | 问题 | 建议 |
|---|---|---|---|
| 4 | `ArmMissionConfig.h` | `M3Object1To2Ms` / `M3Object2To3Ms` / `ArmDriveSpeed` 都是 **0**。车不动却会问"球位 2、球位 3"，Pi 看到的是同一幅画面 | 先把这几个填了再联调，否则球位判断没有意义 |
| 5 | `ArmMissionConfig.h` | 舵机速度/时长/升降高度几乎全是 0（注释里还留着"____ ms"没填） | 现场标定后填 |
| 6 | `CarApp.c::M3_Mission_Work_Exit` | 无条件 `TaskLink_ReportArmDone(1)`；但中途 `Mission_Stopped` 时前面已经发过 `FAIL` | 确认 `DONE` 以哪次为准；`report_pending` 清 0 后第二次不再发 |

## 三、小问题

| # | 位置 | 问题 |
|---|---|---|
| 7 | `TaskLink.c::HandleCarFrame` | 只对 ASCII 帧回 ACK，二进制帧无确认（与 #1 同源） |
| 8 | `TaskLink.c::ReadCarResult` | 要求 `count == 4`；Pi 只要多一个字段整帧就被丢，且**不回 ACK** —— 双方要锁死字段数 |
| 9 | `TaskLink.c::ReceiveByte` | `RX_CAR` 状态里遇到 `0xAA` 也会当新帧头重启，正文里如果真有 0xAA 会截断（ASCII 里不会出现，但值得知道） |

## 四、已确认对得上的（不用改）

- ASCII 的 XOR 校验、`ACK` 语义、`DONE` 格式 —— 和 Pi 侧实现一致
- 二进制 `AA55 + CRC8(0x07)` —— 我逐字节比对了文档示例，**完全一致**
- `T_QR` 载荷 `a,b,c,conf` 4 字节 —— 一致
- 颜色编号：A（小球）1=蓝 2=绿 3=红、B（圆台）1=红 2=黄 3=绿 4=浅蓝 5=深蓝 6=黑、C（安置区）1=红 2=蓝 3=黑 —— 一致
