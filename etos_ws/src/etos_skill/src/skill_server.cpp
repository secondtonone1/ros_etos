#include "etos_skill/skill_server.hpp"

#include <cmath>
#include <cstdio>
#include <exception>
#include <sstream>
#include <utility>

using namespace std::chrono_literals;

namespace etos_skill {

SkillServer::SkillServer(const std::string & node_name, const std::string & robot_id)
: rclcpp::Node(node_name), robot_id_(robot_id) {
  // 允许 launch 覆盖成 robot_b / robot_c，多机时同一个二进制跑多份
  robot_id_ = declare_parameter<std::string>("robot_id", robot_id_);
  lock_timeout_sec_ = declare_parameter<double>("lock_timeout_sec", 30.0);
  battery_ = declare_parameter<double>("battery", 0.9);
  dist_weight_ = declare_parameter<double>("dist_weight", 0.5);
  load_weight_ = declare_parameter<double>("load_weight", 0.5);
  battery_weight_ = declare_parameter<double>("battery_weight", 3.0);
  const auto pose = declare_parameter<std::string>("sim_pose", "0,0");
  parse_xy(pose, sim_x_, sim_y_);
  const auto table = declare_parameter<std::string>(
      "pose_table", "home:0,0;door:8,0;table:2,3;room_a:2,2;room_b:6,2;room_c:4,6");
  // 动作/服务名做成参数：单机模式用 ~/（私有名），多机模式用命名空间相对名，
  // 这样同一个二进制既能跑 /mock_skills/execute_skill，也能跑 /robot_a/execute_skill。
  const auto action_name = declare_parameter<std::string>("action_name", "~/execute_skill");
  const auto bid_name = declare_parameter<std::string>("bid_service_name", "~/request_bid");
  // 执行前复核开关。关掉可以退回"只在接收时检查 epoch"的旧行为，便于对比演示。
  lease_check_required_ = declare_parameter<bool>("lease_check_required", true);
  lease_check_timeout_ms_ = declare_parameter<double>("lease_check_timeout_ms", 300.0);
  // 复核服务不可达时的策略：false=放行并告警（教学/演示友好），true=拒绝（安全优先）
  // 默认 fail-closed：复核服务不可达时**拒绝执行**。
  // 机器人上"宁可不动，也不要在失去执行权的情况下继续动"。
  // 需要宽松行为（例如离线调试）时显式设 lease_check_fail_closed:=false。
  lease_check_fail_closed_ = declare_parameter<bool>("lease_check_fail_closed", true);
  // 定时器只是"检查频率"；真正的续租间隔按每张租约自身的 TTL/3 算（见 renew_active_leases）。
  renew_interval_sec_ = declare_parameter<double>("renew_interval_sec", 2.0);
  ttl_assumed_sec_ = declare_parameter<double>("ttl_assumed_sec", 60.0);
    // 鉴权：与租约服务端/物体世界共享的令牌（为空则不带 token，服务端也就不会启用鉴权）
    auth_token_ = declare_parameter<std::string>("auth_token", std::getenv("ETOS_AUTH_TOKEN") ? std::getenv("ETOS_AUTH_TOKEN") : "");
    if (auth_token_ == "etos-demo-token-2026") {
      // 公开仓库里的演示默认值：任何人都知道，只能用于演示。
      RCLCPP_WARN(get_logger(),
                  "正在使用公开的演示令牌（etos-demo-token-2026）—— 生产/公网必须换掉");
    }

  const auto validate_name =
      declare_parameter<std::string>("validate_service", "/validate_lease");
  const auto renew_name = declare_parameter<std::string>("renew_service", "/renew_lease");
  // 话题名做成参数：单机用绝对名（/etos/...），多机用命名空间相对名（robot_a/manifest），
  // 否则三台车会往同一个话题发，订阅端拿到的是混叠数据。
  const auto manifest_topic =
      declare_parameter<std::string>("manifest_topic", "/etos/manifest");
  const auto lock_topic = declare_parameter<std::string>("lock_topic", "/etos/locks");
  {
    std::stringstream ss(table);
    std::string item;
    while (std::getline(ss, item, ';')) {
      auto pos = item.find(':');
      if (pos == std::string::npos) continue;
      double x = 0.0;
      double y = 0.0;
      if (parse_xy(item.substr(pos + 1), x, y)) {
        pose_table_[item.substr(0, pos)] = {x, y};
      }
    }
  }
  locks_ = std::make_unique<ResourceManager>();

  server_ = rclcpp_action::create_server<ExecuteSkill>(
      this, action_name,
      [this](const rclcpp_action::GoalUUID & uuid,
             std::shared_ptr<const ExecuteSkill::Goal> goal) {
        return on_goal(uuid, goal);
      },
      [this](std::shared_ptr<GoalHandle> gh) { return on_cancel(gh); },
      [this](std::shared_ptr<GoalHandle> gh) { on_accepted(gh); });

  manifest_pub_ =
      create_publisher<etos_interfaces::msg::SkillManifestArray>(manifest_topic, 10);
  lock_pub_ = create_publisher<etos_interfaces::msg::ResourceState>(lock_topic, 10);
  heartbeat_pub_ = create_publisher<etos_interfaces::msg::RobotStatus>("/etos/heartbeat", 50);
  bid_srv_ = create_service<etos_interfaces::srv::RequestBid>(
      bid_name,
      [this](const std::shared_ptr<etos_interfaces::srv::RequestBid::Request> req,
             std::shared_ptr<etos_interfaces::srv::RequestBid::Response> res) {
        on_request_bid(req, res);
      });
  // 执行前复核用的客户端（连租约服务端）
  validate_client_ = create_client<etos_interfaces::srv::ValidateLease>(validate_name);
  renew_client_ = create_client<etos_interfaces::srv::RenewLease>(renew_name);
  // 物体持有权：物体是全局独占资源，grasp 前必须拿到，release 后交还
  acquire_object_client_ = create_client<etos_interfaces::srv::AcquireObject>(
      declare_parameter<std::string>("acquire_object_service", "/acquire_object"));
  release_object_client_ = create_client<etos_interfaces::srv::ReleaseObject>(
      declare_parameter<std::string>("release_object_service", "/release_object"));
  events_pub_ =
      create_publisher<etos_interfaces::msg::MissionEvent>("/etos/events", 200);
  // 每 2s 重发一次，模拟心跳式能力注册（M3 换成 lifecycle + 事件驱动）
  // 慢速兜底：能力清单是给"后加入的调度器"发现用的，所以仍要周期性发一次；
  // 但真正的变化（电量、技能集）由 maybe_publish_manifest 在心跳里即时上报。
  manifest_timer_ = create_wall_timer(10s, [this]() { publish_manifest(); });
  // 500ms 推一次资源快照，便于 RViz/Foxglove 观察"谁在等谁"
  lock_timer_ = create_wall_timer(500ms, [this]() { publish_lock_state(); });
  // 心跳 10Hz：位姿（RViz 里车画在哪 / poses.jsonl）与箱子推送（10Hz）**同频**。
  // 早先心跳 5Hz：两次心跳之间箱子已经收到新的 sim_pose（10Hz 推送），
  // 于是步进瞬间"箱子先动、车后动"→ 最多错位一个 nav 步（实测 0.67m）。
  heartbeat_timer_ = create_wall_timer(100ms, [this]() { publish_heartbeat(); });
  // 执行期间自动续租：让"活着且在干"的持有者不要被 TTL 误杀
  renew_timer_ = create_wall_timer(
      std::chrono::milliseconds(static_cast<int>(std::max(1.0, renew_interval_sec_) * 1000)),
      [this]() { renew_active_leases(); });

  // 手上物体的位置推送不再单独起定时器 —— 放进 publish_heartbeat 里
  // （与心跳同一次采样，见那里的注释）。
}


namespace {

// goal 终结的兜底包装。
//
// 为什么需要（实测）：每个 goal 跑在 detached 线程里；进程收到 SIGTERM（演示里
// pkill 一台车）时 rclcpp 已经 shutdown，线程随后再 gh->succeed/abort 就会
// 抛 `Asked to publish result for goal that does not exist`；detached 线程
// 没人接异常 → std::terminate → 进程带着 scary 日志 abort（exit -6）。
// 进程正在退出时结果发不出去并不影响任何判定（客户端自己也会断），
// 但**不能因此崩**。
template<typename Gh, typename Res>
void safe_succeed(const Gh & gh, const Res & res) {
  if (!gh || !rclcpp::ok() || !gh->is_active()) return;
  try {
    gh->succeed(res);
  } catch (const std::exception &) {
    // 正在关闭：忽略
  }
}

template<typename Gh, typename Res>
void safe_abort(const Gh & gh, const Res & res) {
  if (!gh || !rclcpp::ok() || !gh->is_active()) return;
  try {
    gh->abort(res);
  } catch (const std::exception &) {
  }
}

template<typename Gh, typename Res>
void safe_canceled(const Gh & gh, const Res & res) {
  if (!gh || !rclcpp::ok() || !gh->is_active()) return;
  try {
    gh->canceled(res);
  } catch (const std::exception &) {
  }
}

}  // namespace

std::string SkillServer::uuid_str(const rclcpp_action::GoalUUID & uuid) {
  std::string s;
  s.reserve(uuid.size());
  for (const auto b : uuid) {
    s.push_back(static_cast<char>(b));
  }
  return s;
}

void SkillServer::emit_event(const std::string & mission_id, const std::string & node_id,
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

void SkillServer::renew_active_leases() {
  std::vector<std::pair<std::string, ActiveLease>> snapshot;
  {
    std::lock_guard<std::mutex> lk(active_lease_mtx_);
    for (const auto & [id, info] : active_leases_) snapshot.emplace_back(id, info);
  }
  if (snapshot.empty()) return;
  if (!renew_client_->service_is_ready()) {
    RCLCPP_WARN(get_logger(), "续租服务不可达，跳过本轮续租");
    return;
  }
  const double now_s = now().seconds();
  for (const auto & [lease_id, info] : snapshot) {
    // 自适应：按该租约自身 TTL 的三分之一续一次。
    // 固定 20s 的旧做法在 TTL 调小（例如 6s）时来不及续，会被误判过期。
    const double interval = std::max(1.0, info.ttl / 3.0);
    if (now_s - info.last_renew < interval) {
      continue;
    }
    auto req = std::make_shared<etos_interfaces::srv::RenewLease::Request>();

    req->token = auth_token_;
    req->lease_id = lease_id;
    req->epoch = info.epoch;
    req->ttl_sec = info.ttl;
    std::lock_guard<std::mutex> lk(validate_mtx_);
    auto future = renew_client_->async_send_request(req);
    auto sf = future.future.share();
    pending_renews_.keep(sf);   // 超时也不丢（见 etos_interfaces/future_bag.hpp）
    if (sf.wait_for(std::chrono::milliseconds(
            static_cast<int>(lease_check_timeout_ms_))) != std::future_status::ready) {
      RCLCPP_WARN(get_logger(), "续租超时: %s", lease_id.c_str());
      continue;
    }
    auto resp = sf.get();
    if (resp->ok) {
      std::lock_guard<std::mutex> lk2(active_lease_mtx_);
      auto it = active_leases_.find(lease_id);
      if (it != active_leases_.end()) {
        it->second.last_renew = now_s;
      }
      RCLCPP_DEBUG(get_logger(), "已续租 %s（TTL %.1fs）", lease_id.c_str(), info.ttl);
      // 物体持有权要跟租约一起续，否则长任务中途会被判"持有者掉线"而掉落
      if (!info.object_id.empty()) {
        std::string oerr;
        acquire_object(info.object_id, lease_id, info.epoch, info.ttl, oerr);
      }
    } else {
      RCLCPP_WARN(get_logger(), "续租被拒: %s (%s)", lease_id.c_str(), resp->reason.c_str());
    }
  }
}

bool SkillServer::parse_xy(const std::string & s, double & x, double & y) {
  auto comma = s.find(',');
  if (comma == std::string::npos) return false;
  try {
    x = std::stod(s.substr(0, comma));
    y = std::stod(s.substr(comma + 1));
  } catch (const std::exception &) {
    return false;
  }
  return true;
}

double SkillServer::pose_distance(const std::string & target_pose) const {
  auto it = pose_table_.find(target_pose);
  if (it == pose_table_.end()) return 0.0;  // 未知点位不惩罚，交给校验器去拦
  double x = 0.0;
  double y = 0.0;
  {
    std::lock_guard<std::mutex> lk(pose_mtx_);
    x = sim_x_;
    y = sim_y_;
  }
  const double dx = it->second.first - x;
  const double dy = it->second.second - y;
  return std::sqrt(dx * dx + dy * dy);
}

std::pair<double, double> SkillServer::sim_pose() const {
  std::lock_guard<std::mutex> lk(pose_mtx_);
  return {sim_x_, sim_y_};
}

void SkillServer::set_sim_pose(double x, double y) {
  std::lock_guard<std::mutex> lk(pose_mtx_);
  sim_x_ = x;
  sim_y_ = y;
}

bool SkillServer::lookup_pose(const std::string & pose_id, double & x, double & y) const {
  auto it = pose_table_.find(pose_id);
  if (it == pose_table_.end()) return false;
  x = it->second.first;
  y = it->second.second;
  return true;
}

/// 执行前复核。返回空串=通过；否则是被拒绝的原因。
std::string SkillServer::validate_lease(const std::string & lease_id, uint32_t epoch) {
  if (!lease_check_required_) {
    return "";
  }
  if (!validate_client_->wait_for_service(std::chrono::milliseconds(
          static_cast<int>(lease_check_timeout_ms_)))) {
    // 复核服务不可达时的策略：默认"放行但告警"。
    if (lease_check_fail_closed_) {
      RCLCPP_ERROR(get_logger(), "[%s] 复核服务不可达，按 fail-closed 拒绝执行",
                   robot_id_.c_str());
      return "lease_service_unreachable";
    }
    RCLCPP_WARN(get_logger(), "[%s] 复核服务不可达，放行（fail-open，已显式关闭 fail-closed）",
                robot_id_.c_str());
    return "";
  }
  std::lock_guard<std::mutex> lk(validate_mtx_);
  auto req = std::make_shared<etos_interfaces::srv::ValidateLease::Request>();

  req->token = auth_token_;
  req->lease_id = lease_id;
  req->epoch = epoch;
  auto future = validate_client_->async_send_request(req);
  auto sf = future.future.share();
  pending_validates_.keep(sf);   // 超时也不丢（见 etos_interfaces/future_bag.hpp）
  if (sf.wait_for(std::chrono::milliseconds(
          static_cast<int>(lease_check_timeout_ms_))) != std::future_status::ready) {
    if (lease_check_fail_closed_) {
      RCLCPP_ERROR(get_logger(), "[%s] 复核超时，按 fail-closed 拒绝执行", robot_id_.c_str());
      return "lease_check_timeout";
    }
    RCLCPP_WARN(get_logger(), "[%s] 复核超时，放行（fail-open）", robot_id_.c_str());
    return "";
  }
  auto resp = sf.get();
  if (resp->valid) {
    return "";
  }
  return resp->reason.empty() ? "invalid" : resp->reason;
}

void SkillServer::on_request_bid(
    const std::shared_ptr<etos_interfaces::srv::RequestBid::Request> req,
    std::shared_ptr<etos_interfaces::srv::RequestBid::Response> res) {
  auto it = specs_.find(req->skill_name);
  if (it == specs_.end()) {
    res->feasible = false;
    res->reason = "skill_not_available";
    return;
  }
  // 成本 = 技能基准代价 + 距离 + 当前负载 + 电量惩罚
  // 距离项目前用 sim_pose 参数模拟，M6 接 odom 后改成实时位姿。
  const double dist = pose_distance(req->target_pose);
  const double cost = it->second.base_cost + dist_weight_ * dist +
                      load_weight_ * static_cast<double>(active_goals_.load()) +
                      battery_weight_ * (1.0 - battery_);
  res->feasible = true;
  res->cost = static_cast<float>(cost);
  char buf[160];
  std::snprintf(buf, sizeof(buf), "cost=%.2f (base=%.2f dist=%.2f load=%d batt=%.2f)",
                cost, it->second.base_cost, dist, active_goals_.load(), battery_);
  res->reason = buf;
}

void SkillServer::publish_heartbeat() {
  etos_interfaces::msg::RobotStatus st;
  st.robot_id = robot_id_;
  st.alive = true;
  st.battery = static_cast<float>(battery_);
  char buf[64];
  const auto pos = sim_pose();
  std::snprintf(buf, sizeof(buf), "%.2f,%.2f", pos.first, pos.second);
  st.sim_pose = buf;
  st.active_goals = static_cast<uint32_t>(active_goals_.load());
  for (const auto & [name, spec] : specs_) st.skills.push_back(name);
  st.stamp = now();
  heartbeat_pub_->publish(st);

  // 心跳顺带检查一次"能力清单有没有变"：变了才发，不变不发。
  maybe_publish_manifest();

  // 手上物体的位置推送**跟心跳同一次采样**（同一个 pos、同一个瞬间）。
  // 早先用一个独立的 100ms 定时器推：两个定时器相位不同，步进的瞬间
  // 箱子会拿到新的 sim_pose、而最后一次心跳还是旧的（或反过来）→ 最多错位 0.34m，
  // 用户看到"车和滑块位置偏移"。同一次采样后，两边永远是同一个坐标。
  push_held_object_positions();
}

/// 5Hz 把"手上物体的当前位置"推给世界服务。
///
/// 关键：物体位置的数据源只有技能自己（心跳订阅在世界服务里不可靠），
/// 所以频率必须跟上车的运动。1Hz 时搬运 2~3 秒只产生两三个点，
/// 回放里箱子会"停在原地，车到了才跳过去"。
///
/// 另外**必须异步**：早先这里是同步等响应（每次最多 300ms），
/// 5Hz 就把执行器线程占满，技能集体 skill_timeout、租约续不上 ——
/// 位置推送不需要 ack，发出去就行。
void SkillServer::push_held_object_positions() {
  std::map<std::string, uint32_t> holding;
  {
    std::lock_guard<std::mutex> lk(held_object_mtx_);
    holding = held_objects_;
  }
  if (holding.empty() || !acquire_object_client_->service_is_ready()) {
    return;
  }
  const auto here = sim_pose();
  for (const auto & [oid, ep] : holding) {
    auto req = std::make_shared<etos_interfaces::srv::AcquireObject::Request>();

    req->token = auth_token_;
    req->object_id = oid;
    req->robot_id = robot_id_;
    req->lease_id = "";                 // 刷新路径不需要租约 id
    req->epoch = ep;
    req->ttl_sec = ttl_assumed_sec_;
    req->pose_name = "";
    req->x = here.first;
    req->y = here.second;
    // 不等结果，但 future 必须登记：晚到的响应不能让 executor 线程抛异常。
    pending_object_acquires_.keep(
        acquire_object_client_->async_send_request(req).future.share());
  }
}

void SkillServer::add_skill(const SkillSpec & spec, SkillFn fn) {
  specs_[spec.name] = spec;
  impls_[spec.name] = std::move(fn);
}

void SkillServer::publish_lock_state() {
  const auto snap = locks_->snapshot();
  etos_interfaces::msg::ResourceState msg;
  msg.resource = snap.resource;
  msg.owner = snap.owner;
  msg.waiting = snap.waiting;
  lock_pub_->publish(msg);
}

void SkillServer::publish_manifest() {
  etos_interfaces::msg::SkillManifestArray msg;
  msg.robot_id = robot_id_;
  // 用真实电量参数（真机接 /ros_robot_controller/battery 后由它更新）
  msg.battery = static_cast<float>(battery_);
  msg.resources = {"chassis", "arm", "camera", "audio"};

  for (const auto & [name, spec] : specs_) {
    etos_interfaces::msg::SkillManifest m;
    m.robot_id = robot_id_;
    m.skill_name = spec.name;
    m.version = spec.version;
    m.params_schema_json = spec.params_schema_json;
    m.preconditions = spec.preconditions;
    m.effects = spec.effects;
    m.resource_locks = spec.resource_locks;
    m.base_cost = spec.base_cost;
    m.timeout_sec = spec.timeout_sec;
    msg.skills.push_back(m);
  }
  manifest_pub_->publish(msg);
}

void SkillServer::maybe_publish_manifest() {
  const size_t skill_count = specs_.size();
  const bool battery_moved = std::abs(battery_ - last_manifest_battery_) > 0.02;
  const bool skills_changed = skill_count != last_manifest_skill_count_;
  if (!battery_moved && !skills_changed) {
    return;
  }
  last_manifest_battery_ = battery_;
  last_manifest_skill_count_ = skill_count;
  publish_manifest();
}

rclcpp_action::GoalResponse SkillServer::on_goal(
    const rclcpp_action::GoalUUID & uuid,
    std::shared_ptr<const ExecuteSkill::Goal> goal) {
  (void)uuid;

  if (goal->robot_id != robot_id_) {
    RCLCPP_WARN(get_logger(), "拒绝：目标机器人 %s 与本机 %s 不符",
                goal->robot_id.c_str(), robot_id_.c_str());
    return rclcpp_action::GoalResponse::REJECT;
  }
  if (specs_.find(goal->skill_name) == specs_.end()) {
    RCLCPP_WARN(get_logger(), "拒绝：本机没有技能 %s", goal->skill_name.c_str());
    return rclcpp_action::GoalResponse::REJECT;
  }
  if (goal->lease_id.empty()) {
    RCLCPP_WARN(get_logger(), "拒绝：缺少 lease_id（所有执行必须持租约）");
    return rclcpp_action::GoalResponse::REJECT;
  }
  // fencing：epoch 必须不落后于已见。
  // 注意这里**只检查、不提交** last_epoch_：
  // 提交必须等"租约复核通过"之后（见 on_accepted），否则任何客户端发一个超大 epoch
  // 就能把这台车的下限永久顶高，导致后续所有合法租约被拒（真实的拒绝服务）。
  if (goal->epoch < last_epoch_) {
    RCLCPP_WARN(get_logger(), "拒绝：epoch %u 落后于已见 %u（fencing）",
                goal->epoch, last_epoch_);
    return rclcpp_action::GoalResponse::REJECT;
  }
  return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
}

rclcpp_action::CancelResponse SkillServer::on_cancel(std::shared_ptr<GoalHandle> gh) {
  const std::string key = uuid_str(gh->get_goal_id());
  const auto goal = gh->get_goal();

  // 1) 立刻置取消令牌：技能内部的循环下一次检查就能看到，不用等 DDS 往返
  CancelToken token;
  {
    std::lock_guard<std::mutex> lk(cancel_mtx_);
    auto it = cancels_.find(key);
    if (it != cancels_.end()) {
      token = it->second;
      token->store(true);
    }
  }

  // 2) 调底层停止钩子：这一步才是"真停"。
  //    导航场景是 Nav2 的 cancel，舵机场景是停止/抱闸。
  //    早先这里只标记不真停，表现是"点了取消车还在走"——安全相关，必须做实。
  auto spec_it = specs_.find(goal->skill_name);
  if (spec_it != specs_.end() && spec_it->second.stop_hook) {
    try {
      spec_it->second.stop_hook();
      RCLCPP_WARN(get_logger(), "[%s] %s 收到取消：已下发底层停止",
                  robot_id_.c_str(), goal->skill_name.c_str());
    } catch (const std::exception & e) {
      RCLCPP_ERROR(get_logger(), "[%s] 停止钩子异常: %s", robot_id_.c_str(), e.what());
    }
  } else {
    RCLCPP_WARN(get_logger(), "[%s] %s 收到取消：仅置令牌（未配停止钩子）",
                robot_id_.c_str(), goal->skill_name.c_str());
  }

  // 取消时也要把租约从"活跃"表里摘掉，避免继续为它续租
  if (!goal->lease_id.empty()) {
    std::lock_guard<std::mutex> lk(active_lease_mtx_);
    active_leases_.erase(goal->lease_id);
  }
  return rclcpp_action::CancelResponse::ACCEPT;
}

void SkillServer::on_accepted(std::shared_ptr<GoalHandle> gh) {
  // 每个 goal 单独线程：绝不能在 executor 回调里阻塞
  std::thread([this, gh]() {
    auto result = std::make_shared<ExecuteSkill::Result>();
    const auto goal = gh->get_goal();
    const std::string key = uuid_str(gh->get_goal_id());
    const std::string owner = key;
    const auto & spec = specs_.at(goal->skill_name);

    // 0) 建取消令牌，登记到表里，让 on_cancel 找得到
    auto token = std::make_shared<std::atomic<bool>>(false);
    {
      std::lock_guard<std::mutex> lk(cancel_mtx_);
      cancels_[key] = token;
    }
    // 收尾时无论哪条路径退出都要清掉登记，避免表无限增长
    struct Cleanup {
      SkillServer * self;
      std::string key;
      std::string lease_id;
      ~Cleanup() {
        {
          std::lock_guard<std::mutex> lk(self->cancel_mtx_);
          self->cancels_.erase(key);
        }
        if (!lease_id.empty()) {
          std::lock_guard<std::mutex> lk(self->active_lease_mtx_);
          self->active_leases_.erase(lease_id);
        }
      }
    } cleanup{this, key, goal->lease_id};

    // 1) 申请物理资源（一次性申请全部，消除循环等待）
    const auto wait_start = std::chrono::steady_clock::now();
    const bool got = locks_->acquire(
        spec.resource_locks, owner, goal->priority,
        [token, gh]() { return token->load() || gh->is_canceling(); },
        std::chrono::milliseconds(static_cast<int>(lock_timeout_sec_ * 1000)));
    if (!got) {
      result->success = false;
      result->error_code = 6;
      result->error_detail = "资源申请超时或被取消";
      RCLCPP_WARN(get_logger(), "[%s] %s 等待资源失败", robot_id_.c_str(),
                  goal->skill_name.c_str());
      safe_abort(gh, result);
      return;
    }
    const auto waited_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                               std::chrono::steady_clock::now() - wait_start)
                               .count();
    // 排队时长上报成事件，让指标能算 P50/P95（不只是打日志）
    emit_event(goal->mission_id, goal->node_id, "queued",
               std::string("{\"skill\":\"") + goal->skill_name + "\",\"waited_ms\":" +
                   std::to_string(waited_ms) + "}");
    if (waited_ms > 50) {
      RCLCPP_INFO(get_logger(), "[%s] %s 等到资源，排队 %ld ms", robot_id_.c_str(),
                  goal->skill_name.c_str(), static_cast<long>(waited_ms));
    }

    // 1.5) 动手之前复核租约。这一步是"恰好一次"的最后一道闸：
    //      - 如果在这台车上排过队，期间可能已有更高 epoch 到达 -> 本地检查
    //      - 如果这台车曾被判定失联、租约已被撤销/重授 -> 问租约服务端
    //      任何一条不过都直接放弃，绝不产生物理动作。
    if (goal->epoch < last_epoch_) {
      result->success = false;
      result->error_code = 7;
      result->error_detail = "lease_superseded_locally";
      RCLCPP_WARN(get_logger(), "[%s] %s 放弃执行：epoch %u 落后于本地已见 %u",
                  robot_id_.c_str(), goal->skill_name.c_str(), goal->epoch, last_epoch_);
      locks_->release(owner);
      safe_abort(gh, result);
      return;
    }
    const std::string lease_err = validate_lease(goal->lease_id, goal->epoch);
    if (!lease_err.empty()) {
      result->success = false;
      result->error_code = 7;
      result->error_detail = "lease_invalid: " + lease_err;
      RCLCPP_WARN(get_logger(), "[%s] %s 放弃执行：租约已失效（%s）",
                  robot_id_.c_str(), goal->skill_name.c_str(), lease_err.c_str());
      locks_->release(owner);
      safe_abort(gh, result);
      return;
    }
    // 复核通过才提交 epoch 下限（check-then-commit）：
    // 这样伪造的超大 epoch 顶不高这台车的门槛，避免拒绝服务。
    {
      std::lock_guard<std::mutex> lk(epoch_mtx_);
      if (goal->epoch > last_epoch_) {
        last_epoch_ = goal->epoch;
      }
    }

    // 1.6) 幂等：同一张租约只允许产生一次物理动作。
    //      复核只能把重复窗口压到几十毫秒，这里才让它真正归零。
    if (spec.idempotent && !goal->lease_id.empty()) {
      std::lock_guard<std::mutex> lk(idem_mtx_);
      auto it = executed_.find(goal->lease_id);
      if (it != executed_.end()) {
        result->success = true;
        result->error_code = 0;
        result->effects_json = it->second;
        RCLCPP_WARN(get_logger(), "[%s] %s 重复调用同一张租约，直接返回上次结果（幂等）",
                    robot_id_.c_str(), goal->skill_name.c_str());
        locks_->release(owner);
        safe_succeed(gh, result);
        return;
      }
    }

    // 1.7) 登记为"执行中的租约"，让续租定时器照看它
    if (!goal->lease_id.empty()) {
      std::lock_guard<std::mutex> lk(active_lease_mtx_);
      ActiveLease info;
      info.epoch = goal->epoch;
      info.object_id = goal->object_id;
      // goal 没带 TTL 时退回参数值，保证老客户端也能工作
      info.ttl = goal->ttl_sec > 0.0F ? static_cast<double>(goal->ttl_sec)
                                      : ttl_assumed_sec_;
      info.last_renew = now().seconds();
      active_leases_[goal->lease_id] = info;
    }

    SkillContext ctx;
    ctx.robot_id = robot_id_;
    ctx.skill_name = goal->skill_name;
    ctx.params_json = goal->params_json;
    ctx.lease_id = goal->lease_id;
    ctx.mission_id = goal->mission_id;
    ctx.node_id = goal->node_id;
    ctx.target_pose = goal->target_pose;
    ctx.target_xy = goal->target_xy;
    ctx.object_id = goal->object_id;
    ctx.epoch = goal->epoch;
    ctx.priority = goal->priority;
    ctx.cancel = token;
    ctx.feedback = [gh](float progress, const std::string & state) {
      auto fb = std::make_shared<ExecuteSkill::Feedback>();
      fb->progress = progress;
      fb->state = state;
      gh->publish_feedback(fb);
    };

    // 1.9) 物体持有权：grasp 前必须拿到，否则两台车可能同时抓同一个箱子。
    //      这与租约是两级独占：租约管"这个节点归谁执行"，这里管"这个物体归谁持有"。
    if (!ctx.object_id.empty() && ctx.skill_name == "grasp") {
      std::string oerr;
      const double ttl = goal->ttl_sec > 0.0F ? static_cast<double>(goal->ttl_sec)
                                              : ttl_assumed_sec_;
      if (!acquire_object(ctx.object_id, ctx.lease_id, ctx.epoch, ttl, oerr)) {
        result->success = false;
        result->error_code = 9;               // 9 = OBJECT_BUSY
        result->error_detail = "object_unavailable: " + oerr;
        RCLCPP_WARN(get_logger(), "[%s] %s 放弃执行：拿不到物体 %s（%s）",
                    robot_id_.c_str(), ctx.skill_name.c_str(),
                    ctx.object_id.c_str(), oerr.c_str());
        locks_->release(owner);
        safe_abort(gh, result);
        return;
      }
      {
        std::lock_guard<std::mutex> lk(held_object_mtx_);
        held_objects_[ctx.object_id] = ctx.epoch;
      }
    }

    // 2) 执行（无论成败都必须释放资源）
    ++active_goals_;
    try {
      result->effects_json = run(ctx);
      result->success = true;
      result->error_code = 0;
      // 放下的动作成功后立刻交还物体持有权（物体停在落点）
      if (!ctx.object_id.empty() && ctx.skill_name == "release") {
        release_object(ctx.object_id, ctx.epoch);
        std::lock_guard<std::mutex> lk(held_object_mtx_);
        held_objects_.erase(ctx.object_id);
      }
    } catch (const std::exception & e) {
      result->success = false;
      result->error_code = 4;
      result->error_detail = e.what();
    }
    --active_goals_;
    locks_->release(owner);

    if (result->success && spec.idempotent && !goal->lease_id.empty()) {
      std::lock_guard<std::mutex> lk(idem_mtx_);
      executed_[goal->lease_id] = result->effects_json;
    }

    if (token->load() || gh->is_canceling()) {
      result->success = false;
      result->error_code = 5;
      result->error_detail = "canceled";
      safe_canceled(gh, result);
    } else {
      safe_succeed(gh, result);
    }
  }).detach();
}

/// 申请物体持有权。位置随申请一起上报（世界服务用它记"东西在哪"）。
bool SkillServer::acquire_object(const std::string & object_id, const std::string & lease_id,
                                 uint32_t epoch, double ttl, std::string & err) {
  if (!acquire_object_client_->service_is_ready()) {
    // 世界服务没起：按"降级放行"处理，并告警 —— 否则单机演示会因缺一个节点而全挂。
    RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 5000,
                         "世界服务不可达，物体持有权检查跳过");
    return true;
  }
  auto req = std::make_shared<etos_interfaces::srv::AcquireObject::Request>();

  req->token = auth_token_;
  req->object_id = object_id;
  req->robot_id = robot_id_;
  req->lease_id = lease_id;
  req->epoch = epoch;
  req->ttl_sec = ttl;
  // 上报物体位置：拿起时物体就在车当前位置；若目标点位已知则记点位名
  const auto here = sim_pose();
  req->x = here.first;
  req->y = here.second;
  req->pose_name = "";
  {
    std::lock_guard<std::mutex> lk(validate_mtx_);
    auto fut = acquire_object_client_->async_send_request(req);
    auto sf = fut.future.share();
    pending_object_acquires_.keep(sf);   // 超时也不丢（见 etos_interfaces/future_bag.hpp）
    if (sf.wait_for(std::chrono::milliseconds(
            static_cast<int>(lease_check_timeout_ms_))) != std::future_status::ready) {
      err = "object_service_timeout";
      return false;
    }
    auto resp = sf.get();
    if (!resp->granted) {
      err = resp->reason + (resp->holder_robot.empty() ? "" : ":" + resp->holder_robot);
      return false;
    }
  }
  return true;
}

void SkillServer::release_object(const std::string & object_id, uint32_t epoch) {
  if (!release_object_client_->service_is_ready()) {
    return;
  }
  auto req = std::make_shared<etos_interfaces::srv::ReleaseObject::Request>();

  req->token = auth_token_;
  req->object_id = object_id;
  req->robot_id = robot_id_;
  req->epoch = epoch;
  // 落点：技能当前所在位置（release 执行时它就在落点）
  const auto here = sim_pose();
  req->x = here.first;
  req->y = here.second;
  req->pose_name = "";
  // 不等结果，但 future 必须登记（同 acquire：晚到的响应不能抛到 executor 线程）。
  pending_object_releases_.keep(
      release_object_client_->async_send_request(req).future.share());
}

std::string SkillServer::run(const SkillContext & ctx) {
  auto it = impls_.find(ctx.skill_name);
  if (it == impls_.end()) {
    throw std::runtime_error("no impl for skill " + ctx.skill_name);
  }
  RCLCPP_INFO(get_logger(), "[%s] 开始执行 %s", robot_id_.c_str(), ctx.skill_name.c_str());
  return it->second(ctx);
}


}  // namespace etos_skill
