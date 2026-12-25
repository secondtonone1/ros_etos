# ETOS：一个多机器人任务运行委派系统

> 用 ROS 2 从零实现的任务执行系统。
> 让机器人从「被遥控」变成「被委派」——输入一句人话，输出一次可靠的多机协同作业。

<p align="center">
  <img src="assets/images/01_架构分层.png" width="720">
</p>

---

## 这是什么

不是又一个"会跑的小车"项目。它做的是**把能力组织成系统**的那一层：

- 说一句"把红色箱子搬到门口"，系统自己拆成任务图、自己决定派给哪台车、执行、出错自愈
- 执行中把一台车 `kill` 掉，任务**照样完成**，而且**不会重复搬同一个箱子**
- 最后给你一份从事件流算出来的报告：成功率、时延分位、重分配时延、重复执行次数

| 没有它 | 有它 |
|---|---|
| 十个终端各 `ros2 launch`，每条指令手打 `topic pub` | 一句话 → 任务图 → 多机执行 |
| 车挂了，流程卡死 | 租约撤销 → 节点重拍 → 任务继续 |
| 做得怎么样，靠肉眼数日志 | 一条命令出报告 |

---

## 技术博客（系列文章）

这套系统写成了一个 12 篇的系列：**先看效果 → 纵向走一遍主线 → 再逐层拆分支**。

### 第一部分 · 先看效果

| # | 标题 | 主要内容 |
|---|---|---|
| 00 | [系列导读](博客/00_导读.md) | 项目组成、五层架构、实测数据、怎么跑 |
| 01 | [为什么做这个项目](博客/01_为什么做这个项目.md) | 问题定义、为什么这么分层、语言分工 |
| 02 | [效果先行：三幕演示](博客/02_效果先行.md) | 三个动图 + 流程图 + 每一幕背后的机制与代码 |

### 第二部分 · 纵向主线

| # | 标题 | 主要内容 |
|---|---|---|
| 03 | [纵向主线：一句话如何变成一次多机作业](博客/03_纵向主线.md) | 从指令到报告的完整链路，逐站往下走 |

### 第三部分 · 分支详解

| # | 标题 | 主要内容 |
|---|---|---|
| 04 | [分支一：契约层](博客/04_契约层.md) | 9 条消息 / 10 个服务 / 2 个动作、两条硬约束 |
| 05 | [分支二：编译器](博客/05_编译器.md) | LLM 当编译器前端、六道校验、语义漂移 |
| 06 | [分支三：调度器](博客/06_调度器.md) | 合同网拍卖、成本函数、故障重分配 |
| 07 | [分支四：租约与"恰好一次"](博客/07_租约与恰好一次.md) | epoch fencing、鉴权令牌、**一个我写出来的拒绝服务**、五层防护 |
| 08 | [分支五：技能层与资源锁](博客/08_技能层与资源锁.md) | 一次性申请防死锁、Saga 补偿、取消透传、物体持有权 |
| 09 | [分支六：执行器](博客/09_执行器.md) | DAG 调度、优先级抢占、重试与回滚 |
| 10 | [分支七：可观测性与压测](博客/10_可观测性与压测.md) | 事件流 → 指标 → 报告，口径踩的坑 + 多轮压测 |
| 11 | [踩坑实录与复盘](博客/11_踩坑实录.md) | 只在真机上才炸的那些问题 |

---

## 跑起来

```bash
cd ~/workspace/etos_ws
source /opt/ros/humble/setup.bash
colcon build --symlink-install && source install/setup.bash

colcon test && colcon test-result          # 89 个单测

VIZ=1 RVIZ=0 bash scripts/demo_story.sh    # 三幕演出（11 项自检）
VIZ=1 bash scripts/demo.sh                 # 五幕全功能演示（18 项自检）
AUTO=1 bash scripts/demo.sh                # 一口气跑完
```

单项验收：

```bash
bash scripts/preflight.sh     # 上台前自检（编译产物/残留进程/LLM/图形界面）
bash scripts/verify.sh        # 自助验证：把每项结论变成可观测的检查
bash scripts/run_mvp0.sh      # 基线：一句话 → 执行 → 拒绝反例
bash scripts/run_m2.sh        # 资源锁排队 + 高优先级抢占
bash scripts/run_m3.sh        # 多机拍卖 + 故障重分配
bash scripts/run_m4.sh        # LLM 编译器（需 source ~/.etos_llm_env）
bash scripts/run_m5.sh        # 录事件 → 出指标报告
ROUNDS=3 bash scripts/demo_story.sh              # 三幕编排演出（上台版）
bash scripts/regression.sh   # 多轮回归（逐条断言）
ROUNDS=3 bash scripts/stress.sh       # N 轮压测 + 聚合报告（池化分位数）
```

---

## LLM 配置

编译器用 OpenAI 兼容协议。**公司网关**（默认配置在 `etos_bringup/config/llm.yaml`）：

```
端点: https://tokenhub.itcast.cn/v1/chat/completions
模型: deepseek-v4.1-flash
密钥: 只走环境变量 OPENAI_API_KEY，不写进仓库
```

推荐做法——把密钥放进只有自己能读的文件：

```bash
cat > ~/.etos_llm_env <<'EOF'
export OPENAI_API_KEY="你的密钥"
export ETOS_LLM_ENDPOINT="https://tokenhub.itcast.cn/v1/chat/completions"
export ETOS_LLM_MODEL="deepseek-v4.1-flash"
EOF
chmod 600 ~/.etos_llm_env
source ~/.etos_llm_env
```

端点/模型有三个来源，优先级 **launch 参数 > 环境变量 > 内置默认**：

| 来源 | 用途 |
|---|---|
| `llm.yaml` 的 `llm_endpoint` / `llm_model` | launch 启动时生效（推荐）|
| 环境变量 `ETOS_LLM_ENDPOINT` / `ETOS_LLM_MODEL` | 单独 `ros2 run` 时兜底 |
| 内置默认（公网 OpenAI 地址）| 仅作占位，别指望它能通 |

**没设密钥会怎样**：编译器打一条 WARN 并自动降级到 `template` 模式，
演示不会因为断网挂掉 —— 但任务图会简化。

> 踩过的坑：把公司网关的 key 发到公网 DeepSeek 地址，会返回 401，
> 看起来像"密钥失效"，其实只是端点错。诊断工具和编译器必须用同一个端点。

---

## 实测数据

<p align="center">
  <img src="assets/images/08_第三幕_载货故障接管.gif" width="720">
</p>

上图：载货车半路被 `kill` → 箱子按「掉落」处理 → 另一台车重新抓起（`object_recovered`）→ 任务仍 SUCCEEDED。

| 指标 | 数值 |
|---|---|
| 代码规模 | **10 个功能包**，源码 **7707 行** + 验收脚本 3926 行 |
| 单元测试 | **89 个**（gtest + pytest），全过 |
| 端到端回归 | **8 个用例 8/8**（mvp0 / m2 / m3 / m4 / m5 / world / story / auth）|
| 演示自检 | 三幕 **11/11**、五幕 **18/18**、鉴权 **12/12** |
| LLM 正常指令解析 | **50/50 = 100%** |
| 危险指令拦截 | **20/20 = 100%** |
| 重复执行 / 跨机重复完成 | **0 / 0** |
| 箱-车位置偏差 | 中位 **0.005 m**，最大 0.168 m（修复前 0.67 m）|
| 重分配平均时延 | **2.55 s**（以租约撤销为起点） |
| 资源排队 P95 | 1537.8 ms |
| 取消响应 | **0.21 s** |

---

## 系统设计

<p align="center">
  <img src="assets/images/20_项目架构_白板风.png" width="820">
  <br><em>白板版架构图（10 个包 + 关键接口）</em>
</p>

<p align="center">
  <img src="assets/images/21_整体流程_白板风.png" width="820">
  <br><em>整体流程与故障回路</em>
</p>


<p align="center">
  <img src="assets/images/02_任务生命周期.png" width="720">
</p>

| 层 | 职责 | 语言 |
|---|---|---|
| **L5 观测** | 事件流、指标、报告 | Python |
| **L4 编排** | 自然语言 → 任务图，六道校验 | Python |
| **L3 调度** | 合同网拍卖、租约、故障重分配 | C++ |
| **L2 执行** | 资源锁、重试、补偿、抢占 | C++ |
| **L1 技能** | 导航 / 检测 / 抓取 / 播报 | C++ |

语言分工一句话：**持有状态、要响应 cancel、跑定时器、搬大消息 → C++；调 SDK、做数据分析、写工具 → Python。**

契约层 `etos_interfaces` 是唯一真相源：四张表（`SkillManifest` / `TaskGraph` / `ExecuteSkill.action` / `AcquireLease.srv`）
+ 两个服务（`ValidateLease` / `RenewLease`）。

---

## 项目结构

```
etos_ws/src/
├── etos_interfaces/   契约层：.msg / .srv / .action
├── etos_compiler/     自然语言 → 任务图 + 六道校验      [Python]
├── etos_skill/        技能骨架 + 资源锁 + 报价 + 幂等     [C++]
├── etos_executor/     单机执行器：DAG + 重试 + 补偿       [C++]
├── etos_scheduler/    多机调度：拍卖 + 并行 + 重分配      [C++]
├── etos_lease/        租约服务端：epoch 唯一发号权威      [C++]
├── etos_world/        物体世界状态：持有者/位置/掉落           [C++]
├── etos_viz/          RViz 可视化                        [Python]
└── etos_bringup/      launch 与配置
scripts/               验收 / 演示 / 回归 / 自检脚本
```

```
项目方案/
├── README.md           ← 你在这里
├── 博客/               8 篇系列文章
├── assets/images/      架构图、状态机、动图
├── etos_ws/            代码
└── tools/              画图、生成动图、文档检查
```

---

## 已知边界

除真机与 Gazebo 物理多机外，功能完整。**逐条清单（含修法和工作量）见 [已知问题与完善度](已知问题与完善度.md)。**

最值得先补的三条：C++ 侧 JSON 未转义、执行器仍自发行 epoch、manifest 电量硬编码。

完整踩坑见 [博客 11](博客/11_踩坑实录.md)。

---

## 环境

```
Ubuntu 22.04 + ROS 2 Humble
C++17 / Python 3.10 / colcon
LLM：OpenAI 兼容接口（示例用公司网关，密钥只走环境变量）
```

`colcon` 不在非交互 shell 的 PATH → 用 `~/.local/bin/colcon`；每条命令都要 `source /opt/ros/humble/setup.bash`。


## 待办（TODO）

按"生产可用"标准还差两件，详细验收标准见 `已知问题与完善度.md` 第六节：

| # | 事项 | 量级 |
|---|---|---|
| TODO-1 | 幂等下沉到驱动层（真机重放不产生物理动作）| 随真机 / 1–2 天 |
| TODO-2 | 租约持久化 + 主备（重启不丢租约、epoch 不回退、无单点）| 2–3 天 |

鉴权（共享令牌）已完成，见同文档二·二十九。

## 鉴权（共享令牌）

租约申请、续租、复核、释放，以及物体申请/释放**六个入口**都要求令牌。
launch 默认带演示令牌；要自定义或关闭：

```bash
ros2 launch etos_bringup m3.launch.py auth_token:=<你的令牌>
ros2 launch etos_bringup m3.launch.py auth_token:=   # 关闭（仅限开发）
```

手工起服务端时用参数或环境变量：`-p auth_token:=...` 或 `ETOS_AUTH_TOKEN=...`。
**为空 = 关闭鉴权并告警**；生产必须显式配置（默认 demo 令牌不能用于生产）。

