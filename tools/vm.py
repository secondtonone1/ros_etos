#!/usr/bin/env python3
"""ETOS 开发用 VM 小工具（仅限本地教学虚拟机，勿用于生产）。

用法：
  python vm.py exec "cd ~/workspace/etos_ws && colcon build"
  python vm.py putdir <本地目录> <远程目录>
  python vm.py put <本地文件> <远程文件>
  python vm.py get <远程文件> <本地文件>

凭据可用环境变量覆盖：ETOS_VM_HOST / ETOS_VM_USER / ETOS_VM_PASS
"""

from __future__ import annotations

import argparse
import os
import shlex
import socket
import stat
import sys
import warnings

warnings.filterwarnings("ignore")

import paramiko  # noqa: E402

# Windows 控制台默认 GBK，远端 UTF-8 输出会直接抛 UnicodeEncodeError
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HOST = os.environ.get("ETOS_VM_HOST", "192.168.88.6")
USER = os.environ.get("ETOS_VM_USER", "ubuntu")
PASS = os.environ.get("ETOS_VM_PASS", "ubuntu")
SKIP_DIRS = {"__pycache__", ".git", "build", "install", "log", ".pytest_cache"}


def connect() -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, 22, USER, PASS, timeout=10, banner_timeout=10)
    return client


def exec_cmd(client: paramiko.SSHClient, command: str, timeout: int = 900,
             login: bool = True) -> tuple[int, str]:
    """执行命令：输出重定向到远端临时文件，避免 channel 缓冲问题。"""
    remote_log = "/tmp/etos_cmd.log"
    # 用花括号包住整条命令，否则 `a; b; c > log` 只会重定向最后一个命令。
    # 花括号必须独占行，不能写成 `{ cmd ; }`（多行脚本时会以 `;` 开头而报错）。
    wrapped = "{\n" + command.rstrip() + f"\n}} > {remote_log} 2>&1"
    if login:
        wrapped = f"bash -lc {shlex.quote(wrapped)}"
    chan = client.get_transport().open_session()
    chan.settimeout(timeout)
    chan.exec_command(wrapped)
    try:
        err_raw = chan.makefile_stderr("rb").read()
    except Exception:  # noqa: BLE001
        err_raw = b""
    code = chan.recv_exit_status()
    with client.open_sftp() as sftp:
        try:
            with sftp.open(remote_log, "r") as fp:
                out = fp.read().decode("utf-8", "replace")
        except OSError:
            out = ""
    if err_raw:
        out += "\n[stderr]\n" + err_raw.decode("utf-8", "replace")
    return code, out


def putdir(client: paramiko.SSHClient, local: str, remote: str) -> int:
    count = 0
    with client.open_sftp() as sftp:
        for root, dirs, files in os.walk(local):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            rel = os.path.relpath(root, local)
            target = remote if rel == "." else remote.rstrip("/") + "/" + rel.replace("\\", "/")
            try:
                sftp.mkdir(target)
            except OSError:
                pass
            for name in files:
                if name.endswith(".pyc"):
                    continue
                src = os.path.join(root, name)
                dst = target + "/" + name
                sftp.put(src, dst)
                count += 1
    return count


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_exec = sub.add_parser("exec")
    p_exec.add_argument("command", nargs="?", default="")
    p_exec.add_argument("--file", help="从本地脚本文件读取命令（推荐，避免引号与编码问题）")
    p_exec.add_argument("--timeout", type=int, default=900)
    p_exec.add_argument("--no-login", action="store_true", help="不走 bash -lc，不加载 bashrc")
    p_putdir = sub.add_parser("putdir")
    p_putdir.add_argument("local")
    p_putdir.add_argument("remote")
    p_put = sub.add_parser("put")
    p_put.add_argument("local")
    p_put.add_argument("remote")
    p_get = sub.add_parser("get")
    p_get.add_argument("remote")
    p_get.add_argument("local")
    args = ap.parse_args()

    client = connect()
    try:
        if args.cmd == "exec":
            command = args.command
            if args.file:
                with open(args.file, "r", encoding="utf-8") as fp:
                    command = fp.read()
            code, out = exec_cmd(client, command, args.timeout,
                                 login=not args.no_login)
            sys.stdout.write(out)
            print(f"\n[exit {code}]")
            return code
        if args.cmd == "putdir":
            n = putdir(client, args.local, args.remote)
            print(f"uploaded {n} files -> {args.remote}")
            return 0
        if args.cmd == "put":
            with client.open_sftp() as sftp:
                sftp.put(args.local, args.remote)
            print(f"uploaded {args.remote}")
            return 0
        if args.cmd == "get":
            with client.open_sftp() as sftp:
                sftp.get(args.remote, args.local)
            print(f"downloaded {args.local}")
            return 0
    finally:
        client.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
