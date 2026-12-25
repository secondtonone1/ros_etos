// 技能实现示例：5 个 mock。接真机时按下面的映射替换即可。
// 真机替换映射：
//   navigate_to -> rclcpp_action::Client<nav2_msgs/action/NavigateToPose>
//                 取消时把 cancel 透传给 Nav2（见 SkillSpec.stop_hook）
//   detect      -> 订阅深度相机 + YOLO 推理（建议用 Python 技能包）
//   grasp       -> MoveIt 轨迹 + 夹爪闭合
//   speak       -> 调 TTS 节点（piper / 讯飞）
//
// 关键：技能实现现在收到的是 SkillContext，里面有取消令牌。
// 长循环里要周期性检查 ctx.cancel，被取消时立刻退出并回报"已停止"。

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <exception>
#include <memory>
#include <string>
#include <thread>

#include "etos_skill/skill_server.hpp"

#ifdef __has_include
#if __has_include(<execinfo.h>)
#include <execinfo.h>
#define ETOS_HAVE_BACKTRACE 1
#endif
#endif

using namespace std::chrono_literals;

namespace {

/// 模拟"底层驱动"。真机上这里换成 Nav2 / 舵机总线。
/// 它存在的意义：演示"取消能真的把硬件停下"，而不只是把任务标记成取消。
struct MockDriver {
  std::atomic<bool> moving{false};
  void move(double, double) { moving = true; }
  void stop() { moving = false; }
};
MockDriver g_chassis;
MockDriver g_arm;

std::string navigate_to(const etos_skill::SkillContext & ctx,
                        int step_ms, etos_skill::SkillServer * srv) {
  const std::string & target = ctx.target_pose;
  RCLCPP_INFO(rclcpp::get_logger("mock"), "navigate_to params=%s target=%s",
              ctx.params_json.c_str(), target.c_str());

  // 仿真"走过去"：把位姿从当前点线性插值到目标点。
  // 真实的 navigate_to 应该交给 Nav2；这里插值只是为了让可视化看到车在动。
  const auto start = srv->sim_pose();
  double tx = start.first;
  double ty = start.second;
  // 目标有两种表达：点位名（target_pose）或坐标（target_xy，"x,y"）。
  // 后者用于"物体掉在半路，不是任何点位"的重规划场景。
  bool known = false;
  if (!ctx.target_xy.empty()) {
    const auto comma = ctx.target_xy.find(',');
    if (comma != std::string::npos) {
      try {
        tx = std::stod(ctx.target_xy.substr(0, comma));
        ty = std::stod(ctx.target_xy.substr(comma + 1));
        known = true;
      } catch (const std::exception &) {
        known = false;
      }
    }
  }
  if (!known) {
    known = !target.empty() && srv->lookup_pose(target, tx, ty);
  }

  g_chassis.move(tx, ty);
  // 步进细化：原来 10 步（8m 行程每步 0.8m），`sim_pose` 是"跳"着走的。
  // 车的位置走心跳（5Hz）、箱子位置走 10Hz 推送 → 步跳瞬间箱子先动、车后动，
  // 在 RViz 里最多错位 0.8m 持续 ≤200ms（用户实测"跑第二轮看到车和滑块偏移"）。
  // 改成 40 步（每步 0.2m）、每步 sleep step_ms/4：**总时长不变**，错位缩到肉眼不可见。
  int kSteps = 40;
  // 可选 params.steps：只给"资源争用"类测试（m2）用 —— 拉长导航窗口，让后发的抓取
  // 确定性地落在底盘被占用的区间里。`ros2 action send_goal` 这个 CLI 自己启动要 1.5~5s，
  // 固定 2.5s 的窗口经常等不到第二个请求（实测 m2 连续 3 次排队 0 次）。
  {
    const auto pos = ctx.params_json.find("\"steps\"");
    if (pos != std::string::npos) {
      const auto colon = ctx.params_json.find(':', pos);
      if (colon != std::string::npos) {
        try {
          kSteps = std::stoi(ctx.params_json.substr(colon + 1));
        } catch (const std::exception &) {
          kSteps = 40;
        }
        if (kSteps < 1) kSteps = 1;
        if (kSteps > 4000) kSteps = 4000;
      }
    }
  }
  int per_ms = step_ms / 4;
  if (per_ms < 1) {
    per_ms = 1;
  }
  for (int i = 0; i <= kSteps; ++i) {
    // 取消检查放在循环最前面：on_cancel 已把底层停了，这里只负责快速退出
    if (ctx.cancel && ctx.cancel->load()) {
      throw std::runtime_error("canceled during navigation");
    }
    if (known) {
      const double t = static_cast<double>(i) / static_cast<double>(kSteps);
      srv->set_sim_pose(start.first + (tx - start.first) * t,
                        start.second + (ty - start.second) * t);
    }
    if (ctx.feedback) {
      ctx.feedback(static_cast<float>(i) / static_cast<float>(kSteps),
                   known ? "moving" : "moving(no_target)");
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(per_ms));
  }
  g_chassis.stop();
  // 返回**实际到达的点位名**（原来写成占位的 "pose_id"）。
  // 可视化靠这个字段知道"这台车最后停在哪"，释放物体时才能精确落在点位上 ——
  // 只靠心跳位置会滞后最多 1 秒，吸附常常落空。
  if (target.empty()) {
    return R"({"at":""})";
  }
  return std::string(R"({"at":")") + target + R"("})";
}

std::string detect(const etos_skill::SkillContext & ctx, etos_skill::SkillServer * srv) {
  RCLCPP_INFO(rclcpp::get_logger("mock"), "detect params=%s", ctx.params_json.c_str());
  std::this_thread::sleep_for(300ms);
  // TODO(真机): 接深度相机 + YOLO/ArUco，返回目标的 3D 位姿
  //
  // 物体位置：优先用点位表里的 table（箱子在桌上），拿不到才退回机器人当前位置。
  //
  // 为什么不能直接用机器人位置：多机模式下"检测"和"导航"可能被拍卖给不同车，
  // 用机器人位置会让箱子画到那台车的起点上，看着像凭空出现。
  // 箱子是场景里的固定物体，位置应当来自场景（点位表），不来自"谁来看它"。
  double x = 0.0;
  double y = 0.0;
  if (!srv->lookup_pose("table", x, y)) {
    const auto here = srv->sim_pose();
    x = here.first;
    y = here.second;
  }
  // 颜色取自参数（target_color），指令说搬蓝箱子就画蓝的；缺省红色。
  std::string color = "red";
  const auto at = ctx.params_json.find("\"target_color\"");
  if (at != std::string::npos) {
    for (const char * name : {"red", "green", "blue"}) {
      if (ctx.params_json.find(std::string("\"") + name + "\"", at) != std::string::npos) {
        color = name;
        break;
      }
    }
  }
  char buf[256];
  std::snprintf(buf, sizeof(buf),
                R"({"found":[{"object":"box","color":"%s","pose":[%.2f,%.2f,0.0]}]})",
                color.c_str(), x, y);
  return std::string(buf);
}

std::string speak(const etos_skill::SkillContext & ctx) {
  RCLCPP_INFO(rclcpp::get_logger("mock"), "speak params=%s", ctx.params_json.c_str());
  return "{}";
}

std::string grasp(const etos_skill::SkillContext & ctx) {
  RCLCPP_INFO(rclcpp::get_logger("mock"), "grasp params=%s", ctx.params_json.c_str());
  // TODO(真机): 接 MoveIt 的 Grasp / 自定义抓取轨迹
  g_arm.move(0, 0);
  for (int i = 0; i <= 5; ++i) {
    if (ctx.cancel && ctx.cancel->load()) {
      throw std::runtime_error("canceled during grasp");
    }
    if (ctx.feedback) {
      ctx.feedback(static_cast<float>(i) / 5.0F, "grasping");
    }
    std::this_thread::sleep_for(100ms);
  }
  return R"({"holding":"object"})";
}

std::string release(const etos_skill::SkillContext & ctx) {
  RCLCPP_INFO(rclcpp::get_logger("mock"), "release params=%s", ctx.params_json.c_str());
  std::this_thread::sleep_for(200ms);
  return R"({})";
}

}  // namespace

/// std::terminate 兜底：打印调用栈再 abort。
///
/// 为什么留着：2026-12 实测"pkill 一台演示车"时进程会带着
/// `Asked to publish result for goal that does not exist` 异常 abort（exit -6），
/// 但 rclcpp_action 内部抛出，光看图猜不到是谁调用的。有这个钩子能直接看到帧。
/// 正常运行的进程不会走到这里。
extern "C" void etos_terminate_handler() {
  std::fprintf(stderr, "[mock_skills] std::terminate —— 调用栈：\n");
#ifdef ETOS_HAVE_BACKTRACE
  void * frames[32];
  const int n = backtrace(frames, 32);
  backtrace_symbols_fd(frames, n, 2);
#else
  std::fprintf(stderr, "  （本平台没有 execinfo，无法打印调用栈）\n");
#endif
  std::abort();
}

int main(int argc, char ** argv) {
  std::set_terminate(etos_terminate_handler);
  rclcpp::init(argc, argv);

  auto node = std::make_shared<etos_skill::SkillServer>("mock_skills", "robot_a");
  const auto disabled = node->declare_parameter<std::string>("disable_skills", "");
  auto enabled = [&disabled](const std::string & s) {
    return disabled.find(s) == std::string::npos;
  };

  etos_skill::SkillSpec nav;
  nav.name = "navigate_to";
  nav.params_schema_json =
      R"({"type":"object","required":["pose_id"],"properties":{"pose_id":{"type":"string"},"speed":{"type":"number","minimum":0.05,"maximum":0.6}}})";
  nav.preconditions = {"not_holding"};
  nav.effects = {"at(pose_id)"};
  nav.resource_locks = {"chassis"};
  nav.base_cost = 1.0F;
  nav.timeout_sec = 60.0F;
  // 真机上这里换成"给 Nav2 发 cancel"；演示里停的是模拟底盘
  nav.stop_hook = []() { g_chassis.stop(); };

  etos_skill::SkillSpec det;
  det.name = "detect";
  det.params_schema_json =
      R"({"type":"object","required":["target_color"],"properties":{"target_color":{"type":"string","enum":["red","green","blue"]}}})";
  det.effects = {"detected(target_color)"};
  det.resource_locks = {"camera"};
  det.base_cost = 0.5F;

  etos_skill::SkillSpec spk;
  spk.name = "speak";
  spk.params_schema_json =
      R"({"type":"object","required":["text"],"properties":{"text":{"type":"string","minLength":1}}})";
  spk.effects = {"spoken(text)"};
  spk.resource_locks = {"audio"};
  spk.base_cost = 0.1F;

  etos_skill::SkillSpec gr;
  gr.name = "grasp";
  gr.params_schema_json =
      R"({"type":"object","properties":{"object":{"type":"string","minLength":1},"approach":{"type":"string","enum":["top","front"]}}})";
  gr.preconditions = {"detected"};
  gr.effects = {"holding"};
  gr.resource_locks = {"arm", "chassis"};  // 抬臂时底盘必须静止
  gr.base_cost = 1.2F;
  gr.timeout_sec = 30.0F;
  gr.stop_hook = []() { g_arm.stop(); };

  etos_skill::SkillSpec rl;
  rl.name = "release";
  rl.params_schema_json = R"({"type":"object","properties":{}})";
  rl.preconditions = {"holding"};
  rl.effects = {"not_holding"};
  rl.resource_locks = {"arm", "chassis"};
  rl.base_cost = 0.8F;
  rl.stop_hook = []() { g_arm.stop(); };

  // 导航时长可调：M3 的故障注入要保证 kill 落在导航执行过程中
  const int nav_step_ms = node->declare_parameter<int>("nav_step_ms", 150);
  if (enabled("navigate_to")) {
    node->add_skill(nav, [nav_step_ms, srv = node.get()](
                             const etos_skill::SkillContext & ctx) {
      return navigate_to(ctx, nav_step_ms, srv);
    });
  }
  if (enabled("detect")) {
    node->add_skill(det, [srv = node.get()](const etos_skill::SkillContext & ctx) {
      return detect(ctx, srv);
    });
  }
  if (enabled("speak")) node->add_skill(spk, speak);
  if (enabled("grasp")) node->add_skill(gr, grasp);
  if (enabled("release")) node->add_skill(rl, release);
  node->publish_manifest();

  rclcpp::executors::MultiThreadedExecutor exec(rclcpp::ExecutorOptions(), 4);
  exec.add_node(node);
  exec.spin();
  rclcpp::shutdown();
  return 0;
}
