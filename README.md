# ETOS：多机器人任务委派系统

> **Multi-Robot Task Delegation System** · 基于 **ROS 2 Humble** 从零实现。
> 让机器人从「被遥控」变成「被委派」——**输入一句人话，输出一次可靠的多机协同作业**。
>
> **为什么是「委派」而不是「遥控」**：遥控是「你按一下、它动一下」；
> 委派是「你说要什么，它自己决定谁去做、怎么做、出问题怎么办」——这个项目做的就是后半句那一层。

<p align="center">
  <img src="assets/images/20_项目架构_白板风.png" width="820">
  <br><em>项目架构（白板版）：10 个包、调用关系与关键接口</em>
</p>

---

## 30 秒了解

| | |
|---|---|
| **一句话 → 任务图** | 「把红色箱子搬到门口」→ 编译器拆成 6 节点 DAG，六道校验挡住不合理计划 |
| **多机自己分工** | 合同网拍卖：各车按"距离 + 负载 + 电量"报价，最低代价中标；没机械臂的车直接排除 |
| **挂了也能做完** | 载货车半路被 `kill`：撤销租约 → 箱子按「掉落」处理 → 另一台车重新抓起 → 任务仍成功，且**不重复搬同一个箱子** |
| **结果可量化** | 全过程落 4 份 JSONL（事件/位姿/租约/物体），一条命令出报告：成功率、时延分位、重分配时延、重复执行次数 |

<table>
<tr>
<td width="50%"><img src="assets/images/06_第一幕_搬运并返回出发点.gif"><br><em>第一幕：无臂车黄闪被排除 → 搬运 → 回出发点</em></td>
<td width="50%"><img src="assets/images/08_第三幕_载货故障接管.gif"><br><em>第三幕：载货车被 kill → 另一台车接管</em></td>
</tr>
</table>

---

## 快速开始

```bash
# 1) 构建（Ubuntu 22.04 + ROS 2 Humble）
cd ~/workspace/etos_ws
source /opt/ros/humble/setup.bash
colcon build --symlink-install && source install/setup.bash

# 2) 单元测试（89 个：gtest + pytest）
colcon test && colcon test-result | tail -1

# 3) 跑三幕演出（约 2 分钟，带 11 项自检；有桌面就把 RVIZ 也打开）
VIZ=1 RVIZ=0 bash scripts/demo_story.sh
```

预期输出结尾：`自检：通过 11 项 / 失败 0 项`。

> 脚本**自带环境**（不需要你手动 `source`），也自带清理（残留进程会让"节点起了却互相看不见"）。
> 没配 LLM 密钥也能跑：编译器会 WARN 并降级为 `template` 模式。

---

## 它能做什么

- **自然语言 → 任务图**：LLM 只当"编译器前端"，产物必须过六道静态校验（JSON 合法性、技能存在性、参数 schema、语义域、前置条件链、指令一致性），不过就**拒绝执行**，绝不降级糊弄。
- **多机分工**：逐节点拍卖 + 亲和绑定（搬运链固定在同台车），支持优先级抢占。
- **"恰好一次"四层防护**：租约（谁有权执行）→ epoch fencing（旧主人回来也写不进去）→ 执行前复核 → 指令幂等。
- **故障自愈**：技能超时重试、Saga 补偿逆序回滚、机器人失联重拍、**载货失联重规划接管**。
- **物体世界状态**：箱子"谁拿着、掉在哪"由 `etos_world` 权威维护（10Hz 上报 + TTL 兜底），可视化只订阅、不猜。
- **全程可观测**：事件流 → 指标 → Markdown 报告；数据可回放成动图（本 README 的动图就是这么来的）。

---

## 系统架构

<p align="center">
  <img src="assets/images/21_整体流程_白板风.png" width="820">
  <br><em>整体流程：主干七站 + 故障回路（校验不过 / 技能失败 / 失联重拍 / 载货接管）</em>
</p>

| 层 | 包 | 职责 | 语言 |
|---|---|---|---|
| **L5 观测** | `etos_eval` | 4 份 JSONL → 指标 → 报告 | Python |
| **L5 可视化** | `etos_viz` | RViz MarkerArray（只订阅，不控制）| Python |
| **L4 编排** | `etos_compiler` | 自然语言 → 任务图 + 六道校验 | Python |
| **L3 调度** | `etos_scheduler` / `etos_lease` | 合同网拍卖、租约 / epoch、故障重分配 | C++ |
| **L2 执行** | `etos_executor` | 单机 DAG、重试、补偿、优先级抢占 | C++ |
| **L1 技能** | `etos_skill` | 技能骨架、资源锁、报价、幂等、取消透传 | C++ |
| **旁路·物体** | `etos_world` | 箱子权威状态：持有者 / 位置 / 掉落（TTL）| C++ |
| **契约** | `etos_interfaces` | 9 条消息 / 10 个服务 / 2 个动作 —— 全项目唯一真相源 | — |
| **装配** | `etos_bringup` | launch / 配置 / rviz | — |

**两条硬约束**：

1. **C++ 侧完全不解析业务 JSON**，`params_json` 一路透传（解析只发生在 Python 侧）。
2. **鉴权**：租约申请 / 续租 / 复核 / 释放 + 物体申请 / 释放，**六个入口都要 token**。

语言分工一句话：**持有状态、要响应 cancel、跑定时器、搬大消息 → C++；调 SDK、做数据分析、写工具 → Python。**

---

## 演示与验收

| 命令 | 内容 |
|---|---|
| `VIZ=1 RVIZ=1 bash scripts/demo_story.sh` | **三幕演出**（搬运往返 / 三车并行巡检 / 载货故障接管），11 项自检 |
| `AUTO=1 VIZ=1 bash scripts/demo.sh` | **五幕全功能演示**（含指标报告），18 项自检 |
| `bash scripts/preflight.sh` | 上台前自检（构建产物 / 残留进程 / LLM / 图形界面）|
| `bash scripts/verify.sh [--quick]` | 自助验证：把每项结论变成可观测检查 |
| `bash scripts/regression.sh` | 多轮回归（8 个用例，逐条断言）|
| `ROUNDS=5 bash scripts/stress.sh` | N 轮压测 + 聚合报告（池化分位数）|

单项用例：`run_mvp0.sh`（基线）、`run_m2.sh`（资源排队 + 抢占）、`run_m3.sh`（多机拍卖 + 故障重分配）、
`run_m4.sh`（LLM 编译器，需密钥）、`run_m5.sh`（事件 → 指标报告）；
安全与专项：`test_auth.sh`、`test_object_world.sh`、`test_carrier_failover.sh`、`test_fail_closed.sh`、`test_renew.sh`。

---

## 实测数据

| 指标 | 数值 |
|---|---|
| 代码规模 | **10 个功能包**，源码 **7707 行** + 验收脚本 3926 行 |
| 单元测试 | **89 个**（gtest + pytest），`colcon test` 全过 |
| 端到端回归 | **8 个用例 8/8**（mvp0 / m2 / m3 / m4 / m5 / world / story / auth）|
| 演示自检 | 三幕 **11/11**、五幕 **18/18**、鉴权 **12/12** |
| LLM 正常指令解析 / 危险指令拦截 | **50/50 = 100%** / **20/20 = 100%** |
| 重复执行 / 跨机重复完成 | **0 / 0** |
| 资源排队（m2 确定性注入）| 抓取等底盘 **7.9–8.5 s** |
| 箱-车位置偏差 | 中位 **0.005 m**，最大 0.168 m（修复前 0.67 m）|
| 重分配时延 / 取消响应 *（早期一轮）* | **2.55 s** / **0.21 s**（排队 P95 1537.8 ms）|

> 早期那一轮与最近一轮之间改过采样频率（位姿 5Hz → 10Hz）与位置推送时机，两组数字不要直接混用。
> 逐条证据与踩坑过程见 [已知问题与完善度.md](已知问题与完善度.md)。

---

## 项目结构

```
ros_etos/
├── etos_ws/
│   ├── src/
│   │   ├── etos_interfaces/   契约层：9 msg / 10 srv / 2 action
│   │   ├── etos_compiler/     自然语言 → 任务图 + 六道校验          [Python]
│   │   ├── etos_scheduler/    多机调度：拍卖 + 并行 + 重分配         [C++]
│   │   ├── etos_lease/        租约服务端：epoch 权威 + 鉴权          [C++]
│   │   ├── etos_world/        物体世界状态：谁拿着 / 掉在哪          [C++]
│   │   ├── etos_executor/     单机执行器：DAG + 重试 + 补偿          [C++]
│   │   ├── etos_skill/        技能骨架 + 资源锁 + 报价 + 幂等        [C++]
│   │   ├── etos_eval/         事件流 → 指标 → 报告                  [Python]
│   │   ├── etos_viz/          RViz 可视化（只订阅）                 [Python]
│   │   └── etos_bringup/      launch / 配置 / rviz
│   └── scripts/               演示 / 验收 / 回归 / 压测 / 公共库
├── 博客/                      12 篇系列文章（看效果 → 走主线 → 拆分支）
├── assets/images/             架构图、状态机、流程图、动图
├── tools/                     画图（含白板手绘）、JSONL → 动图、文档检查
├── 已知问题与完善度.md          逐条问题清单：现象 / 根因 / 修法 / 验证
└── README.md                  ← 你在这里
```

---

## 环境与依赖

```
Ubuntu 22.04 + ROS 2 Humble
C++17 / Python 3.10 / colcon
LLM：任何 OpenAI 兼容接口（示例用公司网关，密钥只走环境变量）
Python 依赖：rclpy、matplotlib（画图）、Pillow（生成 GIF）
```

三个小坑：

1. `colcon` 不在非交互 shell 的 PATH → 用 `~/.local/bin/colcon`；
2. 每条命令都要先 `source /opt/ros/humble/setup.bash`；
3. **换行必须是 LF**：本项目在 Windows 编辑、在 Ubuntu 运行，仓库根目录的
   `.gitattributes` 已声明 `* text=auto eol=lf`（脚本带 CRLF 拷到 Linux 会报
   `bad interpreter: /bin/bash^M`）。

---

## LLM 配置（可选）

编译器用 OpenAI 兼容协议，默认端点写在 `etos_ws/src/etos_bringup/config/llm.yaml`。
密钥**只走环境变量**，不进仓库：

```bash
cat > ~/.etos_llm_env <<'EOF'
export OPENAI_API_KEY="你的密钥"
export ETOS_LLM_ENDPOINT="https://your-gateway/v1/chat/completions"
export ETOS_LLM_MODEL="deepseek-v4.1-flash"
EOF
chmod 600 ~/.etos_llm_env && source ~/.etos_llm_env
```

端点/模型优先级：**非空的 launch/ros 参数 > 环境变量 > 内置默认**；`config/llm.yaml` 里端点是空的（公开仓库不携带内网地址）。
没设密钥时编译器 WARN 并降级 `template` 模式，演示不会因为断网挂掉（但任务图会简化）。

> 踩过的坑：把网关的 key 发到公网 OpenAI 地址会返回 401，看起来像"密钥失效"，其实是端点错——
> 诊断工具和编译器必须用同一个端点。

---

## 鉴权（共享令牌）

六个入口（租约申请/续租/复核/释放 + 物体申请/释放）都要求令牌。launch 默认带演示令牌：

```bash
ros2 launch etos_bringup m3.launch.py auth_token:=<你的令牌>   # 自定义
ros2 launch etos_bringup m3.launch.py auth_token:=            # 关闭（仅限开发，会告警）
```

手工起服务端用参数或环境变量：`-p auth_token:=...` / `ETOS_AUTH_TOKEN=...`。
**为空 = 关闭鉴权并告警**；生产必须显式配置（默认演示令牌不能用于生产）。

---

## 安全说明（重要）

这个仓库是**公开**的，因此里面**不放任何真实凭据**。已经做到的：

| 项 | 做法 |
|---|---|
| LLM 密钥 | 只走环境变量 `OPENAI_API_KEY`（`~/.etos_llm_env`，权限 600），不进仓库 |
| 网关地址 | `config/llm.yaml` 的 `llm_endpoint` **留空**；解析顺序 = 非空 ros 参数 > `ETOS_LLM_ENDPOINT` > 内置默认 |
| VM 连接 | `tools/vm.py` 从环境变量或**未跟踪**的 `tools/.vm_env` 读取（见 `tools/.vm_env.example`）|
| SSH 私钥 | 只在 `~/.ssh`，仓库里只有 `config` 里的一行路径 |

仍然需要你注意的两点：

1. **演示令牌 `etos-demo-token-2026`** 是刻意公开的默认值（写在 launch 里，方便一条命令跑演示）。
   它**不能用于生产**：拿到它就能调你的租约/物体服务。生产部署请显式传
   `auth_token:=<你自己的令牌>` 或设 `ETOS_AUTH_TOKEN`；服务端检测到仍在用演示令牌时会打 WARN。
2. **换行必须 LF**（`.gitattributes` 已声明），否则 Windows 上编辑过的脚本拷到 Linux 会报
   `bad interpreter: /bin/bash^M`。

自查方法（万一以后怀疑泄漏）：

```bash
# ① 仓库里有没有像密钥的字符串（含历史）
git log -p --all | grep -nE "sk-[A-Za-z0-9]{16,}|tk-[A-Za-z0-9]{16,}|BEGIN [A-Z ]*PRIVATE KEY"
# ② 用你本机真实密钥值反查整个仓库（把 <KEY> 换成真值，别把结果贴到网上）
grep -rF "<KEY>" . || echo "未命中"
```

> 若真发生过泄漏：**先轮换密钥**（让泄漏值作废），再清理历史
> （`git filter-repo` / BFG），最后强制推送并通知协作者重新克隆。

---

## 已知边界与待办

功能上除"真机 / Gazebo 物理多机"外是完整的；按"生产可用"标准还差两件：

| # | 事项 | 量级 |
|---|---|---|
| TODO-1 | 幂等下沉到驱动层（真机重放不产生物理动作）| 随真机 / 1–2 天 |
| TODO-2 | 租约持久化 + 主备（重启不丢租约、epoch 不回退、无单点）| 2–3 天 |

可选小项：mTLS / 令牌轮换（生产必须）、`etos_world` gtest 级单测。
逐条验收标准见 [已知问题与完善度.md](已知问题与完善度.md) 第六节。

---

## 文档地图

- **先看效果**：[02 三幕演示](博客/02_效果先行.md)（三个动图 + 真实报价单 + 故障时间线 + 代码）
- **走一遍主线**：[03 纵向主线](博客/03_纵向主线.md)（从一句话到报告，逐站往下走）
- **逐层拆分支**：[04 契约层](博客/04_契约层.md)、[05 编译器](博客/05_编译器.md)、[06 调度器](博客/06_调度器.md)、
  [07 租约与恰好一次](博客/07_租约与恰好一次.md)、[08 技能层与资源锁](博客/08_技能层与资源锁.md)、
  [09 执行器](博客/09_执行器.md)、[10 可观测性与压测](博客/10_可观测性与压测.md)
- **踩坑与复盘**：[11 踩坑实录](博客/11_踩坑实录.md)（只在真机上才炸的那类问题）
- **全部问题清单**：[已知问题与完善度.md](已知问题与完善度.md)（含代码精简与故障修复记录）

> 本项目坚持一条原则：**结论必须有可复现的证据**（落盘 JSONL / 断言输出），
> 拒绝"看起来成功了"。图也是可复现的：示意图由 `tools/make_diagrams.py` 与
> `tools/make_handdrawn.py` 生成，动图由 `tools/make_gif.py` 从真实 JSONL 回放。
