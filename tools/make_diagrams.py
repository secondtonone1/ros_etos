#!/usr/bin/env python3
"""生成文档配图（PNG）。不依赖 graphviz，只用 matplotlib。

输出到 项目方案/assets/images/。
所有图用同一套配色，保证文档里看起来是一套东西。

用法：
    python tools/make_diagrams.py

图目录（与博客文章一一对应）：
    01 架构分层       → 00_导读 / 01_为什么做这个项目
    02 任务生命周期   → 10_可观测性与压测
    03 租约状态机     → 07_租约与恰好一次
    04 故障重分配     → 06_调度器
    05 校验流水线     → 05_编译器
    06 三幕演示流程   → 02_效果先行（NEW）
    07 物体世界状态机 → 08_技能层与资源锁（NEW）
    08 技能执行时序   → 03_纵向主线（NEW）
"""

from __future__ import annotations

import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

# ---------------------------------------------------------------- 中文字体
CJK_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]
for path in CJK_CANDIDATES:
    if os.path.exists(path):
        from matplotlib import font_manager

        font_manager.fontManager.addfont(path)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=path).get_name()
        break
plt.rcParams["axes.unicode_minus"] = False

# ---------------------------------------------------------------- 配色
C_L4 = "#E3F2FD"; E_L4 = "#1565C0"   # 编排 / 蓝
C_L3 = "#FFF3E0"; E_L3 = "#E65100"   # 调度 / 橙
C_L2 = "#E8F5E9"; E_L2 = "#2E7D32"   # 执行 / 绿
C_L1 = "#F3E5F5"; E_L1 = "#6A1B9A"   # 技能 / 紫
C_L5 = "#ECEFF1"; E_L5 = "#455A64"   # 观测 / 灰
C_WARN = "#FFEBEE"; E_WARN = "#C62828"
C_OK = "#E8F5E9"; E_OK = "#2E7D32"
C_TEXT = "#212121"
C_ARROW = "#546E7A"
C_WORLD = "#E0F2F1"; E_WORLD = "#00695C"   # 物体世界 / 青

OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "assets", "images")


def new_ax(w: float, h: float):
    fig, ax = plt.subplots(figsize=(w, h), dpi=200)
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis("off")
    return fig, ax


def box(ax, x, y, w, h, text, fc, ec, fs=10, weight="normal", radius=1.2, lw=1.4):
    ax.add_patch(FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0,rounding_size={radius}",
        linewidth=lw, facecolor=fc, edgecolor=ec, zorder=3))
    if text:
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
                fontsize=fs, color=C_TEXT, weight=weight, zorder=4, linespacing=1.5)


def arrow(ax, p1, p2, color=C_ARROW, lw=1.4, style="-|>", ls="-", rad=0.0, fs=8,
          label=None, label_off=(0, 0), zorder=2):
    ax.add_patch(FancyArrowPatch(
        p1, p2, arrowstyle=style, mutation_scale=14, linewidth=lw,
        color=color, linestyle=ls, zorder=zorder,
        connectionstyle=f"arc3,rad={rad}"))
    if label:
        mx, my = (p1[0] + p2[0]) / 2 + label_off[0], (p1[1] + p2[1]) / 2 + label_off[1]
        ax.text(mx, my, label, ha="center", va="center", fontsize=fs,
                color=color, zorder=5,
                bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="none", alpha=0.9))


def save(fig, name: str, ax=None):
    os.makedirs(OUT_DIR, exist_ok=True)
    # 程序化布局检查：没有视觉模型可看图，就用几何检查兜住「文字越出画布」
    if ax is not None:
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        bad = []
        for t in ax.texts:
            bb = t.get_window_extent(renderer=renderer).transformed(ax.transData.inverted())
            if bb.x0 < -3 or bb.y0 < -3 or bb.x1 > 103 or bb.y1 > 103:
                bad.append((t.get_text().splitlines()[0][:16],
                            round(bb.x0), round(bb.y0), round(bb.x1), round(bb.y1)))
        if bad:
            print(f"  ! {name}: {len(bad)} 处文字越界 {bad[:4]}")
    path = os.path.join(OUT_DIR, name)
    fig.savefig(path, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"  ✓ {name}")


# ================================================================ 图 1 架构
def draw_architecture():
    fig, ax = new_ax(11.4, 7.8)
    ax.text(50, 97, "ETOS 五层架构（10 个包）", ha="center", fontsize=16,
            weight="bold", color=C_TEXT)

    layers = [
        (80, "L5  观测", "事件流 / 位姿 / 租约 / 物体状态 → 指标 → 报告（etos_eval）",
         C_L5, E_L5, "Python"),
        (62, "L4  编排", "自然语言 → 任务图（DAG）→ 六道校验（etos_compiler）",
         C_L4, E_L4, "Python"),
        (44, "L3  调度", "合同网拍卖 · 租约 / epoch · 故障重分配（etos_scheduler + etos_lease）",
         C_L3, E_L3, "C++"),
        (26, "L2  执行", "资源锁 · 重试 · 补偿 · 抢占（etos_executor）",
         C_L2, E_L2, "C++"),
        (8, "L1  技能", "navigate_to / detect / grasp / release / speak（etos_skill）",
         C_L1, E_L1, "C++"),
    ]
    for y, title, desc, fc, ec, who in layers:
        box(ax, 4, y, 68, 14, "", fc, ec, lw=1.6)
        ax.text(8, y + 9.2, title, ha="left", va="center", fontsize=12,
                weight="bold", color=ec)
        ax.text(8, y + 4.2, desc, ha="left", va="center", fontsize=8.8, color=C_TEXT)
        ax.text(69.5, y + 7, who, ha="right", va="center", fontsize=7.8, color=ec)

    # 右侧：两个"旁路/支撑"服务
    box(ax, 76, 62, 21, 32, "", C_WORLD, E_WORLD, lw=1.6)
    ax.text(86.5, 88, "etos_world", ha="center", fontsize=10, weight="bold",
            color=E_WORLD)
    ax.text(86.5, 80, "物体世界状态\n谁拿着 / 掉在哪\nTTL 兜底", ha="center",
            fontsize=8, color=C_TEXT)
    ax.text(86.5, 68, "C++", ha="center", fontsize=7.5, color=E_WORLD)

    box(ax, 76, 40, 21, 16, "", C_L5, E_L5, lw=1.6)
    ax.text(86.5, 51, "etos_viz", ha="center", fontsize=10, weight="bold", color=E_L5)
    ax.text(86.5, 44.5, "RViz 标记\n（只画真实状态）", ha="center", fontsize=8)

    arrow(ax, (72, 66), (76, 66), label="持有权", fs=7.5, label_off=(0, 2.5))
    arrow(ax, (76, 48), (72, 48), label="订阅", fs=7.5, label_off=(0, 2.5))
    arrow(ax, (72, 20), (76, 44), lw=1.0, ls="--")

    # 层间数据流（左侧，自下而上）
    for y in (22, 40, 58, 76):
        arrow(ax, (36, y), (36, y + 4), color=C_ARROW, lw=1.6)

    ax.text(37, 3, "契约层 etos_interfaces：.msg / .action / .srv —— 全项目唯一真相源",
            ha="center", va="center", fontsize=9.2, style="italic", color="#37474F")
    ax.text(37, -1.5, "鉴权：租约申请/续租/复核/释放 + 物体申请/释放，6 个入口都要 token",
            ha="center", va="center", fontsize=8.2, style="italic", color=E_WARN)
    save(fig, "01_架构分层.png", ax)


# ================================================================ 图 2 生命周期
def draw_lifecycle():
    fig, ax = new_ax(12.4, 6.8)
    ax.text(50, 96, "一次任务的生命周期（以「把箱子搬到门口」为例）", ha="center",
            fontsize=15.5, weight="bold")

    steps = [
        (3, "① 一句话", '"把红色箱子\n搬到门口"', C_L4, E_L4),
        (22, "② 编译成图", "6 个节点 + DAG\n六道校验", C_L4, E_L4),
        (41, "③ 逐节点拍卖", "各车报价\n最低价中标", C_L3, E_L3),
        (60, "④ 申请租约", "lease_id + epoch\n鉴权 token", C_L3, E_L3),
        (79, "⑤ 执行技能", "资源锁 → 动作\n→ 释放", C_L2, E_L2),
    ]
    for x, title, desc, fc, ec in steps:
        box(ax, x, 74, 17, 16, "", fc, ec)
        ax.text(x + 8.5, 84, title, ha="center", va="center",
                fontsize=9.2, weight="bold", color=ec)
        ax.text(x + 8.5, 78.5, desc, ha="center", va="center", fontsize=8)
    for i in range(len(steps) - 1):
        arrow(ax, (steps[i][0] + 17, 82), (steps[i + 1][0], 82))

    # 物体持有权（新增：世界服务是权威）
    box(ax, 33, 50, 34, 14,
        "⑤.5 物体持有权（etos_world）\n acquire_object → 10Hz 上报位置 → release_object\n"
        "谁拿着、掉在哪，只有世界服务说了算", C_WORLD, E_WORLD, fs=8.2)
    arrow(ax, (60, 74), (60, 64), color=E_WORLD)

    # 事件流
    box(ax, 8, 30, 46, 13,
        "⑥ 事件流：started / succeeded / failed / queued\nrevoked / object_recovered → 指标 → 报告",
        C_L5, E_L5, fs=8.4)
    arrow(ax, (87.5, 74), (87.5, 36.5), color=C_ARROW, lw=1.2)
    arrow(ax, (87.5, 36.5), (54, 36.5), color=C_ARROW, lw=1.2)
    ax.text(89.5, 55, "落盘", fontsize=8, color=C_ARROW, va="center", rotation=90)

    # 失败分支
    box(ax, 60, 30, 36, 13,
        "失败 / 失联 / 载货被干掉？\n→ 重试 → 重拍 → 接管（re-grasp）", C_WARN, E_WARN, fs=8.4)
    arrow(ax, (78, 50), (78, 43), color=E_WARN, ls="--")
    arrow(ax, (60, 36.5), (23, 74), color=E_WARN, ls="--", rad=0.35,
          label="重拍", fs=7.5, label_off=(-1, 9))

    ax.text(50, 18, "可靠性不是主路径的装饰：失败是正常路径，必须有回头箭",
            ha="center", fontsize=9.2, style="italic", color=E_WARN)
    ax.text(50, 10, "「恰好一次」= 租约(epoch fencing) + 资源锁 + 物体持有权 三层防护",
            ha="center", fontsize=9.2, style="italic", color=E_WORLD)
    save(fig, "02_任务生命周期.png", ax)


# ================================================================ 图 3 租约状态机
def draw_lease():
    fig, ax = new_ax(9.4, 6.6)
    ax.text(50, 96, "租约的状态与续租", ha="center", fontsize=16, weight="bold")

    box(ax, 34, 72, 32, 12, "granted\n已授权", C_OK, E_OK, fs=11, weight="bold")
    box(ax, 2, 38, 26, 12, "released\n干完交还", C_L2, E_L2, fs=10)
    box(ax, 37, 38, 26, 12, "expired\nTTL 到期", C_L3, E_L3, fs=10)
    box(ax, 72, 38, 26, 12, "revoked\n心跳丢失", C_WARN, E_WARN, fs=10)

    arrow(ax, (42, 72), (18, 50), label="正常完成", fs=8, label_off=(-6, 3))
    arrow(ax, (50, 72), (50, 50), label="到点没交差", fs=8, label_off=(11.5, 0))
    arrow(ax, (58, 72), (82, 50), label="失联", fs=8, label_off=(5, 3))

    # 续租自环（新增）
    ax.add_patch(FancyArrowPatch((66, 82), (66, 74), arrowstyle="-|>",
                                mutation_scale=14, lw=1.4, color=E_L3,
                                connectionstyle="arc3,rad=-0.9", zorder=2))
    ax.text(78, 86, "renew_lease", fontsize=8, color=E_L3, ha="center")
    ax.text(78, 82.5, "TTL/3 自动续", fontsize=7.5, color=E_L3, ha="center")

    ax.text(50, 27, "只有 granted 的持有者有权执行；每次执行前还要「复核」", ha="center",
            fontsize=9.2, color=C_TEXT)
    ax.text(50, 20, "租约申请/续租/复核/释放 4 个入口都校验 token", ha="center",
            fontsize=8.8, color=E_WARN)
    ax.text(50, 10, "租约把「判断对方死活」换成「看自己的表到没到点」",
            ha="center", fontsize=10, style="italic", color=E_L3)
    save(fig, "03_租约状态机.png", ax)


# ================================================================ 图 4 故障重分配
def draw_failover():
    fig, ax = new_ax(12.4, 6.4)
    ax.text(50, 96, "载货车半路被干掉：箱子怎么救回来", ha="center",
            fontsize=15.5, weight="bold")

    ax.plot([6, 94], [55, 55], color="#B0BEC5", lw=2, zorder=1)
    ax.text(95, 55, "t", fontsize=10, color="#78909C", va="center")

    marks = [
        (11, "抓取完成", "robot_a 持有箱子\n10Hz 上报位置", C_L2, E_L2, 1),
        (30, "robot_a 被 kill", "进程消失\n心跳停止", C_WARN, E_WARN, -1),
        (49, "心跳超时", "撤销租约\n箱子「掉在最后位置」", C_L3, E_L3, 1),
        (66, "重规划", "查物体世界\n派有臂车去拿", C_WORLD, E_WORLD, -1),
        (84, "接管成功", "object_recovered\n送到目的地", C_OK, E_OK, 1),
    ]
    for x, title, desc, fc, ec, up in marks:
        ax.plot([x, x], [55, 62 if up else 48], color=ec, lw=1.2, ls=":", zorder=2)
        y = 63 if up else 28
        box(ax, x - 12, y, 24, 16, "", fc, ec, lw=1.3)
        ax.text(x, y + 11, title, ha="center", va="center", fontsize=8.8,
                weight="bold", color=ec)
        ax.text(x, y + 5, desc, ha="center", va="center", fontsize=7.5)

    ax.annotate("", xy=(60, 55), xytext=(36, 55),
                arrowprops=dict(arrowstyle="<|-|>", color=E_L3, lw=1.4))
    ax.text(48, 51, "失联判定：心跳超时（m3 演示 6s / mvp0 2.5s）", ha="center",
            fontsize=7.8, color=E_L3,
            bbox=dict(boxstyle="round,pad=0.3", fc="white", ec="none"))

    ax.text(50, 16, "关键：旧机器人就算活过来，epoch 已过期，它的写入会被 fencing 拒绝",
            ha="center", fontsize=9, style="italic", color=C_TEXT)
    ax.text(50, 9, "箱子不是「跟着车消失」：世界服务按最后已知位置判掉落，接管车照实去拿",
            ha="center", fontsize=8.8, style="italic", color=E_WORLD)
    save(fig, "04_故障重分配.png", ax)


# ================================================================ 图 5 校验流水线
def draw_pipeline():
    fig, ax = new_ax(10, 7.4)
    ax.text(50, 97, "LLM 输出要过六道关", ha="center", fontsize=16, weight="bold")

    gates = [
        ("① 约束解码", "输出必须是合法 JSON"),
        ("② 技能存在性", "只能用它真会的技能"),
        ("③ 参数 schema", "必填项 / 枚举 / 取值范围"),
        ("④ 语义域", "点位、物体必须是它认识的"),
        ("⑤ 前置条件链", "先 detect 才能 grasp"),
        ("⑥ 指令一致性", "计划里的动作，指令里得有依据"),
    ]
    y = 84
    for i, (name, desc) in enumerate(gates):
        box(ax, 10, y, 52, 10, "", C_L4 if i < 4 else C_L3, E_L4 if i < 4 else E_L3, lw=1.3)
        ax.text(13, y + 6.4, name, ha="left", va="center", fontsize=10,
                weight="bold", color=E_L4 if i < 4 else E_L3)
        ax.text(13, y + 3.2, desc, ha="left", va="center", fontsize=8.3)
        ax.text(64.5, y + 5, "×", fontsize=14, color=E_WARN, weight="bold",
                ha="left", va="center")
        y -= 12.2

    for i in range(len(gates) - 1):
        yy = 84 - i * 12.2
        arrow(ax, (36, yy), (36, yy - 2.2), lw=1.2)
    arrow(ax, (36, 84 - 5 * 12.2), (36, 16.5), lw=1.6)

    box(ax, 14, 4, 44, 10, "√ 允许执行", C_OK, E_OK, fs=11, weight="bold")
    box(ax, 66, 4, 28, 10, "× 拒绝执行\n（绝不降级糊弄）", C_WARN, E_WARN, fs=9)

    ax.text(50, 92.5, "任何一道不过 → 带着错误回灌重试 → 还不通过就拒绝",
            ha="center", fontsize=8.8, color=E_WARN)
    save(fig, "05_校验流水线.png", ax)


# ================================================================ 图 6 三幕演示流程（NEW）
def draw_story():
    fig, ax = new_ax(12.6, 6.6)
    ax.text(50, 96, "三幕演示 demo_story.sh：每一幕验证一条机制", ha="center",
            fontsize=15.5, weight="bold")

    acts = [
        (4, "第一幕  搬运 + 回出发点", C_L4, E_L4),
        (35, "第二幕  三车并行巡检", C_L3, E_L3),
        (66, "第三幕  载货故障接管", C_WARN, E_WARN),
    ]
    for x, title, fc, ec in acts:
        box(ax, x, 78, 30, 11, title, fc, ec, fs=10.5, weight="bold")

    details = [
        ("① 竞标：无机械臂的车\n   黄闪 1.8s → 被排除\n"
         "② 中标车去 table 抓箱\n③ 搬到 door 放下\n④ 返回出发点 (0,0)",
         C_L4, E_L4),
        ("① 一句话拆成 3 个节点\n② 每台车各拿一个\n"
         "③ 三车几乎同时出发\n④ 三条链互不干扰",
         C_L3, E_L3),
        ("① 载货车途中被 kill\n② 箱子按「掉落」处理\n"
         "③ 别的车 detect→grasp 接管\n④ 送到终点（object_recovered）",
         C_WARN, E_WARN),
    ]
    for (x, _, _, _), (text, fc, ec) in zip(acts, details):
        box(ax, x, 40, 30, 32, text, fc, ec, fs=8.2, lw=1.3)

    for x, _, _, _ in acts:
        arrow(ax, (x + 15, 78), (x + 15, 72), lw=1.4)

    # 自检栏
    box(ax, 4, 22, 92, 12,
        "自检 11 项：节点数 ≥8 · 竞标排除 · 任务成功 · 箱子到 door · 回到出发点 · "
        "3 节点 3 车并行 · 巡检成功 · 箱子被拿起 · 载货故障后仍成功 · object_recovered · 箱子回 table",
        C_L5, E_L5, fs=7.8)

    ax.text(50, 12, "每幕结束读一次落盘 JSONL（events / objects / poses / leases），"
                    "断言「应该发生的副作用真的发生了」",
            ha="center", fontsize=8.8, style="italic", color=C_ARROW)
    ax.text(50, 5, "全程可回放：三份 JSONL → tools/make_gif.py → GIF（本文配图就是它生成的）",
            ha="center", fontsize=8.8, style="italic", color=E_WORLD)
    save(fig, "06_三幕演示流程.png", ax)


# ================================================================ 图 7 物体世界状态机（NEW）
def draw_object_state():
    fig, ax = new_ax(10.6, 6.4)
    ax.text(50, 96, "物体（箱子）在世界里的状态", ha="center", fontsize=16, weight="bold")

    box(ax, 34, 72, 32, 12, "at_pose\n在点位上（table）", C_WORLD, E_WORLD, fs=10)
    box(ax, 4, 46, 26, 12, "held\n被某台车拿着", C_L2, E_L2, fs=10)
    box(ax, 37, 46, 26, 12, "dropped\n掉在半路", C_WARN, E_WARN, fs=10)
    box(ax, 70, 46, 26, 12, "placed\n放在点位上", C_OK, E_OK, fs=10)

    arrow(ax, (45, 72), (30, 58), label="acquire_object\n（10Hz 报位置）", fs=7.5,
          label_off=(-6, 8))
    arrow(ax, (56, 72), (18, 58), color=E_L2, lw=1.2, ls="--")
    arrow(ax, (50, 45), (56, 58), label="释放/落点", fs=7.5, label_off=(6, 3))
    arrow(ax, (30, 45), (46, 58), color=E_WARN, ls="--",
          label="失联/TTL", fs=7.5, label_off=(-6, -5))
    arrow(ax, (62, 45), (72, 64), color=E_L2, ls=":", label="接管再拿", fs=7.2)

    ax.text(50, 30, "权威只有一份：etos_world（不是可视化猜的，也不是事件拼的）", ha="center",
            fontsize=9.2, color=E_WORLD)
    ax.text(50, 22, "每条状态带 TTL：短时间内没上报就判「掉落」，避免箱子永远挂在幽灵车上",
            ha="center", fontsize=8.8, color=C_TEXT)
    ax.text(50, 12, "可视化只订阅这一份状态（viz._boxes / RViz 标记 / GIF 回放）",
            ha="center", fontsize=8.8, style="italic", color=C_ARROW)
    save(fig, "07_物体世界状态机.png", ax)


# ================================================================ 图 8 技能执行时序（NEW）
def draw_sequence():
    fig, ax = new_ax(12.6, 7.2)
    ax.text(50, 96, "一次技能执行要过的 6 道关卡（时序）", ha="center",
            fontsize=15.5, weight="bold")

    lanes = [
        ("执行器\nexecutor", 12, E_L2),
        ("租约\nlease", 30, E_L3),
        ("技能\nskill", 50, E_L1),
        ("资源锁", 68, E_L5),
        ("物体世界\nworld", 86, E_WORLD),
    ]
    for name, x, color in lanes:
        box(ax, x - 7.5, 78, 15, 12, name, "#FFFFFF", color, fs=8.6, weight="bold")
        ax.plot([x, x], [10, 78], color="#CFD8DC", lw=1.2, ls="--", zorder=1)

    x_exec, x_lease, x_skill, x_lock, x_world = 12, 30, 50, 68, 86

    msgs = [
        (70, x_exec, x_lease, "① acquire_lease(token, ttl)", -1),
        (63, x_lease, x_exec, "lease_id + epoch", -1),
        (56, x_exec, x_skill, "② execute_skill(goal)", -1),
        (49, x_skill, x_lock, "③ acquire [chassis/arm]", -2),
        (42, x_lock, x_skill, "granted（排队时先报 queued）", -2),
        (35, x_skill, x_lease, "④ validate_lease（动前复核）", -1),
        (28, x_lease, x_skill, "valid / superseded / unknown", -1),
        (21, x_skill, x_world, "⑤ acquire_object / release_object", -1),
        (14, x_skill, x_exec, "⑥ 结果 + 事件（started/queued/succeeded）", -1),
    ]
    for y, x1, x2, label, _ in msgs:
        style = "-|>" if x2 > x1 else "-|>"
        color = "#37474F"
        if "lease" in label and "validate" in label:
            color = E_L3
        elif "object" in label:
            color = E_WORLD
        arrow(ax, (x1, y), (x2, y), color=color, lw=1.3, style=style)
        mx = (x1 + x2) / 2
        ax.text(mx, y + 1.8, label, ha="center", va="bottom", fontsize=7.2,
                color=color)

    ax.text(50, 4.5, "任何一关不过都直接 ABORT，绝不产生物理动作 —— 这是「恰好一次」的执行侧",
            ha="center", fontsize=9, style="italic", color=C_TEXT)
    save(fig, "08_技能执行时序图.png", ax)


if __name__ == "__main__":
    print("生成配图...")
    draw_architecture()
    draw_lifecycle()
    draw_lease()
    draw_failover()
    draw_pipeline()
    draw_story()
    draw_object_state()
    draw_sequence()
    print(f"完成，输出目录: {OUT_DIR}")
