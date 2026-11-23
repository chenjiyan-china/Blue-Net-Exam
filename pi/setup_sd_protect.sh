#!/bin/bash
# 减缓"直接断电"损坏 SD 卡 —— 纯软件，不动硬件
#
# 原理：断电丢数据本身无法避免，但可以
#   ① 把"每 5 秒刷一次盘"改成"每 10 分钟"，缩小危险窗口
#   ② 让日志写内存不写卡
#   ③ 关掉 swap（它只会增加写卡次数）
#   ④ 拉长内核回写间隔，把零散小写入攒成批
#
# 用法：
#   sudo bash setup_sd_protect.sh --dry-run   # 只看要改什么
#   sudo bash setup_sd_protect.sh             # 真的改
#   sudo bash setup_sd_protect.sh --revert    # 撤销（恢复备份的 fstab）
#
# 改完会提示重启。重启前请确认 /etc/fstab 内容正常（备份就在同目录）。

set -u

FSTAB=/etc/fstab
DRY=0
REVERT=0
SWAP_OFF=0
for a in "$@"; do
    case "$a" in
        --dry-run)  DRY=1 ;;
        --revert)   REVERT=1 ;;
        --swap-off) SWAP_OFF=1 ;;
        *) echo "未知参数: $a"; exit 2 ;;
    esac
done

say() { printf '%s\n' "$*"; }
run() {
    if [ "$DRY" = "1" ]; then
        say "  [dry] $*"
    else
        say "  $*"
        eval "$@"
    fi
}

if [ "$DRY" != "1" ] && [ "$(id -u)" != "0" ]; then
    echo "请用 sudo 运行（只预览可以不加 sudo，加 --dry-run）"
    exit 1
fi

# ---------------------------------------------------------------- 撤销
if [ "$REVERT" = "1" ]; then
    BAK=$(ls -1t /etc/fstab.bak-* 2>/dev/null | head -1)
    [ -n "$BAK" ] || { echo "没找到 fstab 备份"; exit 1; }
    say "恢复 $BAK -> $FSTAB"
    run "cp '$BAK' '$FSTAB'"
    run "rm -f /etc/systemd/journald.conf.d/99-volatile.conf"
    run "rm -f /etc/sysctl.d/99-sd.conf"
    say "已撤销，建议重启：sudo reboot"
    exit 0
fi

say "=== 1. 根分区：加 commit=600（10 分钟才强制落盘）+ noatime ==="
ROOT=$(grep -E '^[^#].*[[:space:]]/[[:space:]]' "$FSTAB" | head -1)
if [ -z "$ROOT" ]; then
    say "  ! 没找到根分区那一行，跳过"
else
    say "  当前: $ROOT"
    NEW=$(printf '%s\n' "$ROOT" | awk '{
        n=split($4, o, ",");
        has_c=0; has_a=0;
        for (i=1;i<=n;i++) {
            if (o[i] ~ /^commit=/) has_c=1;
            if (o[i] == "noatime") has_a=1;
        }
        if (!has_c) $4=$4",commit=600";
        if (!has_a) $4=$4",noatime";
        print;
    }')
    if [ "$NEW" = "$ROOT" ]; then
        say "  已经设过了，不用改"
    else
        say "  改成: $NEW"
        if [ "$DRY" = "1" ]; then
            say "  [dry] 备份 $FSTAB 并写回新行"
        else
            BAK="$FSTAB.bak-$(date +%Y%m%d-%H%M%S)"
            cp "$FSTAB" "$BAK"
            say "  已备份到 $BAK"
            # 用 awk 精确替换那一行（其余行原样保留）
            awk -v old="$ROOT" -v new="$NEW" '
                $0==old && !done { print new; done=1; next }
                { print }
            ' "$FSTAB" > "$FSTAB.new" && mv "$FSTAB.new" "$FSTAB"
            chmod 644 "$FSTAB"
            say "  已写入。校验："
            findmnt -no OPTIONS / | sed 's/^/    /'
        fi
    fi
fi

say ""
say "=== 2. 日志写内存，不写卡 ==="
run "mkdir -p /etc/systemd/journald.conf.d"
if [ "$DRY" = "1" ]; then
    say "  [dry] 写 /etc/systemd/journald.conf.d/99-volatile.conf"
else
    cat > /etc/systemd/journald.conf.d/99-volatile.conf <<'EOF'
[Journal]
Storage=volatile
RuntimeMaxUse=32M
EOF
    systemctl restart systemd-journald || true
    say "  已配置（日志只在内存里，重启即清空）"
fi

say ""
say "=== 3. 少用 swap（默认只降倾向，不关）==="
# 注意：这台机器上 swap 正在用 600MB+，直接关掉可能 OOM 杀掉主程序。
# 所以默认只把 swappiness 调低；比赛前一晚确认不连 VSCode 了，再加 --swap-off 真关。
if [ "$SWAP_OFF" = "1" ]; then
    if [ -f /etc/dphys-swapfile ]; then
        run "dphys-swapfile swapoff || true"
        run "systemctl disable dphys-swapfile || true"
        say "  已关闭 swap（内存不够时可能 OOM，注意）"
    else
        say "  没有 dphys-swapfile，跳过"
    fi
else
    say "  保持 swap 开启，只把 swappiness 调低（要真关加 --swap-off）"
fi

say ""
say "=== 4. 拉长内核回写间隔（攒批写） ==="
if [ "$DRY" = "1" ]; then
    say "  [dry] 写 /etc/sysctl.d/99-sd.conf"
else
    cat > /etc/sysctl.d/99-sd.conf <<'EOF'
# 把零散小写入攒成批，降低写卡次数（单位 1/100 秒）
vm.dirty_writeback_centisecs = 6000
vm.dirty_expire_centisecs = 6000
# 内存里可以攒更多脏页再一次性写（默认 20%）
vm.dirty_ratio = 30
vm.dirty_background_ratio = 10
# 尽量别往 swap 里搬（默认 60），减少写卡
vm.swappiness = 10
EOF
    sysctl -p /etc/sysctl.d/99-sd.conf >/dev/null 2>&1 || true
    say "  已生效"
fi

say ""
say "======================================================================"
say " 完成。请检查 /etc/fstab 内容无误后重启："
say "   cat /etc/fstab"
say "   sudo reboot"
say ""
say " 万一改坏了开不了机：把 SD 卡插到电脑上，把 /etc/fstab.bak-* 改回 /etc/fstab"
say " 撤销：sudo bash $0 --revert"
say "======================================================================"
