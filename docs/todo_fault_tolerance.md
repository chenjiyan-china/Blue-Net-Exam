# 待办：流程容错（别让车卡在某一步）

> 2026-11-30 记下，等用户说"改协议"的时候再做。

## 现状

某一步失败时，派会回"失败"指令：

| 场景 | 现在的回包 | 板子的反应 |
|---|---|---|
| M3 判色不匹配 | `RSP NO` | 去下一个球位（正常）|
| M3 对中没收敛 | `AIM OK`（`--aim-fallback ok` 默认）| 照样夹 ✅ |
| M3 **找不到桶** | 摆一圈还没找到 → `AIM FAIL` | `Mission_Stopped` + `DONE FAIL`，**整场停住** |
| M4 判色不匹配 | `RSP NO` | 回对中阶段等下一个（正常）|
| M5 找不到 C 号环 | `RSP NO` | 等待/停住 |

## 目标

**任何一步失败也要给板子一个"继续"的指令**，别停在任务点。

## 可选方案（等讨论）

1. 派这边兜底：桶口找不到 → 也回 `AIM OK`（盲放），
   加 `--bucket-fallback ok`（和 `--aim-fallback` 同款）。
2. 板子那边兜底：收到 `DONE FAIL` 后不 `Mission_Stopped`，
   而是跳到下一个任务点（需要电控改 `CarApp.c`）。
3. 混合：派回 `AIM OK` + 板子记一次"本步失败"，最后统计。

## 涉及文件

- `car/pi/pi_main.py`：`on_bucket_stop` / `on_zone_stop` 的失败分支
- `car/pi/serial_link.py`：可能要加 `RSP WARN` 之类的中间态
- 板子：`APP/CarApp.c` 的 `VisionAim()` 失败处理
