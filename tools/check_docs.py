#!/usr/bin/env python3
"""文档完整性检查：扫所有 Markdown 里的相对链接和图片，验证目标存在。

用法：
    python tools/check_docs.py          # 检查（有断链则退出码 1）
    python tools/check_docs.py -v       # 顺带列出每个文件被引用次数

为什么需要它：
    文档一多、目录一动，链接就会悄悄断掉。人眼看不出来，但新人点开就是 404。
    这类问题在交付物里最丢分，所以做成脚本，改完文档跑一次。
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"存档", "build", "install", "log", "__pycache__", ".git", "node_modules"}

# [文字](路径)  以及  <img src="路径">
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
IMG_RE = re.compile(r'<img[^>]+src="([^"]+)"')
CODE_SPAN_RE = re.compile(r"`[^`]*`")


def iter_markdown(root: str):
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(".md"):
                yield os.path.join(base, name)


def is_external(target: str) -> bool:
    return target.startswith(("http://", "https://", "mailto:", "#", "data:"))


def check(root: str, verbose: bool) -> int:
    missing = []
    total_links = 0
    referenced = Counter()

    for path in sorted(iter_markdown(root)):
        rel_md = os.path.relpath(path, root)
        try:
            text = open(path, encoding="utf-8").read()
        except OSError as exc:
            print(f"  ! 读不了 {rel_md}: {exc}")
            continue
        # 去掉行内代码，避免把示例里的方括号当链接
        cleaned = CODE_SPAN_RE.sub("", text)
        targets = LINK_RE.findall(cleaned) + IMG_RE.findall(text)
        for target in targets:
            if is_external(target):
                continue
            target = target.split("#")[0].strip()
            if not target:
                continue
            total_links += 1
            resolved = os.path.normpath(os.path.join(os.path.dirname(path), target))
            referenced[os.path.relpath(resolved, root)] += 1
            if not os.path.exists(resolved):
                missing.append((rel_md, target))

    print(f"扫描 {len(list(iter_markdown(root)))} 个 Markdown，{total_links} 个相对链接")
    if missing:
        print(f"\n断链 {len(missing)} 个：")
        for md, target in missing:
            print(f"  ✗ {md}  ->  {target}")
    else:
        print("✓ 没有断链")

    if verbose:
        print("\n被引用最多的文件：")
        for name, count in referenced.most_common(10):
            print(f"  {count:3d}  {name}")

    # 顺带检查：文档里提到的脚本是否真实存在
    script_refs = set()
    for path in iter_markdown(root):
        text = open(path, encoding="utf-8").read()
        script_refs.update(re.findall(r"scripts/([a-zA-Z0-9_]+\.(?:sh|py))", text))
    scripts_dir = os.path.join(root, "etos_ws", "scripts")
    tool_dir = os.path.join(root, "tools")
    absent = []
    for name in sorted(script_refs):
        if not (os.path.exists(os.path.join(scripts_dir, name))
                or os.path.exists(os.path.join(tool_dir, name))):
            absent.append(name)
    if absent:
        print(f"\n文档提到但找不到的脚本 {len(absent)} 个：")
        for name in absent:
            print(f"  ✗ {name}")
    else:
        print(f"\n✓ 文档提到的 {len(script_refs)} 个脚本都存在")

    return 1 if (missing or absent) else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(check(ROOT, args.verbose))
