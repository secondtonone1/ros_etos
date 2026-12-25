#!/usr/bin/env python3
"""生成「白板手绘风」的两张核心图：

    20_项目架构_白板风.png   —— 10 个包 + 话题/服务连线（谁调谁、走什么接口）
    21_整体流程_白板风.png   —— 一句话 → 编译 → 拍卖 → 租约 → 执行 → 事件 → 报告，
                                以及三条故障回路

为什么单独一个脚本：已有的 make_diagrams.py 是「打印版」的扁平风格（对齐、锐利），
这两张要的是「白板讲课时随手画」的感觉 —— 线条抖动、马克笔粗描边、楷体字、便签注释。
手绘感来自 matplotlib 的 path.sketch（只抖动路径，不影响文字清晰度），
字体用 Windows 自带的楷体（simkai.ttf），接近板书。

用法：python tools/make_handdrawn.py
"""

from __future__ import annotations

import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

# ---------------------------------------------------------------- 白板手绘风
CJK = r"C:\Windows\Fonts\simkai.ttf"     # 楷体：板书感
CJK_BOLD = r"C:\Windows\Fonts\simhei.ttf"  # 黑体：标题
for path in (CJK, CJK_BOLD):
    if os.path.exists(path):
        from matplotlib import font_manager

        font_manager.fontManager.addfont(path)
KAI = "KaiTi" if os.path.exists(CJK) else "sans-serif"
HEI = "SimHei" if os.path.exists(CJK_BOLD) else KAI

plt.rcParams["font.family"] = KAI
plt.rcParams["axes.unicode_minus"] = False
# 手绘核心：路径抖动（scale=抖动幅度, length=抖动波长, randomness=随机度）
plt.rcParams["path.sketch"] = (1.2, 110, 2.0)

BOARD = "#FFFDF4"      # 白板偏暖的底色
INK = "#1B2430"        # 黑色马克笔
BLUE = "#1D4E89"
ORANGE = "#B45309"
GREEN = "#1E6B3A"
RED = "#B3261E"
PURPLE = "#5B2A86"
GREY = "#5B6573"
NOTE = "#FFF3B0"       # 便签黄
NOTE_PINK = "#FFE0E0"
NOTE_BLUE = "#E3F2FD"

OUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "assets", "images")

TITLE_FX = [pe.withStroke(linewidth=2.2, foreground="white")]  # 文字下面垫白，压住抖动线


def new_ax(w: float, h: float, pad: float = 3.0):
    fig, ax = plt.subplots(figsize=(w, h), dpi=200)
    fig.patch.set_facecolor(BOARD)
    ax.set_facecolor(BOARD)
    ax.set_xlim(-pad, 100 + pad)
    ax.set_ylim(-pad, 100 + pad)
    ax.axis("off")
    return fig, ax


def wbox(ax, x, y, w, h, fc="white", ec=INK, lw=2.0, radius=1.6):
    """手绘感的圆角框（抖动由 path.sketch 统一提供）。"""
    p = FancyBboxPatch((x, y), w, h,
                       boxstyle=f"round,pad=0,rounding_size={radius}",
                       linewidth=lw, facecolor=fc, edgecolor=ec, zorder=3)
    ax.add_patch(p)
    return p


def txt(ax, x, y, s, fs=10.5, color=INK, weight="normal", ha="center", va="center",
        family=None, rotation=0, bg=False):
    kw = {}
    if bg:
        kw["path_effects"] = TITLE_FX
    return ax.text(x, y, s, fontsize=fs, color=color, ha=ha, va=va,
                   fontweight=weight, family=family or KAI, rotation=rotation,
                   zorder=6, linespacing=1.45, **kw)


def node(ax, x, y, w, h, title, sub="", color=INK, fc="white", fs=10.5, sub_fs=8.6):
    wbox(ax, x, y, w, h, fc=fc, ec=color, lw=2.1)
    if sub:
        txt(ax, x + w / 2, y + h * 0.66, title, fs=fs, color=color, weight="bold")
        txt(ax, x + w / 2, y + h * 0.32, sub, fs=sub_fs, color=INK)
    else:
        txt(ax, x + w / 2, y + h / 2, title, fs=fs, color=color, weight="bold")


def arrow(ax, p1, p2, color=INK, lw=1.9, rad=0.0, ls="-", style="-|>", fs=8.0,
          label="", lx=0.0, ly=0.0, label_color=None):
    ax.add_patch(FancyArrowPatch(p1, p2, arrowstyle=style, mutation_scale=16,
                                 linewidth=lw, color=color, linestyle=ls,
                                 zorder=2, connectionstyle=f"arc3,rad={rad}"))
    if label:
        mx = (p1[0] + p2[0]) / 2 + lx
        my = (p1[1] + p2[1]) / 2 + ly
        txt(ax, mx, my, label, fs=fs, color=label_color or color, bg=True)


def note(ax, x, y, w, h, s, fc=NOTE, ec="#B08A00", fs=8.4, color=INK):
    """便签：浅色底 + 细边，内容短句。"""
    wbox(ax, x, y, w, h, fc=fc, ec=ec, lw=1.3, radius=1.0)
    txt(ax, x + w / 2, y + h / 2, s, fs=fs, color=color)


def title(ax, s, sub=""):
    txt(ax, 50, 95.5, s, fs=17, color=INK, weight="bold", family=HEI, bg=True)
    ax.plot([26, 74], [92.2, 92.6], color=INK, lw=2.0, solid_capstyle="round")
    if sub:
        txt(ax, 50, 89.4, sub, fs=9.2, color=GREY)


def save(fig, name: str, ax=None):
    os.makedirs(OUT_DIR, exist_ok=True)
    if ax is not None:
        fig.canvas.draw()
        r = fig.canvas.get_renderer()
        bad = []
        for t in ax.texts:
            bb = t.get_window_extent(renderer=r).transformed(ax.transData.inverted())
            if bb.x0 < -3 or bb.y0 < -3 or bb.x1 > 103 or bb.y1 > 103:
                bad.append((t.get_text().splitlines()[0][:14],
                            round(bb.x0), round(bb.y0), round(bb.x1), round(bb.y1)))
        if bad:
            print(f"  ! {name}: {len(bad)} 处文字越界 {bad[:4]}")
    path = os.path.join(OUT_DIR, name)
    fig.savefig(path, bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"  ✓ {name}")


# ================================================================ 20 架构图
def draw_architecture_board():
    fig, ax = new_ax(13.6, 9.6)
    title(ax, "ETOS 项目架构（10 个包）", "白板版：实线=调用/数据流，虚线=只订阅；所有包只依赖契约层")

    # ---------------- 第一行：输入 → 编排 → 调度 → 租约/物体世界
    node(ax, 2.5, 77, 14.5, 11.5, "操作者", "一句话指令", color=GREY, fs=9.6)
    txt(ax, 9.75, 74.8, "「把红色箱子\n搬到门口」", fs=8.2, color=GREY)

    node(ax, 21, 77, 23, 11.5, "etos_compiler（Python）",
         "NL → 任务图 DAG\n六道校验（不过就拒绝）", color=BLUE)
    node(ax, 48, 77, 22, 11.5, "etos_scheduler（C++）",
         "合同网拍卖 · 节点分配\n故障重分配（改图/接管）", color=ORANGE)
    node(ax, 74, 77, 23, 11.5, "etos_lease（C++）",
         "租约 + epoch fencing\n6 个入口校验 token", color=PURPLE)

    arrow(ax, (17.2, 82.7), (20.8, 82.7), label="", fs=8)
    txt(ax, 19, 85.2, "指令", fs=8, color=GREY)
    arrow(ax, (44.2, 82.7), (47.8, 82.7), color=BLUE,
          label="srv CompileMission", fs=7.6, lx=0, ly=5.4, label_color=BLUE)
    arrow(ax, (70.2, 82.7), (73.8, 82.7), color=PURPLE,
          label="申请/复核/续租/释放", fs=7.6, lx=0, ly=5.6, label_color=PURPLE)

    # 第二行左：执行器；右边：物体世界 + 观测
    node(ax, 36, 55, 19, 11.5, "etos_executor（C++）",
         "单机 DAG · 重试/补偿\n优先级抢占", color=GREEN)
    arrow(ax, (57, 76.8), (57, 67.2), color=ORANGE,
          label="dispatch_mission", fs=7.5, lx=12.5, ly=0, label_color=ORANGE)

    node(ax, 74, 55, 23, 11.5, "etos_world（C++）",
         "物体权威状态：谁拿着/掉在哪\nTTL 兜底 → 派车接管", color=BLUE)
    arrow(ax, (70.2, 76.8), (80.5, 67.2), color=BLUE, rad=-0.12,
          label="QueryObject", fs=7.6, lx=6.5, ly=1.5, label_color=BLUE)

    # 第三行：三台车的技能节点
    node(ax, 24, 33, 15.5, 10.5, "robot_a", "navigate/detect/\ngrasp/release", color=GREEN, fs=10)
    node(ax, 42, 33, 15.5, 10.5, "robot_b", "navigate/detect/\ngrasp/release", color=GREEN, fs=10)
    node(ax, 60, 33, 15.5, 10.5, "robot_c", "navigate/detect/speak\n（无机械臂）", color=GREY, fs=10)

    arrow(ax, (45.5, 54.8), (45.5, 43.7), color=GREEN,
          label="action execute_skill", fs=7.5, lx=14.5, ly=0, label_color=GREEN)
    arrow(ax, (40.5, 43.6), (36.2, 30.0), color=GREEN, rad=0.15, fs=7.5)
    arrow(ax, (54.5, 43.6), (80.0, 54.8), color=BLUE, rad=-0.22,
          label="Acquire/ReleaseObject\n0Hz→10Hz 位置上报", fs=7.2, lx=2.0, ly=4.5, label_color=BLUE)

    # 第四行：观测 + 可视化
    node(ax, 6, 12, 22, 11.5, "etos_eval（Python）",
         "4 份 JSONL → 指标 → 报告\n（不依赖 ROS 运行）", color=GREY)
    node(ax, 33, 12, 18, 11.5, "etos_viz（Python）",
         "RViz MarkerArray\n只订阅，不控制", color=GREY)
    arrow(ax, (26.5, 32.8), (17.0, 23.8), color=GREY, ls="--", rad=0.1,
          label="events/poses\n/leases/objects", fs=7.2, lx=-4.5, ly=3.0, label_color=GREY)
    arrow(ax, (42.0, 32.8), (42.0, 23.8), color=GREY, ls="--",
          label="heartbeat/objects/markers", fs=7.0, lx=10.5, ly=0, label_color=GREY)

    note(ax, 79.5, 45.5, 17.5, 7.2, "grasp/release 前先申请\n物体持有权（token）",
         fc=NOTE_BLUE, ec=BLUE, fs=7.8, color=BLUE)

    # 便签
    note(ax, 60, 15.5, 17.5, 9.0, "C++ 侧不解析业务 JSON\nparams_json 一路透传",
         fc=NOTE_BLUE, ec=BLUE, fs=8.0)
    note(ax, 79, 15.5, 18.5, 9.0, "可视化只画系统真实状态\n不为了好看造假",
         fc=NOTE_PINK, ec=RED, fs=8.0)
    note(ax, 79.5, 28.5, 17.5, 7.0, "箱子：世界服务是唯一权威\n（不是从事件里猜的）",
         fc=NOTE, ec="#B08A00", fs=7.8)

    # 契约层 + 装配（底部通栏）
    wbox(ax, 2.5, 0.5, 95, 8.2, fc="#F7F9FB", ec=INK, lw=2.2)
    txt(ax, 50, 6.2, "契约层 etos_interfaces：9 条消息 / 10 个服务 / 2 个动作 —— 全项目唯一真相源",
        fs=10.5, weight="bold", family=HEI)
    txt(ax, 50, 3.0, "装配层 etos_bringup：launch · config · rviz      "
                     "硬约束：改契约要评审；6 个服务入口必须带 token",
        fs=8.4, color=GREY)

    # 所有层指向契约层的虚线（示意）
    for x in (12, 32, 58, 85):
        arrow(ax, (x, 11.8), (x, 9.0), color=GREY, ls=":", lw=1.2, style="-")

    save(fig, "20_项目架构_白板风.png", ax)


# ================================================================ 21 整体流程
def draw_flow_board():
    fig, ax = new_ax(13.2, 9.4)
    title(ax, "ETOS 项目整体流程", "一句话 → 编译 → 拍卖 → 租约 → 执行 → 事件 → 报告（失败是正常路径）")

    # 主干（居中偏左）
    cx = 30.0
    node(ax, 12, 76.5, 36, 9.0, "① 一句话输入",
         "「把红色箱子搬到门口」", color=GREY, fs=10.5, fc="#FFFFFF")
    node(ax, 12, 63.5, 36, 9.0, "② 编译成任务图（etos_compiler）",
         "LLM → DAG；六道校验，不过就拒绝", color=BLUE, fs=10)
    node(ax, 12, 50.5, 36, 9.0, "③ 逐节点拍卖（etos_scheduler）",
         "各车报价 → 最低代价中标；无能力的车直接排除", color=ORANGE, fs=10)
    node(ax, 12, 37.5, 36, 9.0, "④ 申请租约（etos_lease）",
         "token 校验 → lease_id + epoch；后续写入被 fencing", color=PURPLE, fs=10)
    node(ax, 12, 24.5, 36, 9.0, "⑤ 执行技能（executor → skill）",
         "锁资源 → 动前复核 → 动作 → 物体持有权", color=GREEN, fs=10)
    node(ax, 12, 11.5, 36, 9.0, "⑥ 事件落盘（etos_eval）",
         "events / poses / leases / objects 四份 JSONL", color=GREY, fs=10)

    for (y1, y2) in ((76.5, 72.5), (63.5, 59.5), (50.5, 46.5),
                     (37.5, 33.5), (24.5, 23.2)):
        arrow(ax, (cx, y1), (cx, y2 + 9.2), lw=1.9)

    # ⑦ 报告（右下）
    node(ax, 58, 11.5, 38, 9.0, "⑦ 指标 → 报告（etos_eval）",
         "成功率 / 重复执行 / 重分配时延 / 排队 → Markdown", color=GREY, fs=10)
    arrow(ax, (48.3, 16.0), (57.6, 16.0), color=GREY, lw=2.0,
          label="", fs=7.5)
    txt(ax, 53, 18.6, "聚合", fs=7.8, color=GREY)

    # 失败回路（右侧红色）
    note(ax, 72, 74, 24.5, 9.5, "① 校验不过：\n带着错误回灌重试 → 还不通过就拒绝\n（绝不降级糊弄）",
         fc=NOTE_PINK, ec=RED, fs=8.0, color=RED)
    arrow(ax, (48.4, 66.5), (71.6, 75.5), color=RED, ls="--", rad=-0.15, lw=1.6)
    arrow(ax, (71.6, 76.5), (48.4, 69.5), color=RED, ls="--", rad=0.12, lw=1.6)

    note(ax, 72, 55, 24.5, 11.5,
         "② 技能失败 / 超时：\n重试 → Saga 补偿（逆序回滚）",
         fc=NOTE_PINK, ec=RED, fs=8.2, color=RED)
    arrow(ax, (48.4, 30.0), (71.6, 58.0), color=RED, ls="--", rad=0.2, lw=1.6)

    note(ax, 72, 41, 24.5, 11.0,
         "③ 机器人失联：\n心跳超时 → 撤销租约 → epoch 变大 → 重拍",
         fc=NOTE_PINK, ec=RED, fs=8.2, color=RED)
    arrow(ax, (48.4, 26.0), (71.6, 44.0), color=RED, ls="--", rad=0.18, lw=1.6)

    note(ax, 72, 24.5, 24.5, 13.5,
         "④ 载货车被干掉：\n物体按「掉落」处理（etos_world）\n→ 查物体 → 派有臂车 re-grasp\n→ object_recovered，任务继续",
         fc=NOTE, ec="#B08A00", fs=7.9, color="#7A5B00")

    # 回环：故障处理后回到 ③ 重拍（虚线箭头指回主干）
    arrow(ax, (71.6, 30.0), (48.4, 54.0), color=RED, ls="--", rad=-0.25, lw=1.6,
          label="重拍", fs=8, lx=-6.0, ly=0, label_color=RED)

    # 底部两条「原则」便签
    note(ax, 7, 1.5, 40, 7.6,
         "任何一关不过 → ABORT，绝不产生物理动作",
         fc=NOTE_BLUE, ec=BLUE, fs=8.6, color=BLUE)
    note(ax, 52, 1.5, 42, 7.6,
         "全程可回放：四份 JSONL → make_gif.py → 动图",
         fc=NOTE_BLUE, ec=GREEN, fs=8.6, color=GREEN)

    save(fig, "21_整体流程_白板风.png", ax)


if __name__ == "__main__":
    print("生成白板手绘风配图...")
    draw_architecture_board()
    draw_flow_board()
    print(f"完成，输出目录: {OUT_DIR}")
