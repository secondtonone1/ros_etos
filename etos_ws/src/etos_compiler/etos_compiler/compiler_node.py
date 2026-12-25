"""自然语言 -> 任务图 编译器节点。

两种模式：
  template  —— 规则匹配，完全离线、确定性输出。答辩兜底必须用它。
  llm       —— 调 OpenAI 兼容接口，JSON 约束解码；失败时自动回退 template。

无论哪种模式，产物都必须过 GraphValidator 才能下发。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any, Dict, List, Optional

import rclpy
from rclpy.node import Node

from etos_interfaces.msg import TaskGraph, TaskNode
from etos_interfaces.srv import CompileMission

from etos_compiler.validator import (
    PLACE_ALIASES,
    PLACE_RE,
    GraphValidator,
    assign_affinity,
    check_instruction_consistency,
    load_capabilities,
    load_schemas,
)
from etos_compiler.llm_client import chat_completion
from etos_compiler.prompts import build_llm_prompts

COLOR_MAP = {
    "红色": "red",
    "红": "red",
    "绿色": "green",
    "绿": "green",
    "蓝色": "blue",
    "蓝": "blue",
}


GRASP_WORDS = ("抓", "拿", "搬", "捡", "取")
SPEAK_WORDS = ("说", "播报", "告诉", "报告", "汇报")
PATROL_WORDS = ("巡检", "巡逻", "巡视")
# "从门口搬回桌子"：源点位显式说出来时优先用它，否则沿用 table
# 非贪婪 + 动词前瞻：从"门口搬回桌子"里只能抓到"门口"，
# 早先用贪婪匹配把"门口搬回桌子"整段当成点位名（实测踩过）。
FROM_RE = re.compile(
    r"从([^\s，。、,;]+?)(?:搬到|搬回|放回|放到|送到|送回|运到|运回|拿到|抓|搬|放|送|运|拿|去|$)"
)
# 搬运完"回到出发点"：作为链尾节点，自动跟随搬运组（同一台车）
RETURN_WORDS = ("回到出发点", "返回出发点", "回到起点", "返回起点",
                "回出发点", "回家", "回起点")

def _node(idx: int, skill: str, params: Dict[str, Any], deps: List[str]) -> Dict[str, Any]:
    return {
        "node_id": f"n{idx}",
        "skill_name": skill,
        "params": params,
        "depends_on": list(deps),
        "priority": 100,
        "deadline_sec": 0.0,
    }


def template_compile(instruction: str, multi_robot: bool = False) -> Optional[Dict[str, Any]]:
    """规则编译器。返回 None 表示"没听懂"，此时必须拒绝，而不是瞎猜。"""
    text = instruction.strip()
    if not text:
        return None

    nodes: List[Dict[str, Any]] = []
    last: List[str] = []

    # 巡检：串行跑 3 个点
    if any(w in text for w in PATROL_WORDS):
        chain: List[str] = []
        for i, room in enumerate(("room_a", "room_b", "room_c"), start=1):
            # 多机模式：三个点互不依赖，会被并行分给不同机器人
            # 单机模式：必须串行，否则三台相同资源会互相排队（校验器也会拦）
            deps = [] if multi_robot else list(chain)
            nodes.append(_node(i, "navigate_to", {"pose_id": room, "speed": 0.2}, deps))
            chain = [f"n{i}"]
        nodes.append(
            _node(len(nodes) + 1, "speak", {"text": "巡检完成"}, [f"n{i}" for i in range(1, 4)])
        )
        return {"nodes": nodes, "mode": "template"}

    color_match = re.search(r"(红色|绿色|蓝色|红|绿|蓝)", text)
    color = COLOR_MAP[color_match.group(1)] if color_match else None
    place_match = PLACE_RE.search(text)
    place = place_match.group(1) if place_match else None
    if place is not None:
        place = PLACE_ALIASES.get(place, place)
    # 提到"放到/搬到 X"且带物体名词时，隐含了抓取
    want_grasp = any(w in text for w in GRASP_WORDS) or (
        place is not None and (color is not None or "箱子" in text or "方块" in text)
    )
    want_speak = any(w in text for w in SPEAK_WORDS)

    # 源点位：先说"从 X"就用 X（第三幕箱子已经在门口），否则沿用 table。
    source_pose = "table"
    from_match = FROM_RE.search(text)
    if from_match:
        source_pose = PLACE_ALIASES.get(from_match.group(1), from_match.group(1))

    if color or "找" in text or "检测" in text or "搜索" in text:
        # 先去物体所在处再检测：否则图里就是「站在原地凭空抓」。
        nodes.append(_node(len(nodes) + 1, "navigate_to",
                           {"pose_id": source_pose, "speed": 0.2}, last))
        last = [nodes[-1]["node_id"]]
        nodes.append(_node(len(nodes) + 1, "detect", {"target_color": color or "red"}, last))
        last = [nodes[-1]["node_id"]]

    if want_grasp:
        nodes.append(_node(len(nodes) + 1, "grasp", {"object": color or "box"}, last))
        last = [nodes[-1]["node_id"]]

    if place:
        nodes.append(_node(len(nodes) + 1, "navigate_to", {"pose_id": place, "speed": 0.2}, last))
        last = [nodes[-1]["node_id"]]
        if want_grasp:
            nodes.append(_node(len(nodes) + 1, "release", {}, last))
            last = [nodes[-1]["node_id"]]

    if want_speak:
        nodes.append(_node(len(nodes) + 1, "speak", {"text": text}, last))

    # 收尾：搬完回到出发点。接在链尾 -> 与搬运组同一条 depends_on 链，
    # 会被 assign_affinity 绑给同一台车（不是随便哪台车"回家"）。
    if nodes and any(w in text for w in RETURN_WORDS):
        nodes.append(_node(len(nodes) + 1, "navigate_to",
                           {"pose_id": "home", "speed": 0.2}, last))

    # 什么都没听懂 -> 拒绝，绝不生成"看起来像任务"的空计划
    if not nodes:
        return None
    return {"nodes": nodes, "mode": "template"}


class CompilerNode(Node):
    def __init__(self) -> None:
        super().__init__("etos_compiler")

        self.robot_id = self.declare_parameter("robot_id", "robot_a").value
        self.mode = self.declare_parameter("mode", "template").value
        self.schema_dir = self.declare_parameter("schemas_dir", "").value
        self.config_path = self.declare_parameter("capabilities_path", "").value
        # 端点/模型的取值优先级：launch 参数（llm.yaml）> 环境变量 > 默认值。
        # 加环境变量这一层是因为单独 `ros2 run etos_compiler compiler_node`
        # 不会加载 llm.yaml，会静默退回公网默认地址 —— 表现为"密钥无效(401)"，
        # 实际是端点错了。让环境变量兜底，少一个坑。
        # 端点解析：非空的 ros 参数 > 环境变量 > 内置默认。
        # 配置里默认留空，是为了让公开仓库不携带任何内网地址；
        # 本机真实端点写在 ~/.etos_llm_env（ETOS_LLM_ENDPOINT）。
        self.llm_endpoint = (
            self.declare_parameter("llm_endpoint", "").value
            or os.environ.get("ETOS_LLM_ENDPOINT")
            or "https://api.openai.com/v1/chat/completions"
        )
        self.llm_model = self.declare_parameter(
            "llm_model", os.environ.get("ETOS_LLM_MODEL", "gpt-4o-mini")
        ).value
        self.max_repair = self.declare_parameter("max_repair_rounds", 2).value
        self.max_tokens = self.declare_parameter("max_tokens", 512).value
        self.llm_timeout = self.declare_parameter("llm_timeout_sec", 60.0).value
        # "none" 关闭思维链，见 llm_client.py 顶部的实测说明
        self.reasoning_effort = self.declare_parameter("reasoning_effort", "none").value
        # 多机模式：允许"无先后约束但共用资源"的节点（由调度器分给不同机器人）
        self.multi_robot = bool(self.declare_parameter("multi_robot", False).value)

        # 资源路径必须走 ament 索引。用 __file__ 推相对路径在 colcon 的 build 目录下会失效
        # （模块是从 build/ 里跑起来的，schema 却在 share/ 里）。
        default_schema, default_cfg = self._default_paths()
        if not self.schema_dir:
            self.schema_dir = default_schema
        if not self.config_path:
            self.config_path = default_cfg

        schemas = load_schemas(self.schema_dir)
        self.schemas = schemas
        robots = load_capabilities(self.config_path)
        self.validator = GraphValidator(
            schemas, robots,
            conflict_policy="warn" if self.multi_robot else "error",
            # 多机模式：能力按"至少有一台能做"判断，而不是只按 robot_a 的超集
            robot_policy="any" if self.multi_robot else "single",
        )
        self.skill_specs = robots.get(self.robot_id, {}).get("skills", {})
        self.robot_caps = robots.get(self.robot_id, {})

        self.srv = self.create_service(CompileMission, "/compile_mission", self.on_compile)
        self.get_logger().info(
            f"编译器就绪 mode={self.mode} robot={self.robot_id} skills={list(self.skill_specs)}"
        )

    @staticmethod
    def _default_paths() -> tuple[str, str]:
        try:
            from ament_index_python.packages import get_package_share_directory

            share = get_package_share_directory("etos_compiler")
            return (
                os.path.join(share, "schemas"),
                os.path.join(share, "config", "capabilities.yaml"),
            )
        except Exception:  # 未安装时的开发态回退
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            return (
                os.path.join(base, "schemas"),
                os.path.join(base, "config", "capabilities.yaml"),
            )

    # ------------------------------------------------------------------ llm
    def _llm_compile(self, instruction: str) -> Optional[Dict[str, Any]]:
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if not api_key:
            self.get_logger().warn("未设置 OPENAI_API_KEY，回退 template 模式")
            return None

        sys_prompt, user_prompt = build_llm_prompts(
            instruction, self.skill_specs, self.schemas,
            multi_robot=self.multi_robot,
        )
        errors: List[str] = []

        for _ in range(max(1, int(self.max_repair)) + 1):
            content = self._call_llm(sys_prompt, user_prompt, errors)
            if content is None:
                return None
            try:
                payload = json.loads(content)
            except json.JSONDecodeError as exc:
                errors.append(f"JSON 解析失败: {exc}")
                continue
            for node in payload.get("nodes", []):
                node.setdefault("depends_on", [])
                node.setdefault("params", {})
            report = self.validator.validate_with_instruction(
                payload, self.robot_id, instruction
            )
            if report.ok:
                # 第二道：计划与原始指令是否一致（validator 看不到指令，只能在这查）
                mismatch = check_instruction_consistency(
                    instruction, payload, self.robot_caps
                )
                if not mismatch:
                    # 告警不拦执行，但必须让人看到（例如"过度串行化"）
                    for w in report.warnings:
                        self.get_logger().warn(
                            f"编译告警 {w.code}@{w.node_id}: {w.message}"
                        )
                    # 物体操作链绑定同一台机器人
                    payload = assign_affinity(payload)
                    payload["mode"] = "llm"
                    return payload
                errors = [f"{i.code}: {i.message}" for i in mismatch]
                self.get_logger().warn(f"计划与指令不一致，回灌重试: {errors}")
                continue
            errors = [f"{i.code}: {i.message}" for i in report.issues]
            self.get_logger().warn(f"LLM 计划校验失败，回灌重试: {errors}")
        return None

    def _call_llm(self, sys_prompt: str, user_prompt: str, errors: List[str]) -> Optional[str]:
        if errors:
            user_prompt += "\n上次输出有以下错误，请修正：\n" + "\n".join(errors)
        latency, content, err = chat_completion(
            self.llm_endpoint,
            os.environ.get("OPENAI_API_KEY", ""),
            self.llm_model,
            sys_prompt,
            user_prompt,
            timeout=int(self.llm_timeout),
            max_tokens=int(self.max_tokens),
            reasoning_effort=str(self.reasoning_effort),
        )
        if err:
            self.get_logger().error(f"LLM 调用失败（{latency}s）: {err}")
            return None
        return content

    # -------------------------------------------------------------- service
    def on_compile(self, request, response):
        # 单个请求出错不能把整个节点带走：rclpy 的 service 回调抛异常会终止 spin，
        # 表现为"编译器消失"，下游只能看到超时，完全看不出原因（真实踩过）。
        try:
            return self._on_compile(request, response)
        except Exception as exc:  # noqa: BLE001
            self.get_logger().error(f"编译请求异常: {type(exc).__name__}: {exc}")
            response.success = False
            response.error_detail = f"compiler_exception: {type(exc).__name__}: {exc}"
            return response

    def _on_compile(self, request, response):
        # 注意：方法名不能叫 handle —— rclpy.node.Node 有同名 property，
        # 覆盖它会让父类 __init__ 里的 `with self.handle:` 直接崩（AttributeError: __enter__）。
        instruction = request.instruction.strip()
        if not instruction:
            response.success = False
            response.error_detail = "指令为空"
            return response

        llm_tried = self.mode == "llm"
        plan = None
        t0 = time.monotonic()
        llm_ok = False
        if llm_tried:
            plan = self._llm_compile(instruction)
            llm_ok = plan is not None
            llm_ms = (time.monotonic() - t0) * 1000.0
            self.get_logger().info(
                f"LLM 编译耗时 {llm_ms:.0f}ms，结果={'成功' if llm_ok else '失败'}"
            )
        if plan is None:
            plan = template_compile(instruction, multi_robot=self.multi_robot)
            if plan is not None and llm_tried:
                # 显式标记"LLM 失败后回退"，否则从 graph 上看不出走过哪条路径，
                # M5 统计非法计划拦截率时会把这批样本算错。
                plan["mode"] = "template_fallback"

        if plan is None:
            response.success = False
            response.error_detail = "无法解析该指令（已拒绝执行，未产生半成品计划）"
            return response

        report = self.validator.validate_with_instruction(plan, self.robot_id, instruction)
        # 物体操作链绑定同一台机器人（抓起的车才去送、才放下）
        plan = assign_affinity(plan)
        if not report.ok:
            response.success = False
            # 用扁平文本，避免把一段 JSON 塞进另一段 JSON 里（下游会解析失败）
            response.error_detail = "; ".join(
                f"{i.code}@{i.node_id}: {i.message}" for i in report.issues
            )
            self.get_logger().warn(f"计划被校验器拒绝: {report.to_json()}")
            return response
        mismatch = check_instruction_consistency(instruction, plan, self.robot_caps)
        if mismatch:
            response.success = False
            response.error_detail = "; ".join(
                f"{i.code}@{i.node_id}: {i.message}" for i in mismatch
            )
            self.get_logger().warn(f"计划与指令不一致，拒绝执行: {response.error_detail}")
            return response
        for w in report.warnings:
            self.get_logger().warn(f"调度期警告 {w.code}@{w.node_id}: {w.message}")

        response.success = True
        response.graph = self._to_msg(plan, instruction)
        self.get_logger().info(
            f"编译成功: {len(response.graph.nodes)} 节点, mode={response.graph.compiler_mode}"
        )
        return response

    def _to_msg(self, plan: Dict[str, Any], instruction: str) -> TaskGraph:
        graph = TaskGraph()
        graph.mission_id = hashlib.sha1(instruction.encode("utf-8")).hexdigest()[:12]
        graph.raw_instruction = instruction
        graph.compiler_mode = plan.get("mode", "template")
        canonical = json.dumps(plan["nodes"], sort_keys=True, ensure_ascii=False)
        graph.graph_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]

        for n in plan["nodes"]:
            tn = TaskNode()
            tn.node_id = n["node_id"]
            tn.skill_name = n["skill_name"]
            tn.params_json = json.dumps(n.get("params", {}), ensure_ascii=False)
            tn.target_pose = str(n.get("params", {}).get("pose_id", ""))
            tn.depends_on = list(n.get("depends_on", []))
            tn.priority = int(n.get("priority", 100))
            tn.deadline_sec = float(n.get("deadline_sec", 0.0))
            tn.affinity = str(n.get("affinity", ""))
            tn.object_id = str(n.get("object_id", ""))
            tn.target_xy = str(n.get("target_xy", ""))
            graph.nodes.append(tn)
        return graph


def main(args=None) -> None:
    # 放在函数内导入：单测只 import 本模块的解析函数，环境里没有 rclpy，
    # 顶层导入会让 `import compiler_node` 直接失败。
    from rclpy.executors import ExternalShutdownException

    rclpy.init(args=args)
    node = CompilerNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        # Ctrl-C / SIGINT 时 rclpy 抛 ExternalShutdownException。
        # 不接住的话，正常关闭会打出 Traceback 并以 exit 1 结束，
        # 在 launch 日志里看起来像编译器崩了。
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
