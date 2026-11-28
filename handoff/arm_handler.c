/*
 * arm_handler.c —— 板子端实现 ARM 指令的参考代码（C99）
 *
 * 帧：$ARM,<seq>,<轴>,<速度>,<时长ms>*CC
 *      轴: Y 云台左右 / R 伸缩 / G 夹爪 / L 升降
 *
 * Pi 会一小步一小步地发，比如：
 *     $ARM,31,Y,30,120   往右转 30 速度、120ms
 *     $ARM,32,Y,-30,60   往左转 60ms
 * 板子做完发 $DONE,<seq>,OK 就行。
 *
 * 这段代码是给你对着抄的；放到你现有的 Servo / Stepper 驱动上即可。
 */

#include <stdint.h>
#include <string.h>

/* ---- 你现有的驱动（名字改成你自己的）---- */
extern void Servo_Timed_Run_Start(uint8_t ch, int16_t speed, uint32_t ms);
extern void Servo_Stop(uint8_t ch);
extern uint8_t Servo_IsBusy(uint8_t ch);
extern void SendCarFrame(const char *type, const char *fields);  /* 你现有的 */

#define ARM_AXIS_YAW    0U
#define ARM_AXIS_REACH  1U
#define ARM_AXIS_GRIP   2U
#define ARM_AXIS_LIFT   3U

static uint8_t  arm_busy = 0U;
static uint8_t  arm_axis = 0U;
static uint32_t arm_deadline_ms = 0U;      /* 用你自己的 tick 也行 */

static uint8_t AxisToServo(char c)
{
    switch (c)
    {
        case 'Y': return ARM_AXIS_YAW;
        case 'R': return ARM_AXIS_REACH;
        case 'G': return ARM_AXIS_GRIP;
        case 'L': return ARM_AXIS_LIFT;
        default:  return 0xFFU;
    }
}

/* 收到一条 ARM；返回 1 = 已接受 */
uint8_t Arm_Handle(const char *axis, int16_t speed, uint32_t ms)
{
    const uint8_t ax = AxisToServo(axis[0]);
    if (ax == 0xFFU || arm_busy != 0U)
    {
        return 0;                       /* 轴不认识 / 上一条还没做完 */
    }

    if (ax == ARM_AXIS_LIFT)
    {
        /* 升降是步进，按速度换算成脉冲；这里用占位实现 */
        /* Stepper_MoveRelative(speed, ms); */
    }
    else
    {
        Servo_Timed_Run_Start(ax, speed, ms);
    }

    arm_axis = ax;
    arm_busy = 1U;
    arm_deadline_ms = Now_ms() + ms;    /* Now_ms() 用你的系统 tick */
    return 1;
}

/* 主循环里每拍调用一次；做完了就回 DONE */
void Arm_Poll(void)
{
    static uint8_t done_reported = 1U;

    if (arm_busy == 0U)
    {
        return;
    }

    if (Now_ms() >= arm_deadline_ms)
    {
        if (arm_axis == ARM_AXIS_LIFT)
        {
            /* Stepper_StopSoft(); */
        }
        else
        {
            Servo_Stop(arm_axis);
        }
        arm_busy = 0U;
        done_reported = 0U;
    }

    if (arm_busy == 0U && done_reported == 0U)
    {
        SendCarFrame("DONE", "OK");     /* 你现有的组帧函数 */
        done_reported = 1U;
    }
}

/* ================================================================
 * 接到你现有的 TaskLink 里（HandleCarFrame 那段）：
 *
 *     if (strcmp(fields[0], "ARM") == 0 && count == 4)
 *     {
 *         int16_t speed = (int16_t)atoi(fields[2]);
 *         uint32_t ms   = (uint32_t)atoi(fields[3]);
 *         Arm_Handle(fields[1], speed, ms);
 *     }
 *     else if (strcmp(fields[0], "RSP") == 0) { ... 原有逻辑 ... }
 *
 * 记得把 CarMaxFields 从 4 提到 4 不变（ARM 正好 4 个字段：
 * 类型、帧序号、轴、速度、时长 —— 等等，这是 5 个！
 * 所以 CarMaxFields 要改成 5，或者把 ARM 的「轴」并进速度里。
 *
 * 推荐：CarMaxFields 改成 5（ACK/DONE 依然是 3 个字段，不冲突）。
 * ================================================================ */
