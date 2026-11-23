#!/bin/bash
# 清理残留的 VSCode Server —— "SSH 能连、VSCode 连不上" 时跑这个
#
# 现象：终端 ssh 正常，但 VSCode Remote 一直卡在 "Setting up SSH Host" /
#       "Reconnecting" / 直接报连接失败。之前断电或拔线后最容易出现。
#
# 原因：VSCode 在树莓派上常驻一个 code-server 进程（还带 extensionHost、
#       fileWatcher、终端 shell 一堆子进程）。异常断开时这些进程**不会自己退**，
#       新的连接会去等一个"看起来还在"的旧会话，于是卡住。
#       杀掉它们，下次连接会重新拉起一份干净的。
#
# 用法：
#   bash vscode_reset.sh --check    # 只看现状（不杀）
#   bash vscode_reset.sh            # 杀掉残留进程（默认）
#   bash vscode_reset.sh --logs     # 顺便清掉旧日志（占空间）
#
# ⚠️ 不会删 ~/.vscode-server/cli/servers（那是 600MB 的程序本体，
#    删了要重新下载，2Mbps 热点下要十几分钟）

set -u
MODE="kill"
for a in "$@"; do
    case "$a" in
        --check) MODE="check" ;;
        --kill)  MODE="kill" ;;
        --logs)  MODE="kill+logs" ;;
        *) echo "未知参数: $a"; exit 2 ;;
    esac
done

VS=~/.vscode-server

echo "=== 当前 VSCode 相关进程 ==="
if pgrep -af "vscode-server" | grep -v pgrep; then
    echo
else
    echo "  （没有）"
    echo
fi

echo "=== 监听中的 socket ==="
ls -l /tmp/code-* 2>/dev/null | head -10 || echo "  （没有）"
echo

if [ "$MODE" = "check" ]; then
    echo "只看不杀。要清理请直接跑：bash $0"
    exit 0
fi

echo "=== 结束 code-server 进程 ==="
# 只杀 server 相关，不动我们自己的程序
pkill -f "\.vscode-server/cli/servers/.*/code-server" 2>/dev/null && echo "  code-server 已停"
pkill -f "\.vscode-server/cli/servers/.*/server/node" 2>/dev/null && echo "  server node 已停"
pkill -f "\.vscode-server/code-" 2>/dev/null && echo "  cli helper 已停"
pkill -f "\.vscode-server/extensions/.*/bin/" 2>/dev/null && echo "  扩展进程已停"

sleep 1

# 还活着的（可能是僵尸或卡在 IO），再来一遍强杀
LEFT=$(pgrep -f "\.vscode-server" | grep -v $$ || true)
if [ -n "$LEFT" ]; then
    echo "  仍有残留，强制结束: $LEFT"
    echo "$LEFT" | xargs -r kill -9 2>/dev/null || true
    sleep 0.5
fi

echo
echo "=== 清掉残留 socket ==="
rm -f /tmp/code-*.sock 2>/dev/null
ls /tmp/code-* >/dev/null 2>&1 && rm -rf /tmp/code-* 2>/dev/null
echo "  已清理"

if [ "$MODE" = "kill+logs" ]; then
    echo
    echo "=== 清理旧日志 ==="
    du -sh "$VS/data/logs" 2>/dev/null | sed 's/^/  清理前: /'
    rm -rf "$VS"/data/logs/* 2>/dev/null
    echo "  已清空"
fi

echo
echo "=== 现在的状态 ==="
if pgrep -af "vscode-server" | grep -v pgrep >/dev/null; then
    echo "  还有进程："
    pgrep -af "vscode-server" | grep -v pgrep | head -5
else
    echo "  ✓ 干净了，回电脑上重连 VSCode 即可"
fi
