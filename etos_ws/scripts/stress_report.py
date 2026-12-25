#!/usr/bin/env python3
"""多轮压测聚合：把 N 轮运行的指标池起来算，而不是对各轮的百分位求平均。

为什么必须池化：
    每轮的 P95 再取平均，不是整体的 P95 —— 样本少的时候误差很大。
    所以这里把每轮的**原始样本**合并后重新算分位数。

用法：
    python3 scripts/stress_report.py --runs /tmp/etos_stress/r1 /tmp/etos_stress/r2 ...
    python3 scripts/stress_report.py --runs-dir /tmp/etos_stress --out stress_report.md
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys

# 兼容两种运行位置（仓库 scripts/ 或安装后的 share/）
HERE = os.path.dirname(os.path.abspath(__file__))
for cand in (
    os.path.join(HERE, "..", "src", "etos_eval"),
    os.path.join(os.path.dirname(HERE), "etos_ws", "src", "etos_eval"),
):
    if os.path.isdir(os.path.join(cand, "etos_eval")):
        sys.path.insert(0, os.path.abspath(cand))
        break

from etos_eval.metrics import compute, load_jsonl, percentile  # noqa: E402


def collect(dirs: list[str]) -> list[dict]:
    rounds = []
    for d in dirs:
        ev = os.path.join(d, "events.jsonl")
        le = os.path.join(d, "leases.jsonl")
        if not os.path.exists(ev):
            print(f"  跳过（没有事件流）: {d}")
            continue
        rounds.append(
            {
                "dir": d,
                "metrics": compute(load_jsonl(ev), load_jsonl(le) if os.path.exists(le) else None),
            }
        )
    return rounds


def aggregate(rounds: list[dict]) -> dict:
    pooled = {
        "missions": 0, "missions_ok": 0, "missions_failed": 0, "missions_preempted": 0,
        "nodes_started": 0, "nodes_ok": 0, "nodes_failed": 0,
        "dup_exec": 0, "cross_robot_completed": 0, "cross_robot_nodes": 0,
        "reassigned_nodes": 0,
        "granted": 0, "released": 0, "revoked": 0, "expired": 0,
        "durations": [], "parse": [], "reassign": [], "queue": [],
    }
    for r in rounds:
        m = r["metrics"]
        mi, no = m["missions"], m["nodes"]
        pooled["missions"] += mi["total"]
        pooled["missions_ok"] += mi["succeeded"]
        pooled["missions_failed"] += mi["failed"]
        pooled["missions_preempted"] += mi["preempted"]
        pooled["nodes_started"] += no["started"]
        pooled["nodes_ok"] += no["succeeded"]
        pooled["nodes_failed"] += no["failed"]
        pooled["dup_exec"] += no["duplicate_executions"]
        pooled["cross_robot_completed"] += no.get("cross_robot_completed", 0)
        pooled["cross_robot_nodes"] += no.get("cross_robot_nodes", 0)
        pooled["reassigned_nodes"] += no["reassigned_nodes"]
        le = m.get("leases") or {}
        for k in ("granted", "released", "revoked", "expired"):
            pooled[k] += le.get(k, 0)
        raw = m.get("raw") or {}
        pooled["durations"] += raw.get("mission_durations_s", [])
        pooled["parse"] += raw.get("parse_latencies_s", [])
        pooled["reassign"] += raw.get("reassign_latencies_s", [])
        pooled["queue"] += raw.get("queue_waits_ms", [])
    return pooled


def render(rounds: list[dict], p: dict) -> str:
    lines = []
    add = lines.append
    add("# 多轮压测报告")
    add("")
    add(f"轮次：{len(rounds)}")
    add("")
    add("## 一、逐轮")
    add("")
    add("| 轮 | 任务 | 成功率 | 节点 | 重复执行 | 跨机重复完成 | 重分配 | 撤销 |")
    add("|---|---|---|---|---|---|---|---|")
    for i, r in enumerate(rounds, 1):
        m = r["metrics"]
        mi, no, le = m["missions"], m["nodes"], (m.get("leases") or {})
        add(f"| {i} | {mi['total']} | {_pct(mi['success_rate'])} | {no['started']} | "
            f"{no['duplicate_executions']} | {no.get('cross_robot_completed', 0)} | "
            f"{no['reassigned_nodes']} | {le.get('revoked', 0)} |")
    add("")
    add("## 二、汇总（样本池化后重算）")
    add("")
    total_finished = p["missions_ok"] + p["missions_failed"] + p["missions_preempted"]
    add("| 指标 | 值 |")
    add("|---|---|")
    add(f"| 任务数 | {p['missions']}（成功 {p['missions_ok']} / 失败 {p['missions_failed']}"
        f" / 抢占 {p['missions_preempted']}） |")
    add(f"| **任务成功率** | {_pct(p['missions_ok'] / total_finished if total_finished else None)} |")
    add(f"| 节点执行次数 | {p['nodes_started']}（成功 {p['nodes_ok']} / 失败 {p['nodes_failed']}） |")
    add(f"| **重复执行次数** | {p['dup_exec']} |")
    add(f"| **跨机重复完成** | {p['cross_robot_completed']} |")
    add(f"| 跨机接管（旧车动过手） | {p['cross_robot_nodes']} |")
    add(f"| 发生重分配的节点数 | {p['reassigned_nodes']} |")
    # 注意：reassign_latencies_s 的单位是**秒**，别用毫秒格式化器
    add(f"| 重分配时延 P50 / P95 | {_s(percentile(p['reassign'], 0.5))} / "
        f"{_s(percentile(p['reassign'], 0.95))}（样本 {len(p['reassign'])}） |")
    add(f"| 任务端到端 P50 / P95 | {_s(percentile(p['durations'], 0.5))} / "
        f"{_s(percentile(p['durations'], 0.95))}（样本 {len(p['durations'])}） |")
    add(f"| 解析阶段 P50 / P95 | {_s(percentile(p['parse'], 0.5))} / "
        f"{_s(percentile(p['parse'], 0.95))} |")
    add(f"| 资源排队 P50 / P95 | {_ms(percentile(p['queue'], 0.5))} / "
        f"{_ms(percentile(p['queue'], 0.95))}（样本 {len(p['queue'])}） |")
    add(f"| 租约 granted / released / revoked / expired | "
        f"{p['granted']} / {p['released']} / {p['revoked']} / {p['expired']} |")
    add("")
    add("## 三、结论提示")
    add("")
    if p["cross_robot_completed"] == 0 and p["dup_exec"] == 0:
        add("- ✅ 多轮累计无重复执行：租约 + epoch + 复核 + 幂等这条链路成立。")
    else:
        add(f"- ❌ 出现重复执行（{p['dup_exec']} 次 / 跨机完成 {p['cross_robot_completed']} 次），需排查。")
    if p["granted"] - p["released"] == p["revoked"] + p["expired"]:
        add(f"- ✅ 租约计数自洽：granted − released = revoked + expired = "
            f"{p['granted'] - p['released']}。")
    else:
        add(f"- ⚠️ 租约计数不自洽：granted − released = {p['granted'] - p['released']}，"
            f"而 revoked + expired = {p['revoked'] + p['expired']}。可能有事件丢失。")
    return "\n".join(lines) + "\n"


def _pct(v):
    return "—" if v is None else f"{v * 100:.1f}%"


def _s(v):
    return "—" if v is None else f"{v:.2f} s"


def _ms(v):
    return "—" if v is None else f"{v:.0f} ms"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="*", default=[])
    ap.add_argument("--runs-dir", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    dirs = list(args.runs)
    if args.runs_dir:
        base = args.runs_dir
        dirs += [os.path.join(base, d) for d in sorted(os.listdir(base))
                 if os.path.isdir(os.path.join(base, d))]
    if not dirs:
        print("没有可分析的运行目录")
        return 2

    rounds = collect(dirs)
    if not rounds:
        print("所有目录都没有 events.jsonl")
        return 2

    p = aggregate(rounds)
    report = render(rounds, p)
    if args.out:
        io.open(args.out, "w", encoding="utf-8", newline="\n").write(report)
        print(f"已写入 {args.out}")
    print(report)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
