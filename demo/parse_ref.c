/*
 * parse_ref.c —— 树莓派 ⇄ 控制板 串口帧解析参考实现（C99）
 *
 * 帧格式：$TYPE,seq,arg1,arg2,...*CC\r\n
 *   CC = '$' 之后、'*' 之前所有字符的 XOR，两位大写十六进制
 *
 * 这份代码是给你对着抄的，不依赖 HAL，STM32/PC 都能编译。
 * 完整字段说明见 serial_protocol.md。
 *
 * 典型用法（USART 中断里收字节，主循环里解析）：
 *
 *     static char  s_buf[160];
 *     static int   s_len = 0;
 *
 *     void HAL_UART_RxCpltCallback(...) {          // 收到 1 字节
 *         char c = rx_byte;
 *         if (c == '\n') {                          // 一帧结束
 *             s_buf[s_len] = 0;
 *             frame_t f;
 *             if (frame_parse(s_buf, &f)) {
 *                 on_frame(&f);                    // 你的处理
 *             }
 *             s_len = 0;
 *         } else if (s_len < (int)sizeof(s_buf) - 1) {
 *             s_buf[s_len++] = c;
 *         } else {
 *             s_len = 0;                            // 超长丢弃
 *         }
 *     }
 */

#include <stdint.h>
#include <string.h>
#include <stdio.h>
#include <ctype.h>

#define FRAME_MAX_FIELDS  12
#define FRAME_MAX_LEN     160

typedef struct {
    char  type[8];                             /* 消息类型，如 "RSP"   */
    int   seq;                                 /* 本帧序号             */
    int   nfields;                             /* 参数字段个数         */
    char  fields[FRAME_MAX_FIELDS][24];        /* 参数字段（字符串）   */
} frame_t;

/* ---------------------------------------------------------------- 校验 */
uint8_t frame_xor(const char *s, int n)
{
    uint8_t c = 0;
    for (int i = 0; i < n; i++) c ^= (uint8_t)s[i];
    return c;
}

/* ---------------------------------------------------------------- 取字段 */
int frame_int(const frame_t *f, int i, int def)
{
    if (!f || i < 0 || i >= f->nfields) return def;
    int v = 0;
    if (sscanf(f->fields[i], "%d", &v) != 1) return def;
    return v;
}

/* 0.1mm 整数 → 毫米浮点（RSP / PLACE 里的坐标就是这个格式） */
float frame_mm(const frame_t *f, int i)
{
    return frame_int(f, i, 0) / 10.0f;
}

/* ---------------------------------------------------------------- 解析 */
/*
 * 输入：一行完整数据（含 '$' 和 '*CC'，末尾 '\r\n' 可有可无）
 * 返回：1 = 解析成功且校验正确；0 = 丢弃
 */
int frame_parse(const char *line, frame_t *out)
{
    const char *dollar, *star, *p;
    char body[FRAME_MAX_LEN];
    int  blen, want;

    if (!line || !out) return 0;

    dollar = strchr(line, '$');
    if (!dollar) return 0;
    star = strrchr(dollar, '*');           /* '*' 之前不能有 '*' */
    if (!star || star <= dollar) return 0;

    blen = (int)(star - dollar - 1);       /* body = '$' 与 '*' 之间 */
    if (blen <= 0 || blen >= FRAME_MAX_LEN) return 0;
    memcpy(body, dollar + 1, blen);
    body[blen] = 0;

    if (sscanf(star + 1, "%x", (unsigned *)&want) != 1) return 0;
    if (frame_xor(body, blen) != (uint8_t)want) return 0;   /* 校验失败 */

    /* 切字段：TYPE,seq,arg... */
    memset(out, 0, sizeof(*out));
    p = body;
    while (p && *p && out->nfields < FRAME_MAX_FIELDS) {
        const char *comma = strchr(p, ',');
        int n = comma ? (int)(comma - p) : (int)strlen(p);
        if (n >= (int)sizeof(out->fields[0])) n = sizeof(out->fields[0]) - 1;

        if (out->type[0] == 0) {
            memcpy(out->type, p, n);
            out->type[n] = 0;
        } else if (out->seq == 0 && out->nfields == 0) {
            char tmp[24];
            memcpy(tmp, p, n); tmp[n] = 0;
            out->seq = atoi(tmp);
        } else {
            memcpy(out->fields[out->nfields], p, n);
            out->fields[out->nfields][n] = 0;
            out->nfields++;
        }
        p = comma ? comma + 1 : NULL;
    }
    return out->type[0] != 0;
}

/* ---------------------------------------------------------------- 组帧 */
/*
 * 组一帧：dst 至少 160 字节；返回写出的长度（不含结尾 0）
 * 例：frame_build(buf, "ACK", 17, "16");   -> "$ACK,17,16*48\r\n"
 */
int frame_build(char *dst, const char *type, int seq, const char *args)
{
    char body[FRAME_MAX_LEN];
    int  n, blen;
    uint8_t cs;

    if (args && args[0])
        blen = snprintf(body, sizeof(body), "%s,%d,%s", type, seq, args);
    else
        blen = snprintf(body, sizeof(body), "%s,%d", type, seq);
    if (blen <= 0 || blen >= (int)sizeof(body)) return 0;

    cs = frame_xor(body, blen);
    n = snprintf(dst, 160, "$%s*%02X\r\n", body, cs);
    return n;
}

/* ================================================================ 例子 */
#if 0   /* 改成 1 可以直接在 PC 上编译测试 */

/* RSP：多点结果帧（抓取目标）
 *   $RSP,41,16,1,OK,3,R,1205,450,344,95,B,800,505,344,88,G,1200,510,344,71*33
 *         │  │  │ │  │  └─ 每条 5 个字段：颜色, x, y, z(0.1mm), conf
 *         │  │  │ │  └── 条数
 *         │  │  │ └──── 结果码 OK/PARTIAL/EMPTY/TIMEOUT/CAM/ABORT
 *         │  │  └────── 版本（当前 1）
 *         │  └───────── 回应的请求号（板子这边 STOP 的 seq）
 *         └──────────── RSP 自己的 seq
 */
static void on_rsp(const frame_t *f)
{
    int req = frame_int(f, 0, -1);
    int ver = frame_int(f, 1, 0);
    const char *code = f->fields[2];
    int n = frame_int(f, 3, 0);

    printf("RSP req=%d ver=%d code=%s count=%d\n", req, ver, code, n);
    for (int i = 0; i < n; i++) {
        const char *color = f->fields[4 + i * 5];
        float x = frame_mm(f, 5 + i * 5);
        float y = frame_mm(f, 6 + i * 5);
        float z = frame_mm(f, 7 + i * 5);
        int   conf = frame_int(f, 8 + i * 5, 0);
        printf("   目标%d: 颜色=%s  x=%.1f y=%.1f z=%.1f  conf=%d\n",
               i + 1, color, x, y, z, conf);
    }
}

/* PLACE：放球点（排爆桶）
 *   $PLACE,42,16,2100,-2150,650,100*XX
 *           │  │  │    │     │   └─ 可信度
 *           │  │  │    │     └───── z(0.1mm) ≈ 650 = 65mm
 *           │  │  │    └─────────── y
 *           │  │  └──────────────── x
 *           │  └─────────────────── 回应的请求号
 *           └────────────────────── PLACE 自己的 seq
 */
static void on_place(const frame_t *f)
{
    printf("PLACE req=%d 放球点 (%.1f, %.1f, %.1f) conf=%d\n",
           frame_int(f, 0, -1), frame_mm(f, 1), frame_mm(f, 2),
           frame_mm(f, 3), frame_int(f, 4, 0));
}

static void on_frame(const frame_t *f)
{
    if (!strcmp(f->type, "RSP"))        on_rsp(f);
    else if (!strcmp(f->type, "PLACE")) on_place(f);
    else if (!strcmp(f->type, "HELLO")) printf("HELLO: Pi 已就绪\n");
    /* 其它类型照常回 ACK 即可（见下） */

    /* 业务帧回 ACK：$ACK,<本帧seq>,<新seq> —— 注意第一个参数是被确认的 seq */
    char ack[64];
    snprintf(ack, sizeof(ack), "%d", f->seq);
    char buf[160];
    frame_build(buf, "ACK", 1, ack);
    fputs(buf, stdout);              /* 实际应走 vUartSendArray 之类 */
}

int main(void)
{
    const char *lines[] = {
        "$HELLO,1,1,1*5F\r\n",
        "$RSP,41,16,1,OK,3,R,1205,450,344,95,B,800,505,344,88,G,1200,510,344,71*33\r\n",
        "$PLACE,42,16,2100,-2150,650,100*70\r\n",
        "$RSP,43,17,1,EMPTY,0*28\r\n",
    };
    for (unsigned i = 0; i < sizeof(lines) / sizeof(lines[0]); i++) {
        frame_t f;
        if (frame_parse(lines[i], &f)) on_frame(&f);
        else printf("坏帧: %s", lines[i]);
    }
    return 0;
}
#endif

/* ================================================================
 * v1.5 补丁：两条新消息
 *
 *   Pi → 板   $RSP,<seq>,<请求号>,YES|NO      （4 个字段，不再是长包）
 *   Pi → 板   $ARM,<seq>,<轴>,<速度>,<时长>   （5 个字段！）
 *
 * ⚠️ 你现有的 #define CarMaxFields 4U 必须改成 5U，
 *    否则 ARM 帧数到第 5 个逗号就整条丢弃。
 * ================================================================ */

/* 在 HandleCarFrame() 里加这两个分支： */
#if 0
static void OnCarFrame(const frame_t *f, uint8_t count)
{
    if (!strcmp(f->type, "RSP") && count == 4)
    {
        /* f->fields[0] = 请求号, f->fields[1] = "YES" / "NO" */
        int req = frame_int(f, 0, -1);
        const char *ans = f->fields[1];

        if (req != my_request_id) return;          /* 不是这次的回包 */

        if (!strcmp(ans, "YES"))
        {
            /* 对准了，可以夹 */
            detect_result = TASK_LINK_DETECT_MATCH;
        }
        else if (!strcmp(ans, "NO"))
        {
            detect_result = TASK_LINK_DETECT_MISS;
        }
    }
    else if (!strcmp(f->type, "ARM") && count == 5)
    {
        /* f->fields[0] = 轴, [1] = 速度, [2] = 时长ms */
        char    axis  = f->fields[0][0];
        int16_t speed = (int16_t)frame_int(f, 1, 0);
        uint32_t ms   = (uint32_t)frame_int(f, 2, 0);
        Arm_Handle(axis, speed, ms);               /* 见 arm_handler.c */
    }
}
#endif

/* 回 YES / NO 的组帧： */
#if 0
static void ReplyJudge(int request_id, int yes)
{
    char buf[64];
    /* 注意：不是 "$ACK"，是 "$RSP"；请求号原样带回 */
    frame_build(buf, "RSP", request_id, yes ? "YES" : "NO");
    SendString(buf);        /* 你现有的发送函数 */
}
#endif