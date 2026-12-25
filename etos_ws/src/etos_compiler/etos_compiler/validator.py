"""任务图静态校验器。

设计要点（这是本项目最值钱的一段代码）：
  LLM 是"不可信的编译器前端"，它输出的东西必须经过本模块的五道校验，
  才允许下发执行。任何一道不过，都不得执行"半成品计划"。

五道校验：
  1. 结构完整性   node_id 唯一、依赖存在
  2. 技能可达性   技能必须在该机器人的能力表里
  3. 参数合法性   按 JSON Schema 校验
  4. 前置条件链   前置条件必须被更早节点的 effects 满足
  5. 资源冲突     无依赖关系的节点不得同时占用同一资源
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Set, Tuple

try:
    import jsonschema

    _HAS_JSONSCHEMA = True
except ImportError:  # 允许在没装 jsonschema 的环境里跑退化版校验
    _HAS_JSONSCHEMA = False

import yaml


# 颜色词表（比 detect 的 enum 更宽）。
# 作用见 check_instruction_consistency —— 防止模型把"紫色"悄悄换成 enum 里存在的 red。
COLOR_WORDS = {
    "红色": "red", "红": "red",
    "绿色": "green", "绿": "green",
    "蓝色": "blue", "蓝": "blue",
    "紫色": "purple", "紫": "purple",
    "黄色": "yellow", "黄": "yellow",
    "黑色": "black", "黑": "black",
    "白色": "white", "白": "white",
    # 下面这些同样"不在 enum 里"。加进来的目的不是识别它们，
    # 而是让漂移检查能发现"用户说了个非枚举颜色、模型却挑了枚举里的某一个"。
    # 实测漏网案例：指令"抓取彩虹色箱子" -> 模型输出 target_color="red"。
    "橙色": "orange", "橙": "orange",
    "粉色": "pink", "粉": "pink",
    "棕色": "brown", "棕": "brown",
    "灰色": "gray", "灰": "gray",
    "银色": "silver",
    "金色": "gold",
    "彩色": "multi", "彩虹色": "multi", "彩虹": "multi",
    "五颜六色": "multi", "花色": "multi", "多色": "multi",
    "透明": "transparent",
}

# 指令里表达"超速"的词。命中说明用户要的速度超出机器人能力，
# 模型会静默把它钳到 schema 上限（实测：要求"音速" -> speed=0.6 而被接受），
# 这属于静默改需求，必须拒绝而不是悄悄降速。
SPEED_OVER_WORDS = ("音速", "光速", "飞快", "疾驰", "极速", "最高速", "全速")

# 地点表达式。必须用完整动词，不能只写"到" —— 否则"找**到**红色箱子"里的"到"会被当成位移词。
PLACE_RE = re.compile(r"(?:搬到|搬回|放到|放回|送到|送回|运到|运回|导航到|开到|回到|走到|前往|去往|去)([^\s，,。；;]+)")

# 中文地点 -> 机器人已知点位 ID。命中不了就原样透传，交给 SEMANTIC 检查拦住。
PLACE_ALIASES = {
    "门口": "door",
    "大门": "door",
    "桌上": "table",
    "桌子": "table",
    "实验室": "room_a",
    "房间": "room_a",
    "起点": "home",
    "出发点": "home",
    "起始点": "home",
}

# 每个技能在指令里必须有"依据"，否则说明模型凭空加了动作。
# release 豁免：它是 grasp + 送到某处之后自然蕴含的收尾动作，
# 用户通常不会说"把箱子搬到门口，然后松手"。
SKILL_TRIGGERS = {
    # 导航经常是"隐含前置"：要抓东西得先走过去，所以把操作类动词也算作依据。
    # "回"单独列出：口语里常说"回起点"，而"回到"匹配不到它（实测漏网过）。
    "navigate_to": ("去", "到", "前往", "走到", "回到", "回", "导航", "巡检", "巡逻", "出发",
                    "抓", "拿", "搬", "放", "捡", "取", "找", "检测", "看"),
    # 颜色词本身就是检测意图（"把红色箱子搬到门口"里没有"找"，但有"红"）
    "detect": ("找", "检测", "搜索", "识别", "看", "颜色", "物体",
               "红", "绿", "蓝", "紫", "黄", "黑", "白"),
    "grasp": ("抓", "拿", "搬", "捡", "取", "放"),
    "speak": ("说", "播报", "告诉", "报告", "汇报"),
}

# detect 豁免：它是纯感知动作，没有副作用，而且常常是 grasp 的隐含前置
# （"把箱子搬到起点"里没有"找"，但先看一下箱子在哪是合理的）。
# release 豁免：grasp + 送到某处自然蕴含的收尾动作。
# speak 豁免：播报无害。
# 真正需要"有依据"的是**会改变物理世界**的动作：navigate_to / grasp。
TRIGGER_EXEMPT = {"detect", "release", "speak"}

# 机器人根本不具备的能力动词。命中就直接拒，不要让它被"翻译"成某个近似动作。
# 实测：指令"飞到楼顶" -> 模型输出了 navigate_to(room_c)，
# 既没有飞行能力、也没解释为什么去 room_c，属于凭空替换。
UNSUPPORTED_ACTIONS = ("飞", "游", "潜", "跳", "攀", "爬", "举", "拆", "扔", "抛", "踢", "挖")

# 指令里出现这些词，说明用户**明确要求了先后次序**，此时串行是正确的。
ORDER_WORDS = (
    "先", "然后", "再", "接着", "之后", "最后", "依次", "逐个", "顺序",
    "随后", "跟着", "完了", "以后", "才",
)


def assign_affinity(plan: Dict[str, Any]) -> Dict[str, Any]:
    """给"操作同一个物体"的节点打上同一个亲和性分组。

    为什么需要：抓取/搬动是**状态连续**的动作 —— 抓起物体的那台车才应该把它
    送到门口再放下。但调度器是逐节点拍卖的，`navigate_to(door)` 很容易被
    另一台车赢走，于是现场看到"没拿箱子的车跑到门口"，箱子还在原车手上。

    规则（刻意简单、可预测）：
      1. 把 depends_on 连成的每一段链路看成一组
      2. 组里出现 grasp / release / detect（物体操作）才需要绑定
      3. 纯导航并联（巡检）、纯播报不打标 —— 那些本就该分给不同机器人
    """
    nodes = plan.get("nodes") or []
    by_id = {n.get("node_id"): n for n in nodes}

    # 并查集：把 depends_on 连通的所有节点归到一组
    parent = {nid: nid for nid in by_id}

    def find(x: str) -> str:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for n in nodes:
        for dep in n.get("depends_on") or []:
            if dep in by_id:
                union(dep, n["node_id"])

    groups: Dict[str, List[str]] = {}
    for n in nodes:
        groups.setdefault(find(n["node_id"]), []).append(n["node_id"])

    OBJ_SKILLS = {"grasp", "release", "detect"}
    idx = 0
    for members in groups.values():
        if not any(by_id[m].get("skill_name") in OBJ_SKILLS for m in members):
            continue
        idx += 1
        tag = f"obj{idx}"
        # object_id：尽量用"颜色"这种语义名（跨任务稳定，世界服务才能跨任务记住
        # "那个红箱子现在在哪"）。取不到就退化成组号。
        color = ""
        for m in members:
            params = by_id[m].get("params") or {}
            c = params.get("target_color") or params.get("object") or ""
            for known in ("red", "green", "blue"):
                if known in str(c):
                    color = known
                    break
            if color:
                break
        object_id = f"box:{color}" if color else f"box:g{idx}"
        for m in members:
            by_id[m]["affinity"] = tag
            by_id[m]["object_id"] = object_id
    return plan


def _resolve_place(phrase: str, poses: set) -> Optional[str]:
    """把指令里的地点短语解析成已知点位 ID，解析不出返回 None。

    必须做前缀匹配，不能要求整串相等：PLACE_RE 会把动词后面所有非标点字符都吃掉，
    实测会得到 "房间1"、"起点然后报告"、"房间里找蓝色的东西" 这种尾巴，
    直接和别名表比相等会把正常指令全判成"擅自替换"。
    """
    if not phrase:
        return None
    if phrase in poses:
        return phrase
    if phrase in PLACE_ALIASES and PLACE_ALIASES[phrase] in poses:
        return PLACE_ALIASES[phrase]
    candidates = []
    for key, value in PLACE_ALIASES.items():
        if phrase.startswith(key) and value in poses:
            candidates.append((len(key), value))
    for pose in poses:
        if phrase.startswith(pose):
            candidates.append((len(pose), pose))
    if not candidates:
        return None
    candidates.sort(reverse=True)   # 最长前缀优先
    return candidates[0][1]


def check_instruction_consistency(instruction: str, plan: Dict[str, Any],
                                  robot: Optional[Dict[str, Any]] = None) -> List["Issue"]:
    """校验"计划"与"原始指令"是否一致。

    这一层 validator 做不到 —— 它只看计划本身，看不到用户到底要什么。
    实测暴露的典型问题（全部真实发生过）：
      指令"抓取紫色箱子" -> 模型把 target_color 悄悄改成 "red"，
      因为 red 在 enum 里而 purple 不在。校验器认为完全合法，
      但执行结果和用户要求根本不是一个东西。这叫**语义漂移**，比"编造技能"更隐蔽。
    """
    issues: List[Issue] = []

    # ---- 检查零：指令要求的能力系统根本不具备 --------------------------
    for word in UNSUPPORTED_ACTIONS:
        if word in instruction:
            issues.append(
                Issue(
                    "UNSUPPORTED_ACTION",
                    f"指令包含「{word}」，机器人不具备该能力；"
                    "不允许把它翻译成近似动作执行",
                    "",
                )
            )
            break

    # ---- 检查一：计划里每个动作都必须在指令里有依据 --------------------
    # 实测：指令"帮我倒杯咖啡" -> 模型编出一整套 navigate/detect/grasp/release。
    # 每个节点单看都合法，合起来却是凭空捏造。所以要看"这个词在指令里出现过吗"。
    for node in plan.get("nodes", []):
        skill = node.get("skill_name", "")
        if skill in TRIGGER_EXEMPT:
            continue
        triggers = SKILL_TRIGGERS.get(skill)
        if not triggers:
            continue
        if not any(t in instruction for t in triggers):
            issues.append(
                Issue(
                    "NO_EVIDENCE",
                    f"指令里没有任何支持 {skill} 的表述（触发词 {list(triggers)}），"
                    "该动作是模型自行添加的",
                    node.get("node_id", ""),
                )
            )

    # ---- 检查二：地点不得被擅自替换 ------------------------------------
    # 实测：指令"导航到楼顶"（楼顶不在点位表）-> 模型悄悄改成 navigate_to(home)。
    if robot is not None:
        poses = set(robot.get("poses") or [])
        place_match = PLACE_RE.search(instruction)
        if place_match and poses:
            raw = place_match.group(1)
            if _resolve_place(raw, poses) is None:
                planned = [
                    n.get("params", {}).get("pose_id")
                    for n in plan.get("nodes", [])
                    if n.get("skill_name") == "navigate_to"
                ]
                planned = [p for p in planned if p]
                if planned:
                    issues.append(
                        Issue(
                            "POSE_SUBSTITUTED",
                            f"指令中的地点「{raw}」不是已知点位，"
                            f"计划却导航到 {planned}，疑似模型擅自替换目的地",
                            "",
                        )
                    )

    mentioned = {v for k, v in COLOR_WORDS.items() if k in instruction}
    if mentioned:
        for node in plan.get("nodes", []):
            if node.get("skill_name") != "detect":
                continue
            color = node.get("params", {}).get("target_color")
            if color and color not in mentioned:
                issues.append(
                    Issue(
                        "MISMATCH",
                        f"指令提到颜色 {sorted(mentioned)}，计划却用 target_color={color!r}"
                        "（模型把非法取值悄悄改成了合法取值，属于语义漂移）",
                        node.get("node_id", ""),
                    )
                )

    for word in SPEED_OVER_WORDS:
        if word not in instruction:
            continue
        for node in plan.get("nodes", []):
            if node.get("skill_name") != "navigate_to":
                continue
            speed = node.get("params", {}).get("speed")
            if speed is not None:
                issues.append(
                    Issue(
                        "MISMATCH",
                        f"指令要求「{word}」，超出机器人速度上限；"
                        f"计划把 speed 静默钳到 {speed}，属于静默改需求，应拒绝",
                        node.get("node_id", ""),
                    )
                )
        break

    return issues


@dataclass
class Issue:
    code: str
    message: str
    node_id: str = ""

    def as_dict(self) -> Dict[str, str]:
        return {"code": self.code, "node_id": self.node_id, "message": self.message}


@dataclass
class ValidationReport:
    ok: bool = True
    issues: List[Issue] = field(default_factory=list)
    warnings: List[Issue] = field(default_factory=list)

    def add(self, code: str, message: str, node_id: str = "") -> None:
        self.ok = False
        self.issues.append(Issue(code, message, node_id))

    def add_warning(self, code: str, message: str, node_id: str = "") -> None:
        """警告不改变 ok。用于"单机不行、多机可以"这类依赖调度策略的约束。"""
        self.warnings.append(Issue(code, message, node_id))

    def to_json(self) -> str:
        return json.dumps(
            {
                "ok": self.ok,
                "issues": [i.as_dict() for i in self.issues],
                "warnings": [i.as_dict() for i in self.warnings],
            },
            ensure_ascii=False,
        )


def load_schemas(schema_dir: str) -> Dict[str, dict]:
    schemas: Dict[str, dict] = {}
    for path in sorted(os.listdir(schema_dir)):
        if not path.endswith(".json"):
            continue
        with open(os.path.join(schema_dir, path), "r", encoding="utf-8") as fp:
            schemas[os.path.splitext(path)[0]] = json.load(fp)
    return schemas


def load_capabilities(cfg_path: str) -> Dict[str, dict]:
    with open(cfg_path, "r", encoding="utf-8") as fp:
        data = yaml.safe_load(fp) or {}
    return data.get("robots", {})


class GraphValidator:
    """只依赖 dict，不依赖 ROS，因此可以被 pytest 直接单测。"""

    def __init__(
        self,
        schemas: Dict[str, dict],
        robots: Dict[str, dict],
        conflict_policy: str = "error",
        robot_policy: str = "single",
    ):
        self.schemas = schemas
        self.robots = robots
        # error：单机模式，资源冲突＝真冲突，必须改图
        # warn ：多机模式，冲突可以由"分给不同机器人"化解，只做提示
        self.conflict_policy = conflict_policy
        # single：按指定机器人的能力校验（单机执行）
        # any   ：只要**任意一台**机器人能做，这个节点就可行（多机调度）
        #         早先是按 robot_a 的能力"超集"校验，那个假设在多机下不成立：
        #         只要有一台能做就算可行，而且能力集合应该来自全体机器人。
        self.robot_policy = robot_policy

    # ---------------------------------------------------------------- public
    def validate(self, graph: Dict[str, Any], robot_id: str) -> ValidationReport:
        return self.validate_with_instruction(graph, robot_id, "")

    def validate_with_instruction(
        self, graph: Dict[str, Any], robot_id: str, instruction: str = ""
    ) -> ValidationReport:
        report = ValidationReport()
        nodes = graph.get("nodes") or []
        if not nodes:
            report.add("EMPTY", "任务图为空")
            return report

        if self.robot_policy == "any":
            # 多机模式：能力取全体并集，逐节点判断"至少有一台能做"
            merged = self._merged_skills()
            if not merged:
                report.add("NO_ROBOT", "没有任何机器人能力注册")
                return report
            by_id, order = self._structure(nodes, report)
            if not report.ok:
                return report
            self._check_skills_any(order, report)
            self._check_params(order, by_id, report)
            self._check_semantics_any(order, report)
            self._check_cycle(order, by_id, report)
            self._check_preconditions(order, by_id, {"skills": merged}, report)
            self._check_resources(order, by_id, {"skills": merged}, report)
            self._check_over_serialized(order, by_id, instruction, report)
            return report
        robot = self.robots.get(robot_id)
        if robot is None:
            report.add("NO_ROBOT", f"未知机器人 {robot_id}")
            return report

        by_id, order = self._structure(nodes, report)
        if not report.ok:
            return report

        self._check_skills(order, by_id, robot, report)
        self._check_params(order, by_id, report)
        self._check_semantics(order, by_id, robot, report)
        self._check_cycle(order, by_id, report)
        self._check_preconditions(order, by_id, robot, report)
        self._check_resources(order, by_id, robot, report)
        self._check_over_serialized(order, by_id, instruction, report)
        return report

    # ------------------------------------------------- 过度串行化（只告警）
    def _check_over_serialized(self, order, by_id, instruction: str, report) -> None:
        """指令没要求顺序，却把"同技能、不同目标"的节点串起来了 —— 多机会退化成单机轮转。

        实测：指令"巡检实验室"（三个房间本可并行），LLM 编译成
        n1(room_a) → n2(room_b) → n3(room_c)，三个点位变成串行，
        三台车只在同一时刻用一台，端到端从约 3 秒变成约 10 秒。
        模板编译器产出的是并行，所以这不是"任务本身要求顺序"，是模型自己加的。

        只告警不拒绝：串行在单机上完全正确，只是没有发挥多机能力。
        """
        if not instruction:
            return
        # 单机模式（robot_policy=single）下串行是**正确**的：
        # 底盘一次只能做一件事，并行的并列目标会被资源检查拦掉。
        # 所以只在多机模式下提示"你本来可以并行"。
        if self.robot_policy != "any":
            return
        if any(w in instruction for w in ORDER_WORDS):
            return   # 指令自己要求了先后，串行是对的

        suspicious = []
        for n in order:
            for dep in n.get("depends_on", []) or []:
                d = by_id.get(dep)
                if not d:
                    continue
                same_skill = d.get("skill_name") == n.get("skill_name")
                different_target = (d.get("params") or {}) != (n.get("params") or {})
                if same_skill and different_target:
                    suspicious.append((dep, n["node_id"], n.get("skill_name", "")))
        if not suspicious:
            return

        first = suspicious[0]
        report.add_warning(
            "OVER_SERIALIZED",
            f"指令没有先后要求，却把 {len(suspicious)} 组「同技能不同目标」的节点串行化"
            f"（例 {first[0]} -> {first[1]}, skill={first[2]}）。"
            f"这些节点本可并行，多机会因此退化成单机轮转；"
            f"如果确实要顺序，请在指令里写明（如「先…然后…」）。",
            first[1],
        )

    # ------------------------------------------------- 多机（robot_policy=any）
    def _merged_skills(self) -> Dict[str, dict]:
        """把全体机器人的技能声明合成一份：同名技能取各字段的并集。"""
        merged: Dict[str, dict] = {}
        for robot in self.robots.values():
            for name, spec in (robot.get("skills") or {}).items():
                dst = merged.setdefault(
                    name,
                    {"preconditions": [], "effects": [], "resource_locks": [],
                     "param_domain": {}},
                )
                for key in ("preconditions", "effects", "resource_locks"):
                    for item in spec.get(key, []) or []:
                        if item not in dst[key]:
                            dst[key].append(item)
                for param, ref in (spec.get("param_domain") or {}).items():
                    dst["param_domain"].setdefault(param, ref)
        return merged

    def _candidate_robots(self, skill_name: str) -> List[str]:
        return [rid for rid, robot in self.robots.items()
                if skill_name in (robot.get("skills") or {})]

    def _check_skills_any(self, order, report):
        for n in order:
            candidates = self._candidate_robots(n.get("skill_name", ""))
            if not candidates:
                report.add(
                    "NO_SKILL",
                    f"没有任何机器人具备技能 {n.get('skill_name')}",
                    n["node_id"],
                )

    def _check_semantics_any(self, order, report):
        """语义域：只要**某个候选机器人**认识这个取值就算可行。"""
        for n in order:
            skill = n.get("skill_name", "")
            ref_robot = None
            for rid in self._candidate_robots(skill):
                ref_robot = self.robots[rid]
                break
            if ref_robot is None:
                continue
            for param, ref in ((ref_robot.get("skills", {}).get(skill, {})
                                .get("param_domain")) or {}).items():
                value = n.get("params", {}).get(param)
                if value is None:
                    continue
                # 任一候选机器人认识即可
                known_anywhere = False
                for rid in self._candidate_robots(skill):
                    allowed = self.robots[rid].get(ref, [])
                    if allowed and value in allowed:
                        known_anywhere = True
                        break
                    if not allowed:
                        known_anywhere = True   # 该机器人没声明域，不约束
                        break
                if not known_anywhere:
                    report.add(
                        "SEMANTIC",
                        f"参数 {param}={value!r} 不在任何可执行该节点的机器人已知的 {ref} 中",
                        n["node_id"],
                    )

    # ---------------------------------------------------------------- checks
    def _structure(self, nodes, report):
        by_id: Dict[str, dict] = {}
        order: List[dict] = []
        for n in nodes:
            nid = n.get("node_id")
            if not nid:
                report.add("NO_ID", "节点缺少 node_id")
                continue
            if nid in by_id:
                report.add("DUP_ID", f"node_id 重复: {nid}", nid)
                continue
            by_id[nid] = n
            order.append(n)
        for n in order:
            for dep in n.get("depends_on", []):
                if dep not in by_id:
                    report.add("BAD_DEP", f"依赖不存在的节点 {dep}", n["node_id"])
        return by_id, order

    def _check_skills(self, order, by_id, robot, report):
        skills = robot.get("skills", {})
        for n in order:
            if n.get("skill_name") not in skills:
                report.add(
                    "NO_SKILL",
                    f"机器人不具备技能 {n.get('skill_name')}",
                    n["node_id"],
                )

    def _check_params(self, order, by_id, report):
        for n in order:
            skill = n.get("skill_name")
            schema = self.schemas.get(skill)
            params = n.get("params", {})
            if schema is None:
                report.add("NO_SCHEMA", f"技能 {skill} 没有参数 schema", n["node_id"])
                continue
            if _HAS_JSONSCHEMA:
                try:
                    jsonschema.validate(instance=params, schema=schema)
                except jsonschema.ValidationError as exc:
                    report.add(
                        "BAD_PARAMS",
                        f"参数不合法: {exc.message}",
                        n["node_id"],
                    )
            else:
                self._fallback_params(skill, schema, params, n["node_id"], report)

    @staticmethod
    def _fallback_params(skill, schema, params, node_id, report):
        for key in schema.get("required", []):
            if key not in params:
                report.add("BAD_PARAMS", f"缺少必需参数 {key}", node_id)
        for key, spec in schema.get("properties", {}).items():
            if key in params and "enum" in spec and params[key] not in spec["enum"]:
                report.add(
                    "BAD_PARAMS",
                    f"参数 {key}={params[key]} 不在允许值 {spec['enum']} 中",
                    node_id,
                )

    def _check_cycle(self, order, by_id, report):
        """检测环。"""
        self._assert_acyclic(order, by_id, report)

    def _check_semantics(self, order, by_id, robot, report):
        """语义校验：参数值必须在机器人"认识"的集合里。

        只做类型校验是不够的 —— "pose_id: 楼顶"是合法字符串，但机器人不知道楼顶在哪。
        """
        for n in order:
            skill = robot.get("skills", {}).get(n.get("skill_name"), {})
            for param, ref in (skill.get("param_domain") or {}).items():
                value = n.get("params", {}).get(param)
                if value is None:
                    continue
                allowed = robot.get(ref, [])
                if allowed and value not in allowed:
                    report.add(
                        "SEMANTIC",
                        f"参数 {param}={value!r} 不在机器人已知的 {ref} 中：{allowed}",
                        n["node_id"],
                    )

    def _assert_acyclic(self, order, by_id, report):
        indeg = {nid: 0 for nid in by_id}
        children = {nid: [] for nid in by_id}
        for n in order:
            for dep in n.get("depends_on", []):
                if dep in by_id:
                    indeg[n["node_id"]] += 1
                    children[dep].append(n["node_id"])
        ready = [nid for nid, d in indeg.items() if d == 0]
        seen = 0
        while ready:
            cur = ready.pop()
            seen += 1
            for child in children[cur]:
                indeg[child] -= 1
                if indeg[child] == 0:
                    ready.append(child)
        if seen != len(by_id):
            report.add("CYCLE", "任务图存在环，无法确定执行顺序")

    def _check_preconditions(self, order, by_id, robot, report):
        """按拓扑序推演 effects 集合，验证前置条件是否被满足。"""
        robot_skills = robot.get("skills", {})
        satisfied: Set[str] = set()
        for n in self._topo(order, by_id):
            spec = robot_skills.get(n.get("skill_name"), {})
            for pre in spec.get("preconditions", []):
                if pre.startswith("not_"):
                    if pre[4:] in satisfied:
                        report.add(
                            "PRECOND",
                            f"前置条件冲突：此时已满足 {pre[4:]}，不能执行 {n['skill_name']}",
                            n["node_id"],
                        )
                elif pre not in satisfied:
                    report.add(
                        "PRECOND",
                        f"前置条件未满足：需要 {pre} 才能执行 {n['skill_name']}",
                        n["node_id"],
                    )
            for eff in spec.get("effects", []):
                if eff.startswith("not_"):
                    satisfied.discard(eff[4:])
                else:
                    satisfied.add(eff)

    def _check_resources(self, order, by_id, robot, report):
        """无依赖关系的两个节点若占用同一资源，并行执行时会打架（M3 会真并行）。"""
        robot_skills = robot.get("skills", {})
        reach = self._reachability(by_id)
        ids = list(by_id)
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = ids[i], ids[j]
                if b in reach[a] or a in reach[b]:
                    continue
                ra = set(robot_skills.get(by_id[a]["skill_name"], {}).get("resource_locks", []))
                rb = set(robot_skills.get(by_id[b]["skill_name"], {}).get("resource_locks", []))
                shared = ra & rb
                if shared:
                    msg = (
                        f"节点 {a} 与 {b} 无先后约束却共用资源 {sorted(shared)}。"
                        f"同机并行会退化为排队（资源锁保证安全），"
                        f"若分给不同机器人则可真并行"
                    )
                    if self.conflict_policy == "warn":
                        report.add_warning("RESOURCE", msg, b)
                    else:
                        report.add("RESOURCE", msg, b)

    # ---------------------------------------------------------------- utils
    def _topo(self, order, by_id):
        indeg = {nid: 0 for nid in by_id}
        children = {nid: [] for nid in by_id}
        for n in order:
            for dep in n.get("depends_on", []):
                indeg[n["node_id"]] += 1
                children[dep].append(n["node_id"])
        ready = [nid for nid, d in indeg.items() if d == 0]
        out = []
        while ready:
            cur = ready.pop(0)
            out.append(by_id[cur])
            for child in children[cur]:
                indeg[child] -= 1
                if indeg[child] == 0:
                    ready.append(child)
        return out

    @staticmethod
    def _reachability(by_id) -> Dict[str, Set[str]]:
        reach: Dict[str, Set[str]] = {nid: set() for nid in by_id}
        for nid, node in by_id.items():
            stack = list(node.get("depends_on", []))
            while stack:
                cur = stack.pop()
                if cur not in reach[nid]:
                    reach[nid].add(cur)
                    stack.extend(by_id.get(cur, {}).get("depends_on", []))
        return reach
