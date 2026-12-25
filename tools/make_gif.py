#!/usr/bin/env python3
"""从事件流离线渲染演示动图（GIF）。

为什么离线做：
    RViz 现场看很爽，但答辩 PPT、文档、录屏都需要一个不依赖环境的动图。
    事件流里已经有全部信息（谁在什么时候干了什么），配上位姿采样就能还原出画面。

输入（默认都在 /tmp）：
    etos_poses.jsonl   心跳里的 sim_pose 采样
    etos_events.jsonl  MissionEvent
    etos_leases.jsonl  LeaseEvent

用法：
    python3 make_gif.py --out demo.gif
    python3 make_gif.py --out demo.gif --fps 8 --scale 1.4

它会顺带打印关键时刻（谁中标、谁被撤销、任务何时结束），
这样即使不看图也能确认故事完整。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys

from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------- 视觉
BG = (248, 249, 251)
GRID = (226, 230, 236)
TEXT = (33, 37, 41)
MUTED = (120, 128, 138)
C_IDLE = (108, 122, 137)
C_BUSY = (39, 174, 96)
C_INELIGIBLE = (255, 200, 40)   # 竞标被排除：黄闪
C_PREEMPT = (230, 150, 20)
C_LOST = (200, 38, 38)
C_POSE = (120, 110, 200)
C_FLASH = (238, 60, 60)

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]
FONT_PATH = next((p for p in FONT_CANDIDATES if os.path.exists(p)), None)


def font(size: int):
    if FONT_PATH:
        try:
            return ImageFont.truetype(FONT_PATH, size)
        except OSError:
            pass
    return ImageFont.load_default()


def ts(rec: dict) -> float:
    s = rec.get("stamp") or {}
    return float(s.get("sec", 0)) + float(s.get("nanosec", 0)) / 1e9


def load(path: str) -> list:
    if not os.path.exists(path):
        return []
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def parse_table(text: str) -> dict:
    out = {}
    for item in text.split(";"):
        if ":" not in item:
            continue
        name, xy = item.split(":", 1)
        try:
            x, y = xy.split(",")
            out[name.strip()] = (float(x), float(y))
        except ValueError:
            continue
    return out


class Timeline:
    """按时间回放：位置走插值，状态走"最近一次事件"。"""

    def __init__(self, poses: list, events: list, leases: list):
        self.poses = {}
        for p in poses:
            self.poses.setdefault(p["robot_id"], []).append((ts(p), p["x"], p["y"]))
        for series in self.poses.values():
            series.sort()

        self.events = sorted(events, key=ts)
        self.revocations = [l for l in leases if l.get("event") == "revoked"]
        self.t0 = min([p[0][0] for p in self.poses.values() if p] or [0.0])
        ends = [ts(e) for e in self.events] + [ts(r) for r in self.revocations]
        self.t1 = max(ends or [self.t0]) + 1.0
        # 打印关键时刻时用原始起点，否则截窗后会打出负数
        self.origin = self.t0

    def interesting_span(self):
        """返回 (第一个有意思的事件时刻, 最后一个事件时刻)。

        录像是从"启动"那刻开始录的，而启动阶段要等 ros2 launch(14s) + 记录器 +
        节点清点 + RViz，这段时间三台车都静止 —— 直接放会先来 20~30 秒空画面。
        所以自动裁掉这段死时间。
        """
        marks = [ts(e) for e in self.events
                 if e.get("event_type") in ("parse_start", "bid_won", "started",
                                            "mission_succeeded", "mission_failed",
                                            "mission_preempted")]
        marks += [ts(r) for r in self.revocations]
        if not marks:
            return self.t0, self.t1
        return min(marks), max(marks)

    def position(self, robot: str, t: float):
        series = self.poses.get(robot)
        if not series:
            return (0.0, 0.0)
        if t <= series[0][0]:
            return series[0][1], series[0][2]
        for i in range(len(series) - 1):
            ta, xa, ya = series[i]
            tb, xb, yb = series[i + 1]
            if ta <= t <= tb:
                span = (tb - ta) or 1e-6
                k = (t - ta) / span
                return xa + (xb - xa) * k, ya + (yb - ya) * k
        return series[-1][1], series[-1][2]

    def state(self, robot: str, t: float):
        """返回 (state, node, event_text)。"""
        state, node, caption = "idle", "", ""
        for e in self.events:
            if ts(e) > t:
                break
            if e.get("robot_id") != robot:
                continue
            et = e.get("event_type")
            if et == "started":
                state, node = "busy", e.get("node_id", "")
                caption = f"{e.get('mission_id')}/{e.get('node_id')} 执行中"
            elif et in ("succeeded", "failed"):
                state, node = "idle", ""
                caption = f"{e.get('node_id')} {'完成' if et == 'succeeded' else '失败'}"
            elif et == "mission_preempted":
                state, node = "preempt", ""
                caption = "任务被抢占"
        for r in self.revocations:
            if ts(r) <= t and r.get("robot_id") == robot:
                state, node = "lost", ""
                caption = "租约被撤销（robot_lost）"
        return state, node, caption

    def latest_caption(self, t: float) -> str:
        best = ""
        for e in self.events:
            if ts(e) > t:
                break
            et = e.get("event_type")
            if et in ("started", "succeeded", "failed", "mission_preempted",
                      "mission_succeeded", "mission_failed"):
                best = f"{e.get('mission_id')}  {e.get('node_id') or '-'}  {et}"
        for r in self.revocations:
            if ts(r) <= t:
                best = f"租约撤销  {r.get('robot_id')}  {r.get('reason')}"
        return best


def draw_car(d: ImageDraw.ImageDraw, x, y, color, heading=0.0, scale=1.0):
    """画一辆小车：车身 + 车顶 + 四个轮子 + 朝向三角。"""
    L, W = 34 * scale, 22 * scale
    # 车身
    d.rounded_rectangle([x - L / 2, y - W / 2, x + L / 2, y + W / 2],
                        radius=5 * scale, fill=color, outline=(60, 66, 74), width=1)
    # 车顶
    d.rounded_rectangle([x - L * 0.22, y - W * 0.32, x + L * 0.12, y + W * 0.32],
                        radius=3 * scale, fill=tuple(min(255, int(c * 1.18)) + 0 for c in color),
                        outline=(60, 66, 74))
    # 轮子
    for dx, dy in ((L * 0.30, -W / 2), (L * 0.30, W / 2), (-L * 0.30, -W / 2), (-L * 0.30, W / 2)):
        d.ellipse([x + dx - 4 * scale, y + dy - 4 * scale,
                   x + dx + 4 * scale, y + dy + 4 * scale],
                  fill=(45, 48, 52))
    # 朝向三角
    tip = (x + L / 2 + 8 * scale, y)
    d.polygon([(x + L / 2 - 2, y - 5 * scale), (x + L / 2 - 2, y + 5 * scale), tip],
              fill=color, outline=(60, 66, 74))


def render(args) -> int:
    poses = load(args.poses)
    events = load(args.events)
    leases = load(args.leases)
    # 物体状态：每个 object_id 一串 (时间, 状态)，画帧时取「该时刻最近一次」
    objects = load(getattr(args, "objects", "")) if getattr(args, "objects", "") else []
    obj_series = {}
    for rec in objects:
        obj_series.setdefault(rec.get("object_id", "box"), []).append(rec)
    for _k in obj_series:
        obj_series[_k].sort(key=ts)
    if not poses:
        print(f"没有位姿数据: {args.poses}\n先跑一次 run_m5.sh 或 demo.sh（新版会记录 poses）")
        return 2

    poses_tbl = parse_table(args.pose_table)
    tl = Timeline(poses, events, leases)
    # 竞标被排除（能力不足）的机器人 -> 黄闪 1.8s 后回灰。
    # 数据来自调度器的 bid_skipped 事件；和 etos_viz 的闪烁语义保持一致。
    # 接管时刻：物体被别人重新拿起来（object_recovered）。
    # 用来在车上标一句"← 接管"，否则观众不知道它为什么突然开过去。
    takeover_events = sorted(
        (ts(e), e.get("robot_id")) for e in events
        if e.get("event_type") == "object_recovered" and e.get("robot_id"))
    skip_events = sorted(
        (ts(e), e.get("robot_id")) for e in events
        if e.get("event_type") == "bid_skipped" and e.get("robot_id"))

    # 基准区间：auto = 自动裁掉开头等启动的死时间；none = 整段录像
    # start/end 一律相对"基准区间的起点"，这样无论裁不裁，语义都一致。
    if args.trim == "auto":
        first, last = tl.interesting_span()
        base0 = max(tl.origin, first - args.lead)
        base1 = min(tl.t1, last + args.tail)
    else:
        base0, base1 = tl.origin, tl.t1
    tl.t0 = base0 + args.start if args.start > 0 else base0
    tl.t1 = base0 + args.end if args.end > 0 else base1
    if tl.t1 <= tl.t0:
        print(f"区间为空（start={args.start} end={args.end}），不动手")
        return 2
    robots = sorted(tl.poses)

    W, H = int(960 * args.scale), int(600 * args.scale)
    pad_l, pad_r, pad_t, pad_b = 60, 40, 50, 90
    xs = [p[1] for s in tl.poses.values() for p in s] + [v[0] for v in poses_tbl.values()]
    ys = [p[2] for s in tl.poses.values() for p in s] + [v[1] for v in poses_tbl.values()]
    # 物体（箱子）也要进画面边界，否则它可能在可视区外
    xs += [float(r.get("x", 0.0)) for r in objects]
    ys += [float(r.get("y", 0.0)) for r in objects]
    minx, maxx = min(xs) - 1.2, max(xs) + 1.2
    miny, maxy = min(ys) - 1.2, max(ys) + 1.2

    def sx(wx):
        return pad_l + (wx - minx) / (maxx - minx) * (W - pad_l - pad_r)

    def sy(wy):
        # y 轴翻转：世界 y 向上，屏幕 y 向下
        return H - pad_b - (wy - miny) / (maxy - miny) * (H - pad_t - pad_b)

    frames = []
    total = int((tl.t1 - tl.t0) * args.fps) + 1
    f_title, f_small, f_cap = font(int(20 * args.scale)), font(int(13 * args.scale)), font(int(15 * args.scale))

    for i in range(total):
        t = tl.t0 + i / args.fps
        img = Image.new("RGB", (W, H), BG)
        d = ImageDraw.Draw(img)

        d.text((pad_l, 16 * args.scale), "ETOS 多机协同 · 事件回放", font=f_title, fill=TEXT)
        d.text((W - 210 * args.scale, 20 * args.scale),
               f"t + {t - tl.t0:5.1f}s", font=f_small, fill=MUTED)

        # 网格
        for gx in range(int(math.floor(minx)), int(math.ceil(maxx)) + 1):
            d.line([(sx(gx), pad_t), (sx(gx), H - pad_b)], fill=GRID)
            d.text((sx(gx) + 2, H - pad_b + 4), str(gx), font=f_small, fill=MUTED)
        for gy in range(int(math.floor(miny)), int(math.ceil(maxy)) + 1):
            d.line([(pad_l, sy(gy)), (W - pad_r, sy(gy))], fill=GRID)
            d.text((pad_l - 22, sy(gy) - 7), str(gy), font=f_small, fill=MUTED)

        # 任务点
        for name, (wx, wy) in sorted(poses_tbl.items()):
            cx, cy = sx(wx), sy(wy)
            r = 13 * args.scale
            d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=C_POSE, width=2,
                      fill=(236, 234, 248))
            d.text((cx - len(name) * 3.2, cy - r - 16 * args.scale), name,
                   font=f_small, fill=C_POSE)

        # 车
        for rid in robots:
            wx, wy = tl.position(rid, t)
            state, node, _ = tl.state(rid, t)
            color = {"busy": C_BUSY, "lost": C_LOST, "preempt": C_PREEMPT}.get(state, C_IDLE)
            # 竞标被排除：黄闪 1.8 秒（0.25s 节奏），之后回到正常颜色（灰/绿）
            for et, erid in skip_events:
                if erid != rid:
                    continue
                age = t - et
                if 0.0 <= age < 1.8:
                    on = int(age / 0.25) % 2 == 0
                    color = C_INELIGIBLE if on else C_IDLE
                    node = "竞选失败"
                    break
            cx, cy = sx(wx), sy(wy)
            draw_car(d, cx, cy, color, scale=args.scale)

            # 失联时画红色冲击环
            if state == "lost":
                for k, alpha_r in enumerate((26, 20, 14)):
                    r = alpha_r * args.scale
                    shade = min(255, 200 + k * 20)
                    d.ellipse([cx - r, cy - r, cx + r, cy + r],
                              outline=(shade, 60, 60), width=2)

            label = rid if state != "busy" else f"{rid}→{node}"
            if state == "lost":
                label = f"{rid} 失联"
            d.text((cx - len(label) * 3.4, cy + 20 * args.scale), label,
                   font=f_small, fill=color)

        # 物体（箱子）。**按它自己记录的真实位置画**（不吸附到车）。
        #
        # 教训：上一版为了"看起来在车上"把被拿着的箱子直接画到车的渲染位置上，
        # 结果车还没走到箱子那里，箱子就已经跳到车上了（用户一眼看出来）。
        # 可视化必须画系统的真实状态：世界服务 5Hz 上报箱子位置，
        # 车没到它就在原地；拿起之后它的位置本来就等于车的真实位置。
        BOX_COLORS = {"red": (200, 40, 40), "green": (40, 160, 60),
                      "blue": (50, 100, 220)}
        for oid in sorted(obj_series):
            rec = None
            for cand in obj_series[oid]:
                if ts(cand) <= t:
                    rec = cand
                else:
                    break
            if rec is None:
                continue
            col = BOX_COLORS.get(str(oid).split(":")[-1], (200, 40, 40))
            # 位置有两股流（物体 10Hz / 位姿 5Hz），相位差约 0.16m。
            # 但**只有当箱子记录位置本来就贴着车（<1m）才吸附到车上**：
            #   - 贴得近：吸附 ⇒ 肉眼看不到延迟；
            #   - 差得远：按记录画 ⇒ 不会出现"车没到、箱子已经上车"的假画面。
            bx, by = sx(float(rec.get("x", 0.0))), sy(float(rec.get("y", 0.0)))
            if rec.get("held") and rec.get("holder_robot"):
                car = tl.position(rec["holder_robot"], t)
                if math.hypot(car[0] - float(rec.get("x", 0.0)),
                              car[1] - float(rec.get("y", 0.0))) <= 1.0:
                    bx, by = sx(car[0]), sy(car[1])
            r = 8 * args.scale
            if rec.get("held"):
                # 被拿着：画得比车身略小，压着十字捆扎线，表示"车顶上的货"
                d.rectangle([bx - r, by - r, bx + r, by + r],
                            fill=col, outline=(25, 25, 25), width=2)
                d.line([(bx - r, by), (bx + r, by)], fill=(25, 25, 25), width=2)
                d.line([(bx, by - r), (bx, by + r)], fill=(25, 25, 25), width=2)
            else:
                # 在地上：稍大一点、只描边不画十字，和"车上的货"区分开
                r2 = 9 * args.scale
                d.rectangle([bx - r2, by - r2, bx + r2, by + r2],
                            fill=col, outline=(25, 25, 25), width=2)

        # 图例：**车用圆，物体用方块**。
        # 早先"失联"和"箱子"都是红色小方块，图例里像两个红箱子（用户指出过两次）——
        # 颜色区分不了，改用形状区分，并在箱子上画十字（与画面里的方块同形）。
        lx, ly = pad_l, H - 34 * args.scale
        for txt, col in (
            ("空闲", C_IDLE), ("执行中", C_BUSY),
            ("被抢占", C_PREEMPT), ("失联", C_LOST),
            ("竞选失败", C_INELIGIBLE),
        ):
            d.ellipse([lx, ly + 3, lx + 10, ly + 13], fill=col)
            d.text((lx + 14, ly), txt, font=f_small, fill=MUTED)
            lx += 76 * args.scale
        d.rectangle([lx, ly + 3, lx + 11, ly + 14], fill=(200, 40, 40),
                    outline=(25, 25, 25), width=1)
        d.line([(lx, ly + 8), (lx + 11, ly + 8)], fill=(25, 25, 25))
        d.line([(lx + 5, ly + 3), (lx + 5, ly + 14)], fill=(25, 25, 25))
        d.text((lx + 15, ly), "方块（物体）", font=f_small, fill=MUTED)

        # 当前事件
        cap = tl.latest_caption(t)
        if cap:
            d.rectangle([pad_l, H - 78 * args.scale, W - pad_r, H - 52 * args.scale],
                        fill=(236, 240, 246))
            d.text((pad_l + 8, H - 74 * args.scale), cap, font=f_cap, fill=TEXT)

        frames.append(img)

    out = args.out
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)

    # 导出指定时刻的静帧（文档配图用，比动图更容易在 PDF/PPT 里对齐）
    if args.stills:
        stem = os.path.splitext(os.path.basename(out))[0]
        for token in args.stills.split(","):
            token = token.strip()
            if not token:
                continue
            t_abs = float(token)
            # 静帧时刻一律相对最终动图起点，与左上角计时器一致
            idx = int(t_abs * args.fps)
            if not (0 <= idx < len(frames)):
                print(f"  跳过静帧 t={token}s（超出范围）")
                continue
            still = os.path.join(os.path.dirname(os.path.abspath(out)),
                                 f"{stem}_t{int(t_abs):02d}s.png")
            frames[idx].save(still)
            print(f"  静帧 {os.path.basename(still)}  （动图 t+{t_abs:.0f}s）")

    frames[0].save(out, save_all=True, append_images=frames[1:],
                   duration=int(1000 / args.fps), loop=0, optimize=True)
    print(f"已生成 {out}   {len(frames)} 帧 / {tl.t1 - tl.t0:.1f}s / {args.fps}fps")
    print(f"  文件大小 {os.path.getsize(out) / 1024:.0f} KB")

    # ------------------------------------------------------------ 关键时刻
    # 时间轴与动图左上角的计时器对齐（都相对动图起点），不然对不上号
    print(f"\n动图区间：+0.0s ~ +{tl.t1 - tl.t0:.1f}s（已裁掉开头 {tl.t0 - tl.origin:.1f}s 的启动等待）")
    print("关键时刻（相对动图起点）：")
    for e in tl.events:
        if e.get("event_type") == "bid_won":
            try:
                det = json.loads(e.get("detail_json") or "{}")
                print(f"  +{ts(e) - tl.t0:5.1f}s  {e.get('node_id')} 中标 {det.get('winner')}")
            except json.JSONDecodeError:
                pass
    for r in tl.revocations:
        print(f"  +{ts(r) - tl.t0:5.1f}s  租约撤销 {r.get('robot_id')} ({r.get('reason')})")
    for e in tl.events:
        if e.get("event_type") in ("mission_succeeded", "mission_failed", "mission_preempted"):
            print(f"  +{ts(e) - tl.t0:5.1f}s  {e.get('mission_id')} {e.get('event_type')}")

    # ------------------------------------------------------------ 自检
    # 只看**本窗口内**的撤销事件：早先取全局第一个，导致普通搬运的动图也会去数红像素
    # （红方块本身就是红的），打印出「✓ 失联车变红」的假阳性。
    in_window = [r for r in tl.revocations if tl.t0 <= ts(r) <= tl.t1]
    if in_window:
        t_rev = ts(in_window[0])
        idx = int((t_rev - tl.t0) * args.fps) + 3
        idx = max(0, min(idx, len(frames) - 1))
        px = frames[idx].load()
        red = sum(1 for x in range(W) for y in range(H)
                  if px[x, y][0] > 150 and px[x, y][1] < 90 and px[x, y][2] < 90)
        print(f"\n自检：撤销后第 {idx} 帧的红色像素 {red} 个 —— "
              + ("✓ 失联车确实变红了" if red > 300 else "✗ 没看到红色，检查数据"))
        return 0 if red > 300 else 1
    print("\n自检：本窗口内没有租约撤销事件（动图只展示正常调度）")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--poses", default="/tmp/etos_poses.jsonl")
    ap.add_argument("--events", default="/tmp/etos_events.jsonl")
    ap.add_argument("--leases", default="/tmp/etos_leases.jsonl")
    # 物体世界状态（etos_world 发布，记录器 objects_file 落盘）。
    # 不传也能生成，只是画不出箱子 —— 箱子不在这三份文件里。
    ap.add_argument("--objects", default="/tmp/etos_objects.jsonl")
    ap.add_argument("--out", default="demo.gif")
    ap.add_argument("--fps", type=int, default=8)
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--start", type=float, default=0.0, help="起始偏移（秒）")
    ap.add_argument("--end", type=float, default=0.0, help="结束时刻（秒），0=到结尾")
    ap.add_argument("--stills", default="",
                    help="逗号分隔的时刻（相对动图起点，秒），导出这些时刻的静帧 PNG")
    ap.add_argument("--trim", choices=["auto", "none"], default="auto",
                    help="auto=自动裁掉开头等启动的死时间（默认）；none=原样")
    ap.add_argument("--lead", type=float, default=1.0, help="自动裁剪时保留的前导秒数")
    ap.add_argument("--tail", type=float, default=2.0, help="自动裁剪时保留的收尾秒数")
    ap.add_argument("--pose-table",
                    default="home:0,0;door:8,0;table:2,3;room_1:2,2;room_2:6,2;room_3:4,6")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(render(args))
