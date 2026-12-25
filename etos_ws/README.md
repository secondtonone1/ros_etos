# etos_ws

ETOS（多机器人任务委派系统）的代码。

设计文档见 [`../博客/`](../博客/)，项目总览见 [`../README.md`](../README.md)。

## 构建

```bash
cd etos_ws
source /opt/ros/humble/setup.bash
colcon build --symlink-install
source install/setup.bash
```

## 测试

```bash
colcon test && colcon test-result
```

90 个用例：`etos_skill` 12 个 gtest（资源管理器并发语义 + 队列行为），
`etos_compiler` 20 个 pytest（校验器 + 模板编译器），`etos_eval` 15 个 pytest（指标口径），
`etos_viz` 12 个 pytest（任务点解析 / 状态着色 / 事件映射）。

## 运行

```bash
ros2 launch etos_bringup mvp0.launch.py            # 单机：技能 + 编译器 + 执行器
ros2 launch etos_bringup m4.launch.py              # 单机 + LLM 编译器
ros2 launch etos_bringup m3.launch.py              # 多机：3 台车 + 租约 + 调度器
ros2 launch etos_bringup m3.launch.py mode:=llm    # 多机 + LLM
ros2 launch etos_bringup viz.launch.py             # RViz 可视化（只订阅，不参与控制）
```

## LLM 配置

```bash
source ~/.etos_llm_env   # 里面是 OPENAI_API_KEY / ETOS_LLM_ENDPOINT / ETOS_LLM_MODEL
```

端点与模型默认在 `etos_bringup/config/llm.yaml`（公司网关）；单独 `ros2 run` 时用环境变量 `ETOS_LLM_ENDPOINT` / `ETOS_LLM_MODEL` 兜底。
没设密钥会自动降级到 `template` 模式。

## 物体世界模型

物体（箱子）是有位置的全局资源，必须**显式声明**：

```python
parameters=[{"initial_objects": "box:red:table,box:blue:table"}]   # 物体:初始点位
```

没声明的物体，`grasp` 申请持有权会得到 `unknown_object` 并拒绝执行
（这是刻意的：不允许抓一个世界模型里不存在的物体）。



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

## 脚本

```bash
bash scripts/demo.sh            # 五幕演示（VIZ=1 带 RViz；AUTO=1 自动跑）
bash scripts/preflight.sh       # 上台前自检
bash scripts/verify.sh          # 自助验证
bash scripts/run_mvp0.sh        # 基线 + 拒绝反例
bash scripts/run_m2.sh          # 资源锁 + 抢占 + 排队指标
bash scripts/run_m3.sh          # 多机拍卖 + 故障重分配
bash scripts/run_m4.sh          # LLM 编译器（需 export OPENAI_API_KEY）
bash scripts/run_m5.sh          # 录事件 + 出报告
bash scripts/demo_story.sh              # 三幕编排演出（上台版）
bash scripts/regression.sh      # 多轮回归（ROUNDS=N）
bash scripts/stress.sh          # N 轮压测（ROUNDS=N）+ 池化聚合报告
python3 scripts/stress_report.py --runs-dir /tmp/etos_stress   # 单独重算报告
python3 scripts/check_parallel.py     # 检查并列任务是否被过度串行化
python3 scripts/check_parallel.py --single   # 单机口径（应串行）
python3 scripts/check_box_marker.py --seconds 30   # 验证 RViz 里物体方块是红的、会跟随
bash scripts/test_lease_check.sh    # 执行前复核：伪造/失效租约必须被拒
bash scripts/test_validate.sh       # ValidateLease 四种返回
bash scripts/test_reliability.sh
bash scripts/test_carrier_failover.sh   # 承接车故障四场景（none/pre/post/mid）
python3 scripts/check_parallel.py      # 检查并列任务是否被过度串行化    # 取消透传 / 幂等 / 续租 / 排队事件
```

## 包说明

| 包 | 语言 | 职责 |
|---|---|---|
| `etos_interfaces` | — | 契约层，唯一真相源 |
| `etos_compiler` | Python | 自然语言 → 任务图 + 六道校验 |
| `etos_skill` | C++ | 技能骨架、资源锁、报价、幂等、取消透传 |
| `etos_executor` | C++ | 单机 DAG 执行、重试、补偿、抢占 |
| `etos_scheduler` | C++ | 合同网拍卖、并行 DAG、故障重分配 |
| `etos_lease` | C++ | 租约、epoch 发号、心跳判死、续租 |
| `etos_eval` | Python | 事件流 → 指标 → Markdown 报告 |
| `etos_viz` | Python | RViz MarkerArray 可视化 |
| `etos_bringup` | — | launch / config / rviz |
