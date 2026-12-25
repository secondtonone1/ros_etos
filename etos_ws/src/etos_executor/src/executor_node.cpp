// 单机任务执行器（M2）：DAG 拓扑执行 + 超时重试 + 失败补偿 + 优先级抢占 + 事件上报。
//
// 三种并发关系，务必分清（这是面试最爱追问的点）：
//   1. 任务之间：串行 + 优先级抢占。机器人同一时刻只跑一个 mission。
//   2. 技能之间：由 SkillServer 的 ResourceManager 做资源互斥（跨 mission 也生效）。
//   3. 节点之间：MultiThreadedExecutor + 每 goal 独立线程，回调绝不阻塞。
//
// 设计原则：C++ 侧不解析业务 JSON，params_json 原样透传给技能；解析在 Python 编译器。

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <functional>
#include <future>
#include <map>
#include <memory>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include <rclcpp/rclcpp.hpp>
#include <rclcpp_action/rclcpp_action.hpp>

#include "etos_json.hpp"
#include "future_bag.hpp"
#include "etos_interfaces/action/execute_mission.hpp"
#include "etos_interfaces/action/execute_skill.hpp"
#include "etos_interfaces/msg/mission_event.hpp"
#include "etos_interfaces/srv/acquire_lease.hpp"
#include "etos_interfaces/srv/compile_mission.hpp"
#include "etos_interfaces/srv/release_lease.hpp"

// JSON 转义统一在 etos_interfaces/json.hpp（早期这里是各自的一份 jq 实现）
using etos_interfaces::json::jq;

using namespace std::chrono_literals;

// JSON 转义统一在 etos_interfaces/json.hpp（早期这里是各自的一份实现）

class MissionExecutor : public rclcpp::Node {
 public:
  using ExecuteMission = etos_interfaces::action::ExecuteMission;
  using ExecuteSkill = etos_interfaces::action::ExecuteSkill;
  using MissionGoalHandle = rclcpp_action::ServerGoalHandle<ExecuteMission>;
  using SkillGoalHandle = rclcpp_action::ClientGoalHandle<ExecuteSkill>;

  MissionExecutor() : rclcpp::Node("etos_executor") {
    robot_id_ = declare_parameter<std::string>("robot_id", "robot_a");
    skill_action_ = declare_parameter<std::string>("skill_action", "/mock_skills/execute_skill");
    compile_service_ = declare_parameter<std::string>("compile_service", "/compile_mission");
    retry_max_ = declare_parameter<int>("retry_max", 2);
    retry_backoff_ = declare_parameter<double>("retry_backoff_sec", 0.5);
    skill_timeout_ = declare_parameter<double>("skill_timeout_sec", 90.0);
    // LLM 模式下一次编译可能包含最多 3 轮调用（含校验失败回灌重试），
    // 在 VM 上单轮约 6s，所以默认给到 30s。
    compile_timeout_ = declare_parameter<double>("compile_timeout_sec", 30.0);
    compensate_ = declare_parameter<std::string>("compensate", "grasp:release");
    // epoch 只能有一个来源：向租约服务端申请。
    // 以前这里用 epoch_base 号段隔离自己发号，那是权宜之计 ——
    // 只要还有第二个发号方，fencing 就可能把合法任务判成过期。
    acquire_service_ = declare_parameter<std::string>("acquire_service", "/acquire_lease");
    release_service_ = declare_parameter<std::string>("release_service", "/release_lease");
    lease_ttl_ = declare_parameter<double>("lease_ttl_sec", 60.0);
    parse_compensate();

    skill_client_ = rclcpp_action::create_client<ExecuteSkill>(this, skill_action_);
    compile_client_ = create_client<etos_interfaces::srv::CompileMission>(compile_service_);
    // 鉴权：与租约服务端/物体世界共享的令牌（为空则不带 token，服务端也就不会启用鉴权）
    auth_token_ = declare_parameter<std::string>("auth_token", std::getenv("ETOS_AUTH_TOKEN") ? std::getenv("ETOS_AUTH_TOKEN") : "");

    acquire_client_ = create_client<etos_interfaces::srv::AcquireLease>(acquire_service_);
    release_client_ = create_client<etos_interfaces::srv::ReleaseLease>(release_service_);
    events_pub_ = create_publisher<etos_interfaces::msg::MissionEvent>("/etos/events", 100);

    mission_server_ = rclcpp_action::create_server<ExecuteMission>(
        this, "~/execute_mission",
        [](const rclcpp_action::GoalUUID &, std::shared_ptr<const ExecuteMission::Goal>) {
          return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
        },
        [](std::shared_ptr<MissionGoalHandle>) {
          return rclcpp_action::CancelResponse::ACCEPT;
        },
        [this](std::shared_ptr<MissionGoalHandle> gh) { submit(gh); });

    worker_ = std::thread([this]() { worker_loop(); });
    RCLCPP_INFO(get_logger(), "执行器就绪 robot=%s skill_action=%s", robot_id_.c_str(),
                skill_action_.c_str());
  }

  ~MissionExecutor() override {
    stop_ = true;
    q_cv_.notify_all();
    if (worker_.joinable()) {
      worker_.join();
    }
  }

 private:
  struct Pending {
    std::shared_ptr<MissionGoalHandle> gh;
    uint8_t priority{0};
    uint64_t seq{0};
  };

  // ------------------------------------------------------------ 调度
  void submit(std::shared_ptr<MissionGoalHandle> gh) {
    const uint8_t prio = gh->get_goal()->priority;
    {
      std::lock_guard<std::mutex> lk(q_mtx_);
      queue_.push_back(Pending{gh, prio, seq_++});
      std::stable_sort(queue_.begin(), queue_.end(), [](const Pending & a, const Pending & b) {
        if (a.priority != b.priority) return a.priority > b.priority;
        return a.seq < b.seq;
      });
    }

    bool preempt = false;
    {
      std::lock_guard<std::mutex> lk(cur_mtx_);
      if (current_ && current_priority_ < prio) {
        preempt = true;
        preempt_ = true;
        if (current_skill_) {
          // 动作客户端的 future 也必须留：rclcpp_action 内部走 service，
          // 丢掉它同样会让晚到的响应在 executor 线程抛异常 → terminate
          // （实测：m2 抢占时 executor_node 崩，客户端表现为"CLI 不返回"）。
          pending_goal_cancels_.keep(skill_client_->async_cancel_goal(current_skill_));
        }
      }
    }
    if (preempt) {
      RCLCPP_WARN(get_logger(), "新任务优先级 %u > 运行中 %u，触发抢占", prio, current_priority_);
    }
    q_cv_.notify_all();
  }

  void worker_loop() {
    while (true) {
      Pending p;
      {
        std::unique_lock<std::mutex> lk(q_mtx_);
        q_cv_.wait(lk, [this]() { return stop_ || !queue_.empty(); });
        if (stop_) return;
        p = queue_.front();
        queue_.pop_front();
      }
      {
        std::lock_guard<std::mutex> lk(cur_mtx_);
        current_ = p.gh;
        current_priority_ = p.priority;
        preempt_ = false;
        current_skill_.reset();
      }
      execute(p.gh);
      {
        std::lock_guard<std::mutex> lk(cur_mtx_);
        current_.reset();
        current_skill_.reset();
        preempt_ = false;
      }
    }
  }

  // ------------------------------------------------------------ 工具
  void parse_compensate() {
    std::string item;
    std::stringstream ss(compensate_);
    while (std::getline(ss, item, ',')) {
      auto pos = item.find(':');
      if (pos == std::string::npos) continue;
      compensate_map_[item.substr(0, pos)] = item.substr(pos + 1);
    }
  }

  void emit(const std::string & mission_id, const std::string & node_id,
            const std::string & type, const std::string & detail) {
    etos_interfaces::msg::MissionEvent ev;
    ev.mission_id = mission_id;
    ev.node_id = node_id;
    ev.robot_id = robot_id_;
    ev.event_type = type;
    ev.detail_json = detail;
    ev.stamp = now();
    events_pub_->publish(ev);
  }

  bool topo_order(const etos_interfaces::msg::TaskGraph & g, std::vector<size_t> & order,
                  std::string & err) {
    std::map<std::string, size_t> idx;
    for (size_t i = 0; i < g.nodes.size(); ++i) idx[g.nodes[i].node_id] = i;

    std::vector<int> indeg(g.nodes.size(), 0);
    std::vector<std::vector<size_t>> edges(g.nodes.size());
    for (size_t i = 0; i < g.nodes.size(); ++i) {
      for (const auto & dep : g.nodes[i].depends_on) {
        auto it = idx.find(dep);
        if (it == idx.end()) {
          err = "unknown dependency: " + dep;
          return false;
        }
        edges[it->second].push_back(i);
        ++indeg[i];
      }
    }

    std::vector<bool> done(g.nodes.size(), false);
    order.clear();
    for (size_t round = 0; round < g.nodes.size(); ++round) {
      bool progressed = false;
      for (size_t i = 0; i < g.nodes.size(); ++i) {
        if (done[i] || indeg[i] != 0) continue;
        done[i] = true;
        order.push_back(i);
        progressed = true;
        for (auto child : edges[i]) --indeg[child];
      }
      if (!progressed) break;
    }
    if (order.size() != g.nodes.size()) {
      err = "cycle detected in task graph";
      return false;
    }
    return true;
  }

  /// 向租约服务端申请执行权。这是全系统 epoch 的唯一来源。
  bool acquire_lease(const std::string & mission, const std::string & node,
                     std::string & lease_id, uint32_t & epoch, std::string & err) {
    if (!acquire_client_->wait_for_service(3s)) {
      err = "lease server unavailable";
      return false;
    }
    auto req = std::make_shared<etos_interfaces::srv::AcquireLease::Request>();

    req->token = auth_token_;
    req->mission_id = mission;
    req->node_id = node;
    req->robot_id = robot_id_;
    req->ttl_sec = lease_ttl_;
    auto fut = acquire_client_->async_send_request(req);
    auto sf = fut.future.share();   // 超时也不丢（见 etos_interfaces/future_bag.hpp）
    pending_acquires_.keep(sf);
    if (sf.wait_for(5s) != std::future_status::ready) {
      err = "lease acquire timeout";
      return false;
    }
    auto resp = sf.get();
    if (!resp->granted) {
      err = "lease denied: " + resp->reason;
      return false;
    }
    lease_id = resp->lease_id;
    epoch = resp->epoch;
    return true;
  }

  void release_lease(const std::string & lease_id) {
    if (lease_id.empty() || !release_client_->service_is_ready()) {
      return;
    }
    auto req = std::make_shared<etos_interfaces::srv::ReleaseLease::Request>();

    req->token = auth_token_;
    req->lease_id = lease_id;
    // 以前是 fire-and-forget：丢掉 future 后，晚到的响应会让 rclcpp 在 executor
    // 线程抛 "client will not receive response" → 整个进程 terminate。
    pending_releases_.keep(release_client_->async_send_request(req).future.share());
  }

  bool compile(const std::string & instruction, etos_interfaces::msg::TaskGraph & out,
               std::string & err) {
    if (!compile_client_->wait_for_service(5s)) {
      err = "compiler service unavailable";
      return false;
    }
    auto req = std::make_shared<etos_interfaces::srv::CompileMission::Request>();
    req->instruction = instruction;
    auto future = compile_client_->async_send_request(req);
    auto sf = future.future.share();
    pending_compiles_.keep(sf);
    if (sf.wait_for(std::chrono::milliseconds(
            static_cast<int>(compile_timeout_ * 1000))) != std::future_status::ready) {
      err = "compiler timeout";
      return false;
    }
    auto resp = sf.get();
    if (!resp->success) {
      err = resp->error_detail;
      return false;
    }
    out = resp->graph;
    return true;
  }

  bool call_skill(const std::string & skill, const std::string & params,
                  const std::string & lease_id, uint32_t epoch, uint8_t priority,
                  const std::string & target_pose, std::string & effects,
                  std::string & err,
                  const std::string & mission_id = "",
                  const std::string & node_id = "",
                  const std::string & object_id = "",
                  const std::string & target_xy = "") {
    if (!skill_client_->wait_for_action_server(3s)) {
      err = "skill server unavailable";
      return false;
    }
    ExecuteSkill::Goal goal;
    goal.robot_id = robot_id_;
    goal.skill_name = skill;
    goal.params_json = params;
    goal.lease_id = lease_id;
    goal.epoch = epoch;
    goal.priority = priority;
    goal.target_pose = target_pose;
    // 带上任务/节点归属：技能侧据此上报 queued 事件，指标才能算排队时长
    goal.mission_id = mission_id;
    goal.node_id = node_id;
    // 物体与坐标目标：单机路径也要接入物体世界，否则 grasp/release 不会
    // 申请/交还物体持有权，"箱子在哪"就没人维护（多机路径由调度器传）。
    goal.object_id = object_id;
    goal.target_xy = target_xy;
    // 把租约有效期带下去：技能据此按 ttl/3 自适应续租
    goal.ttl_sec = static_cast<float>(lease_ttl_);

    auto gh_future = skill_client_->async_send_goal(goal);
    pending_goal_sends_.keep(gh_future);
    if (gh_future.wait_for(5s) != std::future_status::ready) {
      err = "send goal timeout";
      return false;
    }
    auto gh = gh_future.get();
    if (!gh) {
      err = "goal rejected by skill server";
      return false;
    }

    {
      // 登记当前技能句柄，抢占时要能精确 cancel 它
      std::lock_guard<std::mutex> lk(cur_mtx_);
      current_skill_ = gh;
      if (preempt_) {
        pending_goal_cancels_.keep(skill_client_->async_cancel_goal(gh));
      }
    }

    auto res_future = skill_client_->async_get_result(gh);
    if (res_future.wait_for(std::chrono::milliseconds(
            static_cast<int>(skill_timeout_ * 1000))) != std::future_status::ready) {
      pending_goal_cancels_.keep(skill_client_->async_cancel_goal(gh));
      err = "skill timeout";
      return false;
    }
    auto wrapped = res_future.get();
    {
      std::lock_guard<std::mutex> lk(cur_mtx_);
      current_skill_.reset();
    }
    if (wrapped.code != rclcpp_action::ResultCode::SUCCEEDED || !wrapped.result->success) {
      err = wrapped.result ? (wrapped.result->error_detail.empty()
                                  ? "skill failed"
                                  : wrapped.result->error_detail)
                           : "skill failed";
      return false;
    }
    effects = wrapped.result->effects_json;
    return true;
  }

  bool aborted_by_preempt() const { return preempt_.load(); }

  // ------------------------------------------------------------ 执行
  void execute(std::shared_ptr<MissionGoalHandle> gh) {
    auto goal = gh->get_goal();
    auto fb = std::make_shared<ExecuteMission::Feedback>();
    auto result = std::make_shared<ExecuteMission::Result>();
    const std::string mission_id = goal->mission_id;

    auto set_phase = [&](const std::string & phase, const std::string & node, float progress) {
      fb->phase = phase;
      fb->active_node = node;
      fb->progress = progress;
      gh->publish_feedback(fb);
    };

    etos_interfaces::msg::TaskGraph graph = goal->graph;

    if (graph.nodes.empty()) {
      set_phase("parsing", "", 0.02F);
      emit(mission_id, "", "parse_start", "{}");
      std::string err;
      if (!compile(goal->instruction, graph, err)) {
        emit(mission_id, "", "parse_failed", std::string("{\"error\":") + jq(err) + "}");
        result->success = false;
        result->report_json =
            std::string("{\"stage\":\"parse\",\"error\":") + jq(err) + "}";
        gh->abort(result);
        return;
      }
      emit(mission_id, "", "parse_ok", "{}");
    }

    std::vector<size_t> order;
    std::string err;
    if (!topo_order(graph, order, err)) {
      emit(mission_id, "", "graph_invalid", std::string("{\"error\":") + jq(err) + "}");
      result->success = false;
      result->report_json =
          std::string("{\"stage\":\"graph\",\"error\":") + jq(err) + "}";
      gh->abort(result);
      return;
    }

    std::string report = std::string("{\"mission_id\":\"") + mission_id + "\",\"nodes\":[";
    size_t ok_count = 0;

    // 已成功执行的节点，用于"任务中止/被抢占时逆序回滚"。
    // 为什么必须回滚：抢占时机器人可能正抓着物体，直接切走会让物体悬空；
    // 失败中止时同理，已经达成的 effects 要撤销，回到一致状态。
    struct Done {
      std::string skill;
      std::string lease_id;
      uint32_t epoch;
      uint8_t priority;
    };
    std::vector<Done> done_nodes;

    auto rollback = [&](const std::string & reason) {
      for (auto it = done_nodes.rbegin(); it != done_nodes.rend(); ++it) {
        auto cm = compensate_map_.find(it->skill);
        if (cm == compensate_map_.end() || cm->second.empty()) continue;
        std::string dummy;
        std::string cerr;
        call_skill(cm->second, "{}", it->lease_id, it->epoch, it->priority, "",
                   dummy, cerr);
        release_lease(it->lease_id);
        emit(mission_id, "", "compensated",
             std::string("{\"skill\":") + jq(cm->second) +
                 ",\"reverses\":" + jq(it->skill) +
                 ",\"reason\":" + jq(reason) +
                 ",\"ok\":" + (cerr.empty() ? "true" : "false") + "}");
      }
      done_nodes.clear();
    };

    for (size_t k = 0; k < order.size(); ++k) {
      if (gh->is_canceling() || aborted_by_preempt()) {
        const bool preempted = aborted_by_preempt();
        rollback(preempted ? "preempted" : "canceled");
        emit(mission_id, "", preempted ? "mission_preempted" : "mission_canceled", "{}");
        result->success = false;
        result->report_json =
            std::string("{\"stage\":\"executing\",\"error\":") +
            jq(preempted ? "preempted_by_higher_priority" : "canceled") + "}";
        gh->abort(result);
        return;
      }

      const auto & node = graph.nodes[order[k]];
      // 每个节点先向租约服务端申请执行权（epoch 唯一来源）
      std::string lease_id;
      uint32_t epoch = 0;
      {
        std::string lerr;
        if (!acquire_lease(mission_id, node.node_id, lease_id, epoch, lerr)) {
          emit(mission_id, node.node_id, "failed",
               std::string("{\"error\":") + jq(lerr) + "}");
          result->success = false;
          result->report_json =
              std::string("{\"stage\":\"lease\",\"error\":") + jq(lerr) + "}";
          gh->abort(result);
          return;
        }
      }
      set_phase("executing", node.node_id,
                static_cast<float>(k) / static_cast<float>(order.size()));
      emit(mission_id, node.node_id, "started", node.params_json);

      bool ok = false;
      std::string effects;
      for (int attempt = 0; attempt <= retry_max_; ++attempt) {
        if (attempt > 0) {
          emit(mission_id, node.node_id, "retried",
               std::string("{\"attempt\":") + std::to_string(attempt) + "}");
          std::this_thread::sleep_for(std::chrono::milliseconds(
              static_cast<int>(retry_backoff_ * 1000 * (1 << (attempt - 1)))));
        }
        if (call_skill(node.skill_name, node.params_json, lease_id, epoch, node.priority,
                       node.target_pose, effects, err, mission_id, node.node_id,
                       node.object_id, node.target_xy)) {
          ok = true;
          break;
        }
        if (aborted_by_preempt()) break;  // 被抢占就别再重试了
        RCLCPP_WARN(get_logger(), "节点 %s 第 %d 次失败: %s", node.node_id.c_str(), attempt + 1,
                    err.c_str());
      }

      if (!ok) {
        if (aborted_by_preempt()) {
          rollback("preempted");
          emit(mission_id, "", "mission_preempted", "{}");
          result->success = false;
          result->report_json =
              std::string("{\"stage\":\"executing\",\"error\":\"preempted_by_higher_priority\","
                          "\"at_node\":") +
              jq(node.node_id) + "}";
          gh->abort(result);
          return;
        }
        emit(mission_id, node.node_id, "failed", std::string("{\"error\":") + jq(err) + "}");
        auto it = compensate_map_.find(node.skill_name);
        if (it != compensate_map_.end() && !it->second.empty()) {
          std::string dummy;
          std::string cerr;
          call_skill(it->second, "{}", lease_id, epoch, node.priority, "", dummy, cerr,
                     mission_id, node.node_id);
          std::string detail = std::string("{\"skill\":\"") + it->second +
                               "\",\"ok\":" + (cerr.empty() ? "true" : "false") + "}";
          emit(mission_id, node.node_id, "compensated", detail);
        }
        release_lease(lease_id);
        // 当前节点回滚完，还要把之前已成功的节点也逆序回滚，
        // 否则机器人会停在中间状态（例如手里还抓着东西）
        rollback("node_failed");
        result->success = false;
        result->report_json = std::string("{\"stage\":\"executing\",\"error\":") + jq(err) +
                              ",\"at_node\":" + jq(node.node_id) + "}";
        gh->abort(result);
        return;
      }

      ++ok_count;
      done_nodes.push_back(Done{node.skill_name, lease_id, epoch, node.priority});
      emit(mission_id, node.node_id, "succeeded", effects);
      release_lease(lease_id);
      report += (ok_count > 1 ? "," : "");
      report += std::string("{\"id\":\"") + node.node_id + "\",\"skill\":\"" +
                node.skill_name + "\",\"ok\":true}";
    }

    report += "]}";
    result->success = (ok_count == order.size());
    result->report_json = report;
    set_phase("done", "", 1.0F);
    emit(mission_id, "", result->success ? "mission_succeeded" : "mission_failed", "{}");
    if (result->success) {
      gh->succeed(result);
    } else {
      gh->abort(result);
    }
  }

  // ------------------------------------------------------------ 成员
  std::string robot_id_;
  std::string skill_action_;
  std::string compile_service_;
  std::string acquire_service_;
  std::string release_service_;
  double lease_ttl_{60.0};
  int retry_max_{2};
  double retry_backoff_{0.5};
  double skill_timeout_{90.0};
  double compile_timeout_{30.0};
  std::string compensate_;
  std::map<std::string, std::string> compensate_map_;

  std::deque<Pending> queue_;
  std::mutex q_mtx_;
  std::condition_variable q_cv_;
  std::atomic<bool> stop_{false};
  std::thread worker_;
  uint64_t seq_{0};

  mutable std::mutex cur_mtx_;
  std::shared_ptr<MissionGoalHandle> current_;
  uint8_t current_priority_{0};
  SkillGoalHandle::SharedPtr current_skill_;
  std::atomic<bool> preempt_{false};

  rclcpp_action::Client<ExecuteSkill>::SharedPtr skill_client_;
  rclcpp::Client<etos_interfaces::srv::CompileMission>::SharedPtr compile_client_;
  /// 鉴权令牌（与租约服务端共享；为空=不启用）
  std::string auth_token_;
  rclcpp::Client<etos_interfaces::srv::AcquireLease>::SharedPtr acquire_client_;
  rclcpp::Client<etos_interfaces::srv::ReleaseLease>::SharedPtr release_client_;
  // 在飞请求的 future 收集器：**超时/不等结果也不能丢**，
  // 否则服务端晚到的响应会让 rclcpp 在 executor 线程抛
  // "client will not receive response" → terminate（见 etos_interfaces/future_bag.hpp）。
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::CompileMission>>
      pending_compiles_;
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::AcquireLease>>
      pending_acquires_;
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::ReleaseLease>>
      pending_releases_;
  // 动作客户端的 future（send_goal / cancel_goal）：同样不能丢。
  etos_interfaces::FutureBagOf<std::shared_future<SkillGoalHandle::SharedPtr>>
      pending_goal_sends_;
  etos_interfaces::FutureBagOf<
      std::shared_future<rclcpp_action::Client<ExecuteSkill>::CancelResponse::SharedPtr>>
      pending_goal_cancels_;
  rclcpp::Publisher<etos_interfaces::msg::MissionEvent>::SharedPtr events_pub_;
  rclcpp_action::Server<ExecuteMission>::SharedPtr mission_server_;
};

int main(int argc, char ** argv) {
  rclcpp::init(argc, argv);
  auto node = std::make_shared<MissionExecutor>();
  rclcpp::executors::MultiThreadedExecutor exec(rclcpp::ExecutorOptions(), 4);
  exec.add_node(node);
  exec.spin();
  rclcpp::shutdown();
  return 0;
}
