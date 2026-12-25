"""命令行入口：从 JSON Lines 事件流生成 Markdown 报告。

用法：
    python3 -m etos_eval.cli --events /tmp/etos_events.jsonl \
        --leases /tmp/etos_leases.jsonl --out report.md
"""

from __future__ import annotations

import argparse
import sys

from etos_eval.metrics import compute, load_jsonl, render_markdown


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="从事件流生成 ETOS 运行报告")
    ap.add_argument("--events", required=True, help="MissionEvent 的 JSON Lines")
    ap.add_argument("--leases", default="", help="LeaseEvent 的 JSON Lines（可选）")
    ap.add_argument("--out", default="", help="输出 Markdown 路径；不填则只打摘要")
    ap.add_argument("--title", default="ETOS 运行报告")
    args = ap.parse_args(argv)

    events = load_jsonl(args.events)
    leases = load_jsonl(args.leases) if args.leases else None
    if not events:
        print(f"事件文件为空或不存在: {args.events}", file=sys.stderr)
        return 1

    result = compute(events, leases)
    markdown = render_markdown(result, args.title)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fp:
            fp.write(markdown)
        print(f"已写入 {args.out}")

    m = result["missions"]
    n = result["nodes"]
    rate = m["success_rate"]
    rate_text = "—" if rate is None else f"{rate * 100:.1f}%"
    print(f"任务 {m['total']} 个，成功率 {rate_text}")
    print(f"节点执行 {n['started']} 次，重复执行 {n['duplicate_executions']} 次")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
