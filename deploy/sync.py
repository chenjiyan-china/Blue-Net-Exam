#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把本地代码同步到派上 —— **带冲突检测，不会覆盖别人手改的内容**

为什么要有这个
--------------
以前是直接 `scp 覆盖`：派上有人手改了 `pi_main.py`（比如把容差改成 20），
下一次部署就被悄悄盖回去了，谁都不知道。

现在的规则
----------
派上存一份"上次部署时的指纹"（`~/.deploy_manifest.json`，记每个文件的 sha256）：

    派上文件的 sha256 == 指纹        -> 没人动过，可以覆盖
    派上文件的 sha256 != 指纹        -> **有人手改过**，拒绝覆盖，让你先合并

用法
----
    # 同步整包（默认清单）
    python3 deploy/sync.py --host 10.11.196.219

    # 只同步几个文件
    python3 deploy/sync.py --host 10.11.196.219 --files pi/pi_main.py pi/vision.py

    # 确认要覆盖（放弃派上的改动）
    python3 deploy/sync.py --host 10.11.196.219 --force

    # 把派上改过的文件**拉回来**看差异（不覆盖）
    python3 deploy/sync.py --host 10.11.196.219 --pull pi/pi_main.py

    # 只检查不传
    python3 deploy/sync.py --host 10.11.196.219 --check

IPv6 主机（手机热点下的 rspi.local）加 --ipv6。
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.abspath(os.path.join(HERE, ".."))
REMOTE_BASE = "~/projects/car"
MANIFEST = "~/.deploy_manifest.json"

DEFAULT_FILES = [
    "pi/pi_main.py",
    "pi/serial_link.py",
    "pi/vision.py",
    "pi/ball_color.py",
    "pi/bucket.py",
    "pi/camera_conf.py",
    "pi/camera_lease.py",
    "pi/cam_kill.py",
    "pi/cam_devices.py",
    "pi/calib_arm.py",
    "pi/calib_gripper.py",
    "pi/selfcheck.py",
    "pi/stabilizer.py",
    "pi/cleanup_dev.py",
    "pi/diag_ball.py",
    "pi/webcam.py",
    "pi/webcam_qr.py",
    "pi/start_car.sh",
    "pi/install_cron.sh",
    "pi/install_service.sh",
    "pi/car.service",
    "pi/safe_off.sh",
    "pi/setup_sd_protect.sh",
    "pi/wifi_diag.sh",
]


def ssh_cmd(args, host, ipv6, extra=()):
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
           "-o", "StrictHostKeyChecking=accept-new"]
    cmd += list(extra)
    if ipv6:
        cmd.insert(2, "-6")
    cmd.append("pi@%s" % host)
    return cmd + list(args)


def scp_cmd(src, dst, host, ipv6):
    cmd = ["scp", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
           "-o", "StrictHostKeyChecking=accept-new"]
    if ipv6:
        cmd.insert(2, "-6")
    return cmd + [src, "pi@%s:%s" % (host, dst)]


def run(cmd, stdin=None):
    p = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return p.returncode, p.stdout, p.stderr


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(host, ipv6):
    code, out, _ = run(ssh_cmd(["cat %s 2>/dev/null || echo '{}'" % MANIFEST],
                               host, ipv6))
    if code != 0:
        return {}
    try:
        return json.loads(out.strip() or "{}")
    except json.JSONDecodeError:
        print("⚠ 派上的 manifest 坏了，当成空的")
        return {}


def save_manifest(host, ipv6, manifest):
    data = json.dumps(manifest, indent=1, sort_keys=True)
    code, _, err = run(ssh_cmd(["cat > %s" % MANIFEST], host, ipv6), stdin=data)
    if code != 0:
        print("⚠ manifest 写入失败:", err.strip())


def remote_sha(host, ipv6, rel):
    code, out, _ = run(ssh_cmd(
        ["sha256sum %s/%s 2>/dev/null | cut -d' ' -f1" % (REMOTE_BASE, rel)],
        host, ipv6))
    return out.strip() if code == 0 else ""


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", required=True, help="派的主机名或 IP")
    ap.add_argument("--ipv6", action="store_true", help="用 IPv6 连（rspi.local）")
    ap.add_argument("--files", nargs="+", default=None, help="要同步的文件（相对 car/）")
    ap.add_argument("--pull", nargs="+", default=None,
                    help="把派上的文件拉到 _pibaks/ 看差异（不覆盖派上）")
    ap.add_argument("--force", action="store_true",
                    help="即使派上手改过也覆盖（危险）")
    ap.add_argument("--check", action="store_true", help="只检查，不传")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="本地 car/ 目录")
    args = ap.parse_args()

    if args.pull:
        outdir = os.path.join(args.root, "..", "_pibaks")
        os.makedirs(outdir, exist_ok=True)
        for rel in args.pull:
            base = os.path.basename(rel)
            dst = os.path.join(outdir, "pull_" + base)
            code, _, err = run(scp_cmd("pi@%s:%s/%s" % (args.host, REMOTE_BASE, rel),
                                       dst, args.host, args.ipv6))
            print("%-24s %s" % (rel, "拉回来了 %s" % dst if code == 0 else "失败: " + err.strip()))
        return 0

    files = args.files or DEFAULT_FILES
    manifest = load_manifest(args.host, args.ipv6)

    conflicts, ok_files, missing = [], [], []
    for rel in files:
        local = os.path.join(args.root, rel)
        if not os.path.exists(local):
            missing.append(rel)
            continue
        rsha = remote_sha(args.host, args.ipv6, rel)
        last = manifest.get(rel)
        if not rsha:
            ok_files.append(rel)          # 派上还没有，直接传
        elif last and rsha != last:
            conflicts.append(rel)          # 上次部署后被改过
        else:
            ok_files.append(rel)

    print("可安全同步 %d 个，冲突 %d 个，本地缺失 %d 个"
          % (len(ok_files), len(conflicts), len(missing)))
    if missing:
        print("  本地没有：", ", ".join(missing))
    if conflicts:
        print("\n⚠ 这些文件在派上被手改过（和上次部署的指纹不一致）：")
        for rel in conflicts:
            print("   ·", rel)
        print("\n先别覆盖！把派上的版本拉下来对比：")
        print("   python3 deploy/sync.py --host %s --pull %s"
              % (args.host, " ".join(conflicts)))
        if not args.force:
            print("\n（确实要丢掉派上的改动：加 --force）")
            return 1

    if args.check:
        return 0

    for rel in ok_files:
        local = os.path.join(args.root, rel)
        remote_dir = "%s/%s" % (REMOTE_BASE, os.path.dirname(rel) or "")
        run(ssh_cmd(["mkdir -p %s" % remote_dir], args.host, args.ipv6))
        code, _, err = run(scp_cmd(local, "%s/%s" % (REMOTE_BASE, rel),
                                   args.host, args.ipv6))
        if code != 0:
            print("✗ %-24s %s" % (rel, err.strip()))
            continue
        manifest[rel] = sha256_file(local)
        print("✓ %-24s 已同步" % rel)

    save_manifest(args.host, args.ipv6, manifest)
    print("\n完成。指纹已更新（%d 个文件）" % len(manifest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
