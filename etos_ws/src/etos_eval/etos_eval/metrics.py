"""指标计算：从事件流算出可写进简历的数。

设计原则（沿用 M4 的经验）：
    这一段是纯 Python、零依赖、不 import rclpy，所以**没有 ROS 也能单测、能算**。
    ROS 侧只留一个把消息转成 JSON Lines 的薄节点（eval_node.py），
    这样指标口径可以先在本地算对、测通，VM 一恢复就能直接出报告。

输入是两路 JSON Lines：
    /etos/events        MissionEvent
    /etos/lease_events  LeaseEvent

一行一条，形如：
    {"mission_id":"m1","node_id":"n1","robot_id":"robot_a",
     "event_type":"started","detail_json":"{}","stamp":{"sec":1,"nanosec":0}}

输出的指标全部来自事件本身，不做估算 —— 没有数据就报 None，不编。
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence

MISSION_END = {
    "mission_succeeded": "succeeded",
    "mission_failed": "failed",
    "mission_preempted": "preempted",
    "mission_canceled": "canceled",
}


def load_jsonl(path: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # 落盘时可能截断最后一行，跳过即可
    return out


def ts(event: Dict[str, Any]) -> float:
    stamp = event.get("stamp") or {}
    return float(stamp.get("sec", 0)) + float(stamp.get("nanosec", 0)) / 1e9


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """线性插值分位数。空输入返回 None（不编造 0）。"""
    if not values:
        return None
    data = sorted(values)
    if len(data) == 1:
        return data[0]
    pos = (len(data) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return data[lo]
    return data[lo] + (data[hi] - data[lo]) * (pos - lo)


def _detail(event: Dict[str, Any]) -> Dict[str, Any]:
    raw = event.get("detail_json") or ""
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}


def _group_missions(events: Iterable[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for ev in events:
        mid = ev.get("mission_id") or ""
        if mid:
            groups[mid].append(ev)
    return groups


def compute(events: List[Dict[str, Any]],
            leases: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """核心指标。所有比率在分母为 0 时返回 None。"""
    missions = _group_missions(events)

    # 租约被撤销的时刻 = 系统确认"这台机器人失联"的时刻。
    # 重分配时延必须以它为起点，否则量出来的只是"拍卖花了多久"，
    # 漏掉了最长的那段——等待技能超时确认失败（实测约 5s）。
    revoked_at: Dict[tuple, float] = {}
    for lease in leases or []:
        if lease.get("event") == "revoked" and lease.get("node_id"):
            key = (lease.get("mission_id", ""), lease.get("node_id", ""))
            revoked_at[key] = ts(lease)

    result: Dict[str, Any] = {"missions": {}, "nodes": {}, "latency": {},
                              "reassign": {}, "leases": {}, "robots": {}}

    # ---------------------------------------------------------------- 任务
    finished = 0
    durations: List[float] = []
    parse_latencies: List[float] = []
    outcomes: Counter = Counter()

    for mid, evs in missions.items():
        ordered = sorted(evs, key=ts)
        outcome = None
        for ev in ordered:
            if ev.get("event_type") in MISSION_END:
                outcome = MISSION_END[ev["event_type"]]
        if outcome:
            outcomes[outcome] += 1
            finished += 1
            durations.append(ts(ordered[-1]) - ts(ordered[0]))

        start = next((e for e in ordered if e.get("event_type") == "parse_start"), None)
        if start is not None:
            end = next((e for e in ordered
                        if e.get("event_type") in ("parse_ok", "parse_failed")), None)
            if end is not None:
                parse_latencies.append(ts(end) - ts(start))

    total_missions = len(missions)
    result["missions"] = {
        "total": total_missions,
        "finished": finished,
        "succeeded": outcomes.get("succeeded", 0),
        "failed": outcomes.get("failed", 0),
        "preempted": outcomes.get("preempted", 0),
        "canceled": outcomes.get("canceled", 0),
        "success_rate": (outcomes.get("succeeded", 0) / finished) if finished else None,
    }

    # ---------------------------------------------------------------- 节点
    started = 0
    node_succeeded = 0
    node_failed = 0
    attempted: Dict[tuple, int] = Counter()   # (mission, node) -> 尝试次数
    exec_counts: Dict[tuple, int] = Counter()  # (mission, node) -> 成功执行次数
    per_robot: Counter = Counter()
    reassign_latencies: List[float] = []
    reassign_from_revoked = 0

    node_events: Dict[tuple, List[Dict[str, Any]]] = defaultdict(list)
    for ev in events:
        if ev.get("event_type") in ("started", "succeeded", "failed"):
            key = (ev.get("mission_id", ""), ev.get("node_id", ""))
            if key[1]:
                node_events[key].append(ev)

    for key, evs in node_events.items():
        ordered = sorted(evs, key=ts)
        n_start = sum(1 for e in ordered if e["event_type"] == "started")
        n_succ = sum(1 for e in ordered if e["event_type"] == "succeeded")
        n_fail = sum(1 for e in ordered if e["event_type"] == "failed")
        started += n_start
        node_succeeded += n_succ
        node_failed += n_fail
        attempted[key] = n_start
        exec_counts[key] = n_succ
        for e in ordered:
            if e["event_type"] == "succeeded" and e.get("robot_id"):
                per_robot[e["robot_id"]] += 1

        # 重分配时延：第一次 failed -> 下一次 bid_won 之后第一次 started
        first_fail = next((e for e in ordered if e["event_type"] == "failed"), None)
        if first_fail is not None:
            later = [e for e in ordered
                     if e["event_type"] == "started" and ts(e) > ts(first_fail)]
            if later:
                resume = ts(later[0])
                revoked = revoked_at.get(key)
                if revoked is not None and revoked <= resume:
                    # 优先用"租约撤销 -> 重新开工"，这才是系统对失联的真实反应时间
                    reassign_latencies.append(resume - revoked)
                    reassign_from_revoked += 1
                else:
                    # 没有死亡（纯超时/业务失败），退回"失败 -> 重新开工"
                    reassign_latencies.append(resume - ts(first_fail))

    # 两种口径都报，避免"重复执行率"被随意解释：
    #   duplicate_executions —— 多执行了几次（sum(c-1)），用于定位问题
    #   duplicate_rate       —— 有多少比例的节点发生了重复执行，
    #                           分母是节点总数，这才是简历上该引用的数
    duplicates = sum(max(0, c - 1) for c in exec_counts.values())
    duplicated_nodes = sum(1 for c in exec_counts.values() if c > 1)
    reassigned_nodes = sum(1 for c in attempted.values() if c > 1)
    # 跨机器人重复执行：同一 (mission,node) 被**不同机器人** started 过。
    # 这才是"两台车都动手"的真正信号 —— 只数成功次数会漏掉
    # "两台车都做了、但只有一台报成功"的情况（旧实现在这里看不见）。
    robots_per_node: Dict[tuple, set] = defaultdict(set)
    for ev in events:
        if ev.get("event_type") == "started" and ev.get("node_id"):
            robots_per_node[(ev.get("mission_id", ""), ev["node_id"])].add(
                ev.get("robot_id", ""))
    cross_robot_nodes = sum(1 for r in robots_per_node.values() if len(r) > 1)

    # 真正危险的是"两台车都**做完了**"（都报成功），而不只是"都动过手"。
    # 故障接管时"旧车动过手"是正常的（它做到一半被杀），要分开统计。
    ok_robots_per_node: Dict[tuple, set] = defaultdict(set)
    for ev in events:
        if ev.get("event_type") == "succeeded" and ev.get("node_id"):
            ok_robots_per_node[(ev.get("mission_id", ""), ev["node_id"])].add(
                ev.get("robot_id", ""))
    cross_robot_completed = sum(1 for r in ok_robots_per_node.values() if len(r) > 1)
    result["nodes"] = {
        "started": started,
        "succeeded": node_succeeded,
        "failed": node_failed,
        "success_rate": (node_succeeded / started) if started else None,
        "distinct": len(node_events),
        # 同一个 (mission,node) 被执行成功多次 = 重复执行，目标恒为 0
        "duplicate_executions": duplicates,
        "duplicated_nodes": duplicated_nodes,
        "duplicate_rate": (duplicated_nodes / len(node_events)) if node_events else None,
        "cross_robot_nodes": cross_robot_nodes,
        "cross_robot_completed": cross_robot_completed,
        "reassigned_nodes": reassigned_nodes,
    }

    # ---------------------------------------------------------------- 时延
    result["latency"] = {
        "mission_p50_s": percentile(durations, 0.50),
        "mission_p95_s": percentile(durations, 0.95),
        "parse_p50_s": percentile(parse_latencies, 0.50),
        "parse_p95_s": percentile(parse_latencies, 0.95),
        "samples": len(durations),
    }

    # ---------------------------------------------------------------- 重分配
    result["reassign"] = {
        "nodes_with_retry": reassigned_nodes,
        "avg_latency_s": (sum(reassign_latencies) / len(reassign_latencies))
        if reassign_latencies else None,
        "samples": len(reassign_latencies),
        "measured_from_revocation": reassign_from_revoked,
    }

    # ---------------------------------------------------------------- 拍卖
    bid_counts: Counter = Counter()
    winning_cost: List[float] = []
    for ev in events:
        if ev.get("event_type") != "bid_won":
            continue
        detail = _detail(ev)
        for bid in detail.get("bids", []):
            robot = bid.get("robot")
            if robot:
                bid_counts[robot] += 1
        winner = detail.get("winner")
        if winner and ev.get("robot_id") == winner:
            for bid in detail.get("bids", []):
                if bid.get("robot") == winner:
                    winning_cost.append(float(bid.get("cost", 0.0)))
    result["auction"] = {
        "bids_per_robot": dict(bid_counts),
        "winning_cost_avg": (sum(winning_cost) / len(winning_cost)) if winning_cost else None,
        "rounds": len(winning_cost),
    }

    # ---------------------------------------------------------------- 排队
    # 技能侧上报的 queued 事件里带 waited_ms：这是"资源被别的活占着"的真实代价。
    wait_ms: List[float] = []
    waited_by_skill: Counter = Counter()
    wait_total: Dict[str, float] = defaultdict(float)
    for ev in events:
        if ev.get("event_type") != "queued":
            continue
        detail = _detail(ev)
        try:
            ms = float(detail.get("waited_ms", 0))
        except (TypeError, ValueError):
            continue
        wait_ms.append(ms)
        skill = detail.get("skill", "")
        if skill:
            waited_by_skill[skill] += 1
            wait_total[skill] += ms
    result["queue"] = {
        "samples": len(wait_ms),
        "p50_ms": percentile(wait_ms, 0.50),
        "p95_ms": percentile(wait_ms, 0.95),
        "max_ms": max(wait_ms) if wait_ms else None,
        "waited_events": sum(1 for ms in wait_ms if ms > 50),
        "top_skill": (max(wait_total.items(), key=lambda kv: kv[1])[0]
                      if wait_total else ""),
    }

    # ---------------------------------------------------------------- 租约
    if leases is not None:
        counts = Counter(ev.get("event") or "" for ev in leases)
        result["leases"] = {
            "granted": counts.get("granted", 0),
            "released": counts.get("released", 0),
            "revoked": counts.get("revoked", 0),
            "expired": counts.get("expired", 0),
        }

    result["robots"] = {"executed_per_robot": dict(per_robot)}

    # 原始样本：单轮看分位数就够了，但多轮压测要把样本池起来重算，
    # 否则只能对"各轮的 P95"再求平均，那不是分位数。
    result["raw"] = {
        "mission_durations_s": durations,
        "parse_latencies_s": parse_latencies,
        "reassign_latencies_s": reassign_latencies,
        "queue_waits_ms": wait_ms,
    }
    return result


def _fmt(value: Optional[float], unit: str = "", digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}{unit}"


def _pct(value: Optional[float]) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def render_markdown(result: Dict[str, Any], title: str = "ETOS 运行报告") -> str:
    m = result["missions"]
    n = result["nodes"]
    lat = result["latency"]
    re_ = result["reassign"]
    auc = result["auction"]
    leases = result.get("leases") or {}
    robots = result.get("robots", {}).get("executed_per_robot", {})

    lines: List[str] = []
    add = lines.append
    add(f"# {title}")
    add("")
    add("> 全部数字由事件流自动计算，无数据项显示为 `—`（不估算、不编造）。")
    add("")

    add("## 一、任务")
    add("")
    add("| 指标 | 值 |")
    add("|---|---|")
    add(f"| 任务总数 | {m['total']} |")
    add(f"| 已结束 | {m['finished']} |")
    add(f"| 成功 / 失败 / 被抢占 / 取消 | {m['succeeded']} / {m['failed']} / "
        f"{m['preempted']} / {m['canceled']} |")
    add(f"| **任务成功率** | **{_pct(m['success_rate'])}** |")
    add("")

    add("## 二、节点执行")
    add("")
    add("| 指标 | 值 |")
    add("|---|---|")
    add(f"| 节点执行次数 | {n['started']} |")
    add(f"| 成功 / 失败 | {n['succeeded']} / {n['failed']} |")
    add(f"| **节点成功率** | **{_pct(n['success_rate'])}** |")
    add(f"| **重复执行次数** | **{n['duplicate_executions']}** "
        f"（重复率 {_pct(n['duplicate_rate'])}，目标 0） |")
    add(f"| **跨机重复完成** | **{n.get('cross_robot_completed', 0)}** "
        f"（同一节点被两台车都报成功，目标 0） |")
    add(f"| 跨机接管（旧车动过手） | {n.get('cross_robot_nodes', 0)} "
        f"（故障接管的正常现象，非缺陷） |")
    add(f"| 发生重分配的节点数 | {n['reassigned_nodes']} |")
    add("")

    add("## 三、时延")
    add("")
    add("| 指标 | P50 | P95 |")
    add("|---|---|---|")
    add(f"| 任务端到端 | {_fmt(lat['mission_p50_s'], ' s')} | {_fmt(lat['mission_p95_s'], ' s')} |")
    add(f"| 解析阶段 | {_fmt(lat['parse_p50_s'], ' s')} | {_fmt(lat['parse_p95_s'], ' s')} |")
    add("")
    add(f"样本数：{lat['samples']} 个已完成任务。")
    add("")

    add("## 四、故障恢复与调度")
    add("")
    add("| 指标 | 值 |")
    add("|---|---|")
    add(f"| 重分配平均时延 | {_fmt(re_['avg_latency_s'], ' s')}（样本 {re_['samples']}） |")
    add(f"| 其中以租约撤销为起点 | {re_.get('measured_from_revocation', 0)} 次 |")
    add(f"| 拍卖轮次 | {auc['rounds']} |")
    add(f"| 中标平均成本 | {_fmt(auc['winning_cost_avg'])} |")
    q = result.get("queue", {})
    if q.get("samples"):
        add(f"| **资源排队时长** | P50 {_fmt(q['p50_ms'], ' ms')} / "
            f"P95 {_fmt(q['p95_ms'], ' ms')} / 最长 {_fmt(q['max_ms'], ' ms')} |")
        add(f"| 其中排队超过 50ms 的次数 | {q['waited_events']}（等待最久的技能："
            f"{q.get('top_skill') or '—'}） |")
    if robots:
        add(f"| 各机执行节点数 | "
            + "，".join(f"{k}: {v}" for k, v in sorted(robots.items())) + " |")
    if leases:
        add(f"| 租约 granted / released / revoked / expired | "
            f"{leases.get('granted')} / {leases.get('released')} / "
            f"{leases.get('revoked')} / {leases.get('expired')} |")
    add("")

    add("## 五、结论提示")
    add("")
    dup = n["duplicate_executions"]
    if dup == 0:
        add("- ✅ 重复执行 0 次（口径：同一 (mission,node) 成功上报的次数）。")
    else:
        add(f"- ❌ 出现 {dup} 次重复执行，需要检查 fencing 链路。")
    if m["preempted"]:
        add(f"- ℹ️ {m['preempted']} 个任务被高优先级抢占，属预期行为。")
    if not leases.get("revoked"):
        add("- ℹ️ 未观察到租约撤销：本轮可能没有注入机器人掉线。")
    return "\n".join(lines) + "\n"
