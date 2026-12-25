// 多机任务调度器（M3）：合同网拍卖 + 并行 DAG + 故障重分配。
//
// 三个关键机制：
//   1. **合同网拍卖**：调度器不自己算"谁最合适"，而是广播询价，各机器人按
//      自己的技能/距离/负载/电量出价，最低价中标。加一台车不用改调度器。
//   2. **租约**：中标后向租约服务端申请执行权，拿到唯一的 epoch。
//      epoch 不再由执行器自己发号 —— 这是 M2 踩坑后的修正。
//   3. **故障重分配**：节点失败或机器人死亡时，把该机器人拉黑重新拍卖，
//      最多重试 max_reassign 次。租约保证同一个节点不会被执行两次。
//
// 并行策略：DAG 里互不依赖的节点同时下发（每个节点一个线程），有依赖的等前驱完成。

#include <algorithm>
#include <atomic>
#include <chrono>
#include <deque>
#include <future>
#include <map>
#include <memory>
#include <mutex>
#include <set>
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
#include "etos_interfaces/msg/robot_status.hpp"
#include "etos_interfaces/srv/acquire_lease.hpp"
#include "etos_interfaces/srv/compile_mission.hpp"
#include "etos_interfaces/srv/release_lease.hpp"
#include "etos_interfaces/srv/query_object.hpp"
#include "etos_interfaces/srv/request_bid.hpp"

// JSON 转义统一在 etos_interfaces/json.hpp（早期这里是各自的一份 jq 实现）
using etos_interfaces::json::jq;

using namespace std::chrono_literals;

// JSON 转义统一在 etos_interfaces/json.hpp（早期这里是各自的一份实现）

namespace {

// 同 skill_server：进程关闭时 goal handle 可能已失效，rclcpp_action 会抛
// "Asked to publish result for goal that does not exist"，而调度器的工作线程
// 没人接 → terminate（实测崩过）。统一兜底：关闭中/已终结/异常都安静返回。
template<typename Gh, typename Res>
void gh_succeed(const Gh & gh, const Res & res) {
  if (!gh || !rclcpp::ok() || !gh->is_active()) return;
  try {
    gh->succeed(res);
  } catch (const std::exception &) {
  }
}

template<typename Gh, typename Res>
void gh_abort(const Gh & gh, const Res & res) {
  if (!gh || !rclcpp::ok() || !gh->is_active()) return;
  try {
    gh->abort(res);
  } catch (const std::exception &) {
  }
}

}  // namespace

class Scheduler : public rclcpp::Node {
 public:
  using ExecuteMission = etos_interfaces::action::ExecuteMission;
  using ExecuteSkill = etos_interfaces::action::ExecuteSkill;
  using MissionGoalHandle = rclcpp_action::ServerGoalHandle<ExecuteMission>;
  using RequestBid = etos_interfaces::srv::RequestBid;

  Scheduler() : rclcpp::Node("etos_scheduler") {
    compile_service_ = declare_parameter<std::string>("compile_service", "/compile_mission");
    // 鉴权：与租约服务端/物体世界共享的令牌（为空则不带 token，服务端也就不会启用鉴权）
    auth_token_ = declare_parameter<std::string>("auth_token", std::getenv("ETOS_AUTH_TOKEN") ? std::getenv("ETOS_AUTH_TOKEN") : "");
    acquire_service_ = declare_parameter<std::string>("acquire_lease", "/acquire_lease");
    release_service_ = declare_parameter<std::string>("release_lease", "/release_lease");
    max_reassign_ = declare_parameter<int>("max_reassign", 2);
    skill_timeout_ = declare_parameter<double>("skill_timeout_sec", 8.0);
    compile_timeout_ = declare_parameter<double>("compile_timeout_sec", 30.0);
    lease_ttl_ = declare_parameter<double>("lease_ttl_sec", 60.0);
    heartbeat_timeout_ = declare_parameter<double>("heartbeat_timeout_sec", 2.5);

    compile_client_ = create_client<etos_interfaces::srv::CompileMission>(compile_service_);
    acquire_client_ = create_client<etos_interfaces::srv::AcquireLease>(acquire_service_);
    release_client_ = create_client<etos_interfaces::srv::ReleaseLease>(release_service_);
    query_object_client_ =
        create_client<etos_interfaces::srv::QueryObject>("/query_object");
    events_pub_ = create_publisher<etos_interfaces::msg::MissionEvent>("/etos/events", 200);

    heartbeat_sub_ = create_subscription<etos_interfaces::msg::RobotStatus>(
        "/etos/heartbeat", 50, [this](etos_interfaces::msg::RobotStatus::ConstSharedPtr msg) {
          std::lock_guard<std::mutex> lk(mtx_);
          RobotInfo & info = robots_[msg->robot_id];
          info.robot_id = msg->robot_id;
          info.alive = true;
          info.battery = msg->battery;
          info.skills = std::set<std::string>(msg->skills.begin(), msg->skills.end());
          info.active_goals = msg->active_goals;
          info.last_seen = now().seconds();
        });

    server_ = rclcpp_action::create_server<ExecuteMission>(
        this, "~/dispatch_mission",
        [](const rclcpp_action::GoalUUID &, std::shared_ptr<const ExecuteMission::Goal>) {
          return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
        },
        [](std::shared_ptr<MissionGoalHandle>) {
          return rclcpp_action::CancelResponse::ACCEPT;
        },
        [this](std::shared_ptr<MissionGoalHandle> gh) {
          // 同样兜住异常：detached 线程里抛异常 = 进程 terminate
          std::thread([this, gh]() {
            try {
              dispatch(gh);
            } catch (const std::exception & e) {
              RCLCPP_ERROR(get_logger(), "任务分发异常: %s", e.what());
            }
          }).detach();
        });

    // 定期把心跳超时的机器人标记为失联（租约服务端也会做，这里做一份用于询价过滤）
    liveness_timer_ = create_wall_timer(500ms, [this]() {
      std::lock_guard<std::mutex> lk(mtx_);
      const double t = now().seconds();
      for (auto & [id, info] : robots_) {
        if (info.alive && (t - info.last_seen) > heartbeat_timeout_) {
          info.alive = false;
          RCLCPP_ERROR(get_logger(), "机器人 %s 失联，后续拍卖将排除它", id.c_str());
        }
      }
    });

    RCLCPP_INFO(get_logger(), "调度器就绪（合同网拍卖）");
  }

 private:
  struct RobotInfo {
    std::string robot_id;
    bool alive{false};
    float battery{1.0F};
    std::set<std::string> skills;
    uint32_t active_goals{0};
    double last_seen{0.0};
  };

  // ---------------------------------------------------------------- 工具
  /// 立刻把某台车标记为"失联"。
  ///
  /// 什么时候用：它刚刚**没能响应一次派活**（技能超时 / action 不可达）——
  /// 那已经是"它不在线"的直接证据，不该再等 6 秒心跳超时。
  ///
  /// 为什么安全：如果它其实还活着，下一帧心跳（200ms 一跳）会把它重新标回 alive；
  /// 只有**真的死了**（不再发心跳）才会保持失联。少了这 6 秒等待，
  /// 物体接管的重规划才有机会在重试次数用完之前触发（实测：等超时就来不及了）。
  void mark_robot_lost(const std::string & robot_id, const std::string & why) {
    std::lock_guard<std::mutex> lk(mtx_);
    auto & info = robots_[robot_id];
    if (info.alive) {
      RCLCPP_ERROR(get_logger(), "机器人 %s 未响应（%s），立即标记失联",
                   robot_id.c_str(), why.c_str());
    }
    info.alive = false;
  }

  void emit(const std::string & mission, const std::string & node, const std::string & robot,
            const std::string & type, const std::string & detail) {
    etos_interfaces::msg::MissionEvent ev;
    ev.mission_id = mission;
    ev.node_id = node;
    ev.robot_id = robot;
    ev.event_type = type;
    ev.detail_json = detail;
    ev.stamp = now();
    events_pub_->publish(ev);
  }

  bool compile(const std::string & instruction, etos_interfaces::msg::TaskGraph & out,
               std::string & err) {
    if (!compile_client_->wait_for_service(5s)) {
      err = "compiler service unavailable";
      return false;
    }
    auto req = std::make_shared<etos_interfaces::srv::CompileMission::Request>();
    req->instruction = instruction;
    auto f = compile_client_->async_send_request(req);
    // .share() 会转移所有权：先拿到 shared_future，登记 + 等待/取值都用它。
    auto sf = f.future.share();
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

  bool acquire_lease(const std::string & mission, const std::string & node,
                     const std::string & robot, std::string & lease_id, uint32_t & epoch,
                     std::string & err) {
    if (!acquire_client_->wait_for_service(3s)) {
      err = "lease server unavailable";
      return false;
    }
    auto req = std::make_shared<etos_interfaces::srv::AcquireLease::Request>();

    req->token = auth_token_;
    req->mission_id = mission;
    req->node_id = node;
    req->robot_id = robot;
    req->ttl_sec = lease_ttl_;
    auto f = acquire_client_->async_send_request(req);
    auto sf = f.future.share();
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
    if (lease_id.empty()) return;
    // 这里以前是 fire-and-forget（丢掉 future），并发一多 rclcpp 会抛
    // "client will not receive response"，而这个工作线程没人接异常 -> 整个进程 terminate。
    // 现在：持有 future（保证请求和响应一一对应），并串行化发送。
    std::lock_guard<std::mutex> lk(lease_mtx_);
    // 清掉已经完成的，只保留在飞的
    pending_releases_.erase(
        std::remove_if(pending_releases_.begin(), pending_releases_.end(),
                       [](const rclcpp::Client<etos_interfaces::srv::ReleaseLease>::SharedFuture & f) {
                         return f.wait_for(std::chrono::seconds(0)) == std::future_status::ready;
                       }),
        pending_releases_.end());
    if (!release_client_->service_is_ready()) return;
    auto req = std::make_shared<etos_interfaces::srv::ReleaseLease::Request>();

    req->token = auth_token_;
    req->lease_id = lease_id;
    // 显式 .future.share()：async_send_request 返回 FutureAndRequestId，
    // 直接隐式转成 SharedFuture 已被 rclcpp 标记 deprecated（-Wall -Wextra 下会告警）。
    pending_releases_.push_back(release_client_->async_send_request(req).future.share());
  }

  // ---------------------------------------------------------------- 拍卖
  struct Bid {
    std::string robot_id;
    float cost{0.0F};
    bool feasible{false};
    std::string reason;
  };

  rclcpp::Client<RequestBid>::SharedPtr bid_client_for(const std::string & robot) {
    std::lock_guard<std::mutex> lk(clients_mtx_);
    auto it = bid_clients_.find(robot);
    if (it != bid_clients_.end()) return it->second;
    auto client = create_client<RequestBid>("/" + robot + "/request_bid");
    bid_clients_[robot] = client;
    return client;
  }

  rclcpp_action::Client<ExecuteSkill>::SharedPtr skill_client_for(const std::string & robot) {
    std::lock_guard<std::mutex> lk(clients_mtx_);
    auto it = skill_clients_.find(robot);
    if (it != skill_clients_.end()) return it->second;
    auto client = rclcpp_action::create_client<ExecuteSkill>(
        this, "/" + robot + "/execute_skill");
    skill_clients_[robot] = client;
    return client;
  }

  /// 合同网：向所有可行机器人询价，返回最低价。
  bool auction(const etos_interfaces::msg::TaskNode & node, const std::set<std::string> & exclude,
               Bid & winner, std::string & detail, const std::string & mission = "") {
    std::vector<std::string> candidates;
    // (机器人, 原因)：能力不足 / 不能完成整条亲和链 —— 都会上报成 bid_skipped
    std::vector<std::pair<std::string, std::string>> skipped;
    // 亲和性：同一物体操作链必须由同一台车执行。
    // 否则会出现「没拿箱子的车跑到门口」—— 它赢了 navigate_to(door)，箱子还在原车上。
    std::string bound;
    if (!node.affinity.empty()) {
      std::lock_guard<std::mutex> lk(mtx_);
      auto it = affinity_owner_.find(affinity_key(mission, node.affinity));
      if (it != affinity_owner_.end()) bound = it->second;
    }
    // 这条亲和链需要的全部技能（由派发前从任务图里统计，见 affinity_chain_skills_）
    std::set<std::string> required;
    if (!node.affinity.empty() && bound.empty()) {
      std::lock_guard<std::mutex> lk(mtx_);
      auto it = affinity_chain_skills_.find(affinity_key(mission, node.affinity));
      if (it != affinity_chain_skills_.end()) required = it->second;
    }
    {
      std::lock_guard<std::mutex> lk(mtx_);
      for (const auto & [id, info] : robots_) {
        if (!info.alive) continue;
        if (info.skills.count(node.skill_name) == 0) {
          // 记下来：这类"被静默排除"的车原先在事件流里完全看不到，
          // 现场只看到它不动，容易误以为它卡住了。可视化据此把它闪黄。
          //
          // 注意：能力检查必须**放在亲和性绑定之前**。否则像"搬运链"这种
          // 从第一个节点起就被绑定给同一台车的任务，其余车根本走不到这里，
          // 事件流里永远没有 bid_skipped —— 现场就看不到"没机械臂的车竞选失败"
          // 的黄闪（实测踩过）。上报能力不足只是给可视化用，不改变选择结果。
          if (exclude.count(id) == 0) skipped.emplace_back(id, "no_capability");
          continue;
        }
        if (exclude.count(id)) continue;
        if (!bound.empty() && id != bound) continue;   // 已绑定给别的车
        // 还没定这条亲和链的车时：只让"能完成整条链"的车中标。
        // 为什么必须这样（2026-12 用户实测）：链的第一台车是按单节点代价选的，
        // 结果"没有机械臂的车"赢了 navigate_to，整条搬运链就被绑到它身上，
        // 到 grasp 必然 carrier_lost；重规划再找车时又受绑定限制 → 直接失败。
        // 实测那次的失败链：robot_c 中标 n1 → n3 grasp carrier_lost →
        // recover_nav: auction failed: no_feasible_bid → mission_failed。
        if (bound.empty() && !required.empty()) {
          bool chain_ok = true;
          for (const auto & s : required) {
            if (info.skills.count(s) == 0) {
              chain_ok = false;
              break;
            }
          }
          if (!chain_ok) {
            if (exclude.count(id) == 0) skipped.emplace_back(id, "no_capability_chain");
            continue;
          }
        }
        candidates.push_back(id);
      }
    }
    // 绑定的车不可用（失联/被排除）时：**不再换车继续这条物体链**，直接失败。
    //
    // 为什么不做"解除绑定换一台车"：物体就在那台车手上，换车执行后续节点
    // （尤其 release）等于"假装搬完了" —— 实测任务会报 success，
    // 但箱子其实还在死车身上没动过。宁可失败，也不能给出假成功。
    //
    // 需要"接力"的场景应当走重规划：重新 detect 找到物体 -> 重新 grasp。
    // 那是调度器改图的能力，当前版本没做，所以这里保守失败。
    if (candidates.empty() && !bound.empty()) {
      emit(mission, node.node_id, bound, "carrier_lost",
           std::string("{\"affinity\":") + jq(node.affinity) +
               ",\"skill\":" + jq(node.skill_name) +
               ",\"reason\":\"object_still_on_dead_carrier\"}");
      RCLCPP_WARN(get_logger(),
                  "亲和组 %s 的绑定车 %s 不可用：物体还在它手上，拒绝换车继续（%s@%s）",
                  node.affinity.c_str(), bound.c_str(),
                  node.skill_name.c_str(), node.node_id.c_str());
      detail = "carrier_lost:" + bound;
      return false;
    }
    for (const auto & [id, why] : skipped) {
      emit(mission, node.node_id, id, "bid_skipped",
           std::string("{\"reason\":") + jq(why) +
               ",\"skill\":" + jq(node.skill_name) + "}");
    }
    if (candidates.empty()) {
      detail = "no_candidate";
      return false;
    }

    std::vector<Bid> bids;
    // 询价没有回音的车：**必须留痕**。早先这里两处 `continue` 是静默的 ——
    // 用户实测遇到"某台车一次价都没报、事件流里却什么都看不到"，
    // 排查很久才定位到它的 /request_bid 服务不可达。静默失败 = 无法排障。
    std::vector<std::pair<std::string, std::string>> no_reply;
    for (const auto & robot : candidates) {
      auto client = bid_client_for(robot);
      if (!client->wait_for_service(1s)) {
        no_reply.emplace_back(robot, "bid_service_unreachable");
        continue;
      }
      auto req = std::make_shared<RequestBid::Request>();
      req->mission_id = "";
      req->node_id = node.node_id;
      req->skill_name = node.skill_name;
      req->params_json = node.params_json;
      req->target_pose = node.target_pose;
      auto f = client->async_send_request(req);
      auto sf = f.future.share();
      pending_bids_.keep(sf);
      if (sf.wait_for(2s) != std::future_status::ready) {
        no_reply.emplace_back(robot, "bid_timeout");
        continue;
      }
      auto resp = sf.get();
      Bid b;
      b.robot_id = robot;
      b.feasible = resp->feasible;
      b.cost = resp->cost;
      b.reason = resp->reason;
      if (b.feasible) bids.push_back(b);
    }
    for (const auto & [robot, why] : no_reply) {
      emit(mission, node.node_id, robot, "bid_skipped",
           std::string("{\"reason\":") + jq(why) +
               ",\"skill\":" + jq(node.skill_name) + "}");
      RCLCPP_WARN(get_logger(), "询价无响应：%s（%s，节点 %s / 技能 %s）",
                  robot.c_str(), why.c_str(), node.node_id.c_str(),
                  node.skill_name.c_str());
    }

    if (bids.empty()) {
      detail = "no_feasible_bid";
      return false;
    }
    std::sort(bids.begin(), bids.end(),
              [](const Bid & a, const Bid & b) { return a.cost < b.cost; });
    winner = bids.front();
    // 记住这台车成为该亲和组的所有者（后续同组节点沿用）
    if (!node.affinity.empty()) {
      std::lock_guard<std::mutex> lk(mtx_);
      affinity_owner_[affinity_key(mission, node.affinity)] = winner.robot_id;
    }

    std::stringstream ss;
    ss << R"({"bids":[)";
    for (size_t i = 0; i < bids.size(); ++i) {
      if (i) ss << ",";
      ss << R"({"robot":")" << bids[i].robot_id << R"(","cost":)" << bids[i].cost << "}";
    }
    ss << R"(],"winner":")" << winner.robot_id << "\"}";
    detail = ss.str();
    return true;
  }

  // ---------------------------------------------------------------- 单节点执行
  struct NodeOutcome {
    bool ok{false};
    std::string robot;
    std::string error;
  };

  /// 查询物体世界状态（持有者/位置）。世界服务不可达时返回 nullptr。
  std::shared_ptr<etos_interfaces::srv::QueryObject::Response> query_object(
      const std::string & object_id) {
    if (!query_object_client_->service_is_ready()) {
      return nullptr;
    }
    auto req = std::make_shared<etos_interfaces::srv::QueryObject::Request>();
    req->object_id = object_id;
    auto fut = query_object_client_->async_send_request(req);
    auto sf = fut.future.share();
    pending_queries_.keep(sf);
    if (sf.wait_for(3s) != std::future_status::ready) {
      return nullptr;
    }
    return sf.get();
  }

  /// carrier 丢失后的最小重规划：到物体所在位置，重新把它拿起来。
  ///
  /// 只做两件事：navigate_to(物体位置) + grasp（复用原物体的颜色）。
  /// 不做"通用改图"——那是更大的工程；这里先保证"东西能被重新拿到"，
  /// 让原节点的后续动作（navigate(door)/release）继续有意义。
  bool recover_object(const std::string & mission,
                      const etos_interfaces::msg::TaskNode & node, std::string & err,
                      bool force_object_lost = false) {
    auto q = query_object(node.object_id);
    if (!q) {
      err = "world_service_unavailable";
      return false;
    }
    if (!q->found) {
      err = "unknown_object";
      return false;
    }
    if (q->held) {
      if (force_object_lost) {
        // 调用方（重试全部失败的那条路）已经**亲眼看到**这台车执行不动了，
        // 不必再等世界服务的持有权 TTL 到期：直接按"掉落"处理。
        RCLCPP_WARN(get_logger(),
                    "物体 %s 仍标记被 %s 持有，但该车已连续执行失败 —— 按掉落处理",
                    node.object_id.c_str(), q->holder_robot.c_str());
      } else {
      // 世界服务可能还标着"被持有"（物体持有权有自己的 TTL，还没到期）。
      // 但调度器**知道**那台车已经失联：这种情况下按"已经掉落"继续恢复，
      // 否则要干等 TTL 到期，甚至直接让任务失败。
      bool holder_alive = false;
      {
        std::lock_guard<std::mutex> lk(mtx_);
        auto it = robots_.find(q->holder_robot);
        holder_alive = it != robots_.end() && it->second.alive;
      }
      if (holder_alive) {
        err = "still_held_by:" + q->holder_robot;
        return false;
      }
      RCLCPP_WARN(get_logger(), "物体 %s 仍标记被 %s 持有，但该车已失联 —— 按掉落处理",
                  node.object_id.c_str(), q->holder_robot.c_str());
      }
    }

    // 0) 先选一台**会抓取**的机器人，再把整组绑给它。
    //    为什么不能先跑导航再绑定：导航可能被"没有机械臂的车"赢走（它便宜），
    //    绑定到它之后，grasp 会被能力过滤掉 -> 无候选 -> 恢复失败（实测踩过）。
    std::string pick;
    {
      std::lock_guard<std::mutex> lk(mtx_);
      for (const auto & [id, info] : robots_) {
        if (!info.alive) continue;
        if (info.skills.count("grasp") == 0) continue;
        pick = id;
        break;
      }
    }
    if (pick.empty()) {
      err = "no_capable_robot";
      return false;
    }
    {
      std::lock_guard<std::mutex> lk(mtx_);
      affinity_owner_[affinity_key(mission, node.affinity)] = pick;
    }
    RCLCPP_WARN(get_logger(), "物体 %s 的恢复任务交给 %s（它会抓取）",
                node.object_id.c_str(), pick.c_str());

    // 1) 导航到物体所在位置：点位名优先，否则用它掉落的坐标。
    //    导航节点也带 affinity，保证"开过去"和"拿起来"是同一台车。
    etos_interfaces::msg::TaskNode nav;
    nav.node_id = node.node_id + "_recover_nav";
    nav.skill_name = "navigate_to";
    nav.params_json = "{}";
    nav.target_pose = q->pose_name;
    if (q->pose_name.empty()) {
      std::ostringstream xy;
      xy << q->x << "," << q->y;
      nav.target_xy = xy.str();
    }
    nav.priority = node.priority;
    nav.affinity = node.affinity;
    emit(mission, node.node_id, "", "recovery_started",
         std::string("{\"object\":") + jq(node.object_id) +
             ",\"at\":" + jq(q->pose_name.empty() ? nav.target_xy : q->pose_name) + "}");
    auto nav_out = run_node(nav, mission);
    if (!nav_out.ok) {
      err = "recover_nav:" + nav_out.error;
      return false;
    }

    // 3) 重新 grasp。参数由 object_id（box:red）推出目标颜色。
    //    说明：这里是调度器**自己合成**恢复节点，属于"不解析业务 JSON"规则的
    //    唯一例外（只是生成一个最小参数，不解析任何外部输入）。
    etos_interfaces::msg::TaskNode grab;
    grab.node_id = node.node_id + "_recover_grasp";
    grab.skill_name = "grasp";
    const auto colon = node.object_id.find(':');
    const std::string color =
        colon == std::string::npos ? "box" : node.object_id.substr(colon + 1);
    grab.params_json = std::string("{\"object\":\"") + color + "\"}";
    grab.priority = node.priority;
    grab.affinity = node.affinity;
    grab.object_id = node.object_id;
    auto grab_out = run_node(grab, mission);
    if (!grab_out.ok) {
      err = "recover_grasp:" + grab_out.error;
      return false;
    }
    emit(mission, node.node_id, grab_out.robot, "object_recovered",
         std::string("{\"object\":") + jq(node.object_id) + "}");
    RCLCPP_WARN(get_logger(), "物体 %s 已由 %s 重新拿起，继续原节点 %s",
                node.object_id.c_str(), grab_out.robot.c_str(),
                node.node_id.c_str());
    return true;
  }

  NodeOutcome run_node(const etos_interfaces::msg::TaskNode & node, const std::string & mission) {
    NodeOutcome out;
    try {
      return run_node_impl(node, mission);
    } catch (const std::exception & e) {
      // 工作线程里抛异常没人接，会直接把整个调度器带崩（真实发生过）。
      // 这里是最后一道兜底：任何异常都只能让"这个节点失败"，不能让"进程死"。
      RCLCPP_ERROR(get_logger(), "节点 %s 执行异常: %s", node.node_id.c_str(), e.what());
      out.ok = false;
      out.error = std::string("exception: ") + e.what();
      emit(mission, node.node_id, "", "node_failed",
           std::string("{\"error\":\"exception\"}"));
      return out;
    }
  }

  NodeOutcome run_node_impl(const etos_interfaces::msg::TaskNode & node,
                            const std::string & mission) {
    NodeOutcome out;
    std::set<std::string> exclude;

    bool recovery_attempted = false;
    // 恢复流程自己合成的节点（n*_recover_grasp / n*_recover_nav）不再触发恢复，
    // 否则会递归。早先用"grasp 节点不恢复"来防递归，副作用是——
    // 车如果死在**抓取阶段**（箱子刚拿到手就被干掉），就没人接手，任务直接失败。
    // 那恰恰是最该接管的场景，所以改成用节点名前缀识别"恢复节点"。
    const bool is_recovery_node =
        node.node_id.find("_recover_") != std::string::npos;

    for (int attempt = 0; attempt <= max_reassign_; ++attempt) {
      // ---- carrier 丢失后的最小重规划 -----------------------------------
      // 每次竞拍前都检查：亲和组的绑定车是不是已经失联？
      // 关键：这个检查必须放在**循环内** —— 放在循环外只在第一次竞拍前看，
      // 那时车还活着；等车死掉、竞拍失败时已经没有机会重规划了（实测踩过）。
      if (!recovery_attempted && !is_recovery_node && !node.affinity.empty() &&
          !node.object_id.empty()) {
        std::string owner;
        bool owner_alive = true;
        {
          std::lock_guard<std::mutex> lk(mtx_);
          auto it = affinity_owner_.find(affinity_key(mission, node.affinity));
          if (it != affinity_owner_.end()) owner = it->second;
          if (!owner.empty()) {
            auto rit = robots_.find(owner);
            owner_alive = rit != robots_.end() && rit->second.alive;
          }
        }
        if (!owner.empty() && !owner_alive) {
          recovery_attempted = true;
          std::string rerr;
          if (!recover_object(mission, node, rerr)) {
            // 能不能"硬失败"取决于这个节点是否真的会改动物体：
            //   grasp / release 拿放物体 —— 恢复不了就只能失败（否则是假成功，见二·十五）；
            //   detect / navigate_to 只是观察与移动 —— 恢复不了也**不该拖死任务**，
            //   退化成"解绑后重新拍卖"（否则一个世界模型里没有的物体就能让巡检整条失败，
            //   实测 demo_ha 就是这样挂的）。
            const bool mutates_object =
                node.skill_name == "grasp" || node.skill_name == "release";
            if (mutates_object) {
              out.ok = false;
              out.error = "object_recovery_failed: " + rerr;
              emit(mission, node.node_id, "", "recovery_failed",
                   std::string("{\"reason\":") + jq(rerr) +
                       ",\"object\":" + jq(node.object_id) + "}");
              return out;
            }
            emit(mission, node.node_id, "", "recovery_skipped",
                 std::string("{\"reason\":") + jq(rerr) +
                     ",\"object\":" + jq(node.object_id) +
                     ",\"skill\":" + jq(node.skill_name) + "}");
            RCLCPP_WARN(get_logger(),
                        "无法恢复物体（%s），但 %s 不改变物体 —— 解绑后重新拍卖",
                        rerr.c_str(), node.skill_name.c_str());
            {
              std::lock_guard<std::mutex> lk(mtx_);
              affinity_owner_.erase(affinity_key(mission, node.affinity));
            }
          }
        }
      }
      Bid winner;
      std::string detail;
      if (!auction(node, exclude, winner, detail, mission)) {
        // 最后一次抢救：如果失败原因是"亲和组的绑定车不可用"，说明我们刚刚
        // 亲自见证了那台车载货失败（技能超时/被排除）。此刻**不能直接放弃** ——
        // 先把物体按"已掉落"处理，让会抓取的车去把它重新拿起来。
        //
        // 为什么需要这一步：世界服务可能还标着"仍被持有"（它的持有权 TTL 还没到期），
        // 而调度器这边的判死（心跳超时 6s）也常常晚于重试次数用尽 ——
        // 实测：载货车被杀后任务直接失败、箱子永远挂在死车身上。
        if (!is_recovery_node && !recovery_attempted &&
            detail.rfind("carrier_lost:", 0) == 0) {
          recovery_attempted = true;
          std::string rerr;
          if (recover_object(mission, node, rerr, /*force_object_lost=*/true)) {
            exclude.clear();          // 换车重试，旧的排除名单不再适用
            continue;
          }
          emit(mission, node.node_id, "", "recovery_failed",
               std::string("{\"reason\":") + jq(rerr) +
                   ",\"object\":" + jq(node.object_id) + "}");
        }
        out.error = "auction failed: " + detail;
        emit(mission, node.node_id, "", "auction_failed", detail);
        return out;
      }
      emit(mission, node.node_id, winner.robot_id, "bid_won", detail);

      std::string lease_id;
      uint32_t epoch = 0;
      std::string err;
      if (!acquire_lease(mission, node.node_id, winner.robot_id, lease_id, epoch, err)) {
        emit(mission, node.node_id, winner.robot_id, "lease_denied",
              std::string("{\"reason\":") + jq(err) + "}");
        exclude.insert(winner.robot_id);
        out.error = err;
        continue;
      }

      // 下发技能
      auto client = skill_client_for(winner.robot_id);
      if (!client->wait_for_action_server(3s)) {
        out.error = "skill server unreachable";
        exclude.insert(winner.robot_id);
        release_lease(lease_id);
        continue;
      }

      ExecuteSkill::Goal goal;
      goal.robot_id = winner.robot_id;
      goal.skill_name = node.skill_name;
      goal.params_json = node.params_json;
      goal.lease_id = lease_id;
      goal.epoch = epoch;
      goal.priority = node.priority;
      goal.target_pose = node.target_pose;
      goal.mission_id = mission;
      goal.node_id = node.node_id;
      goal.object_id = node.object_id;
      goal.target_xy = node.target_xy;
      // 把租约有效期带下去：技能据此按 ttl/3 自适应续租
      goal.ttl_sec = static_cast<float>(lease_ttl_);

      emit(mission, node.node_id, winner.robot_id, "started", node.params_json);

      // 派活就是这一行：把 goal 发到 /<robot>/execute_skill 这个 action 服务上。
      // 显式打一行日志，是因为"任务送到哪了"只能从这里看出来 ——
      // 事件流里 started 只带 robot_id，不带目标 address。
      RCLCPP_INFO(get_logger(),
                  "下发 %s -> /%s/execute_skill（lease=%s epoch=%u）",
                  node.node_id.c_str(), winner.robot_id.c_str(),
                  lease_id.c_str(), epoch);
      auto gh_future = client->async_send_goal(goal);
      pending_goal_sends_.keep(gh_future);   // 动作 future 同样不能丢
      if (gh_future.wait_for(5s) != std::future_status::ready) {
        out.error = "send goal timeout";
        exclude.insert(winner.robot_id);
        release_lease(lease_id);
        continue;
      }
      auto gh = gh_future.get();
      if (!gh) {
        out.error = "goal rejected by skill server";
        exclude.insert(winner.robot_id);
        release_lease(lease_id);
        continue;
      }

      auto res_future = client->async_get_result(gh);
      const auto wait_ms = std::chrono::milliseconds(static_cast<int>(skill_timeout_ * 1000));
      if (res_future.wait_for(wait_ms) != std::future_status::ready) {
        pending_goal_cancels_.keep(client->async_cancel_goal(gh));
        out.error = "skill timeout";
        emit(mission, node.node_id, winner.robot_id, "failed",
             R"({"error":"skill_timeout"})");
        // 没响应就是不在线的直接证据：立即标记失联，别等 6 秒心跳超时。
        // 否则重试次数会用完，物体接管的重规划来不及触发（实测）。
        mark_robot_lost(winner.robot_id, "skill_timeout");

        // 关键：发完取消不能立刻重拍。要等对方"确认停下"再换人，
        // 否则旧车可能还在动，新车已经开始 —— 就是双执行窗口。
        // 等不到就继续（不能无限等，否则整个任务卡死），但会把等待时长记进事件流。
        const auto cancel_start = std::chrono::steady_clock::now();
        bool stopped = false;
        if (res_future.wait_for(std::chrono::seconds(3)) == std::future_status::ready) {
          auto w = res_future.get();
          stopped = (w.code == rclcpp_action::ResultCode::CANCELED);
        }
        const auto waited_stop_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                                        std::chrono::steady_clock::now() - cancel_start)
                                        .count();
        emit(mission, node.node_id, winner.robot_id, "stop_wait",
             std::string("{\"stopped\":") + (stopped ? "true" : "false") +
                 ",\"waited_ms\":" + std::to_string(waited_stop_ms) + "}");

        exclude.insert(winner.robot_id);  // 超时视作该机不可用，换一台
        release_lease(lease_id);
        continue;
      }

      auto wrapped = res_future.get();
      release_lease(lease_id);

      if (wrapped.code == rclcpp_action::ResultCode::SUCCEEDED && wrapped.result &&
          wrapped.result->success) {
        out.ok = true;
        out.robot = winner.robot_id;
        emit(mission, node.node_id, winner.robot_id, "succeeded", wrapped.result->effects_json);
        return out;
      }

      out.error = wrapped.result ? wrapped.result->error_detail : "unknown";
      emit(mission, node.node_id, winner.robot_id, "failed",
            std::string("{\"error\":") + jq(out.error) + "}");
      exclude.insert(winner.robot_id);
    }

    emit(mission, node.node_id, "", "node_failed",
         std::string("{\"error\":") + jq(out.error) + "}");
    return out;
  }

  // ---------------------------------------------------------------- 任务
  void dispatch(std::shared_ptr<MissionGoalHandle> gh) {
    auto goal = gh->get_goal();
    auto fb = std::make_shared<ExecuteMission::Feedback>();
    auto result = std::make_shared<ExecuteMission::Result>();
    const std::string mission = goal->mission_id;

    auto set_phase = [&](const std::string & phase, const std::string & node, float p) {
      fb->phase = phase;
      fb->active_node = node;
      fb->progress = p;
      gh->publish_feedback(fb);
    };

    etos_interfaces::msg::TaskGraph graph = goal->graph;
    if (graph.nodes.empty()) {
      set_phase("parsing", "", 0.02F);
      emit(mission, "", "", "parse_start", "{}");
      std::string err;
      if (!compile(goal->instruction, graph, err)) {
        emit(mission, "", "", "parse_failed", std::string("{\"error\":") + jq(err) + "}");
        result->success = false;
        result->report_json =
            std::string("{\"stage\":\"parse\",\"error\":") + jq(err) + "}";
        gh_abort(gh, result);
        return;
      }
      emit(mission, "", "", "parse_ok", "{}");
    }

    const size_t n = graph.nodes.size();
    std::map<std::string, size_t> idx;
    for (size_t i = 0; i < n; ++i) idx[graph.nodes[i].node_id] = i;

    // 统计每条亲和链需要的技能集合：拍卖时据此只让"能完成整条链"的车中标。
    // 背景（用户实测）：链的第一台车按单节点代价选，没机械臂的车赢了 navigate_to，
    // 整条链被绑到它身上，到 grasp 必然 carrier_lost，重规划又受绑定限制 → 任务失败。
    {
      std::lock_guard<std::mutex> lk(mtx_);
      for (const auto & nd : graph.nodes) {
        if (nd.affinity.empty()) continue;
        affinity_chain_skills_[affinity_key(mission, nd.affinity)].insert(nd.skill_name);
      }
    }

    std::vector<int> state(n, 0);  // 0=pending 1=running 2=done 3=failed
    std::vector<std::string> assigned(n);
    size_t done = 0;
    bool failed = false;

    while (done < n && !failed) {
      if (gh->is_canceling()) {
        result->success = false;
        result->report_json = R"({"stage":"executing","error":"canceled"})";
        gh_abort(gh, result);
        return;
      }

      std::vector<size_t> ready;
      for (size_t i = 0; i < n; ++i) {
        if (state[i] != 0) continue;
        bool deps_ok = true;
        for (const auto & d : graph.nodes[i].depends_on) {
          if (state[idx[d]] != 2) {
            deps_ok = false;
            break;
          }
        }
        if (deps_ok) ready.push_back(i);
      }

      if (ready.empty()) {
        result->success = false;
        result->report_json = R"({"stage":"graph","error":"deadlock_or_cycle"})";
        gh_abort(gh, result);
        return;
      }

      // 按优先级降序、其次按截止时间升序排一下就绪节点。
      // 为什么需要：机器人数量有限时，谁先被拍卖决定了谁能先拿到资源。
      // 早先按拓扑序（等于图里的书写顺序）下发，priority/deadline 形同虚设。
      std::stable_sort(ready.begin(), ready.end(), [&graph](size_t a, size_t b) {
        const auto & na = graph.nodes[a];
        const auto & nb = graph.nodes[b];
        if (na.priority != nb.priority) return na.priority > nb.priority;
        // deadline_sec 为 0 表示没设，排在最后
        const float da = na.deadline_sec > 0.0F ? na.deadline_sec : 1e9F;
        const float db = nb.deadline_sec > 0.0F ? nb.deadline_sec : 1e9F;
        return da < db;
      });

      // 互不依赖的节点并行下发
      std::vector<std::future<NodeOutcome>> futures;
      for (auto i : ready) {
        state[i] = 1;
        futures.push_back(std::async(std::launch::async, [this, &graph, i, &mission]() {
          return run_node(graph.nodes[i], mission);
        }));
      }

      for (size_t k = 0; k < futures.size(); ++k) {
        auto outcome = futures[k].get();
        const size_t i = ready[k];
        if (outcome.ok) {
          state[i] = 2;
          assigned[i] = outcome.robot;
          ++done;
        } else {
          state[i] = 3;
          failed = true;
        }
      }
      set_phase("executing", "", static_cast<float>(done) / static_cast<float>(n));
    }

    std::stringstream report;
    report << R"({"mission_id":")" << mission << R"(","nodes":[)";
    for (size_t i = 0; i < n; ++i) {
      if (i) report << ",";
      report << R"({"id":")" << graph.nodes[i].node_id << R"(","skill":")"
             << graph.nodes[i].skill_name << R"(","robot":")" << assigned[i] << R"(","ok":)"
             << (state[i] == 2 ? "true" : "false") << "}";
    }
    report << "]}";

    result->success = !failed;
    result->report_json = report.str();
    set_phase("done", "", 1.0F);
    emit(mission, "", "", result->success ? "mission_succeeded" : "mission_failed", report.str());
    if (result->success) {
      gh_succeed(gh, result);
    } else {
      gh_abort(gh, result);
    }
  }

  // ---------------------------------------------------------------- 成员
  std::string compile_service_;
  std::string acquire_service_;
  std::string release_service_;
  int max_reassign_{2};
  double skill_timeout_{8.0};
  double compile_timeout_{30.0};
  double lease_ttl_{60.0};
  double heartbeat_timeout_{2.5};

  std::mutex mtx_;
  std::map<std::string, RobotInfo> robots_;
  /// 亲和组 -> 当前负责的机器人（同一物体的操作链绑定同一台车）
  // 亲和组绑定：key = "任务id|亲和组" —— **必须带任务维度**。
  // 亲和标签是「按计划编号」的（obj1/obj2…），不同任务会重名；
  // 早先只用标签作键，上一幕的绑定会被下一幕继承，把搬运链钉在错误的
  // 车上（实测：demo_carry 在 room_c 就把箱子"拿"起来了，5 轮压测全挂）。
  /// 鉴权令牌（与租约服务端共享；为空=不启用）
  std::string auth_token_;
  std::map<std::string, std::string> affinity_owner_;
  /// 每个亲和组需要的全部技能（派发前从任务图统计）：用于"只让能完成整条链的车中标"。
  std::map<std::string, std::set<std::string>> affinity_chain_skills_;
  static std::string affinity_key(const std::string & mission,
                                 const std::string & tag) {
    return mission + "|" + tag;
  }

  std::mutex clients_mtx_;
  std::map<std::string, rclcpp::Client<RequestBid>::SharedPtr> bid_clients_;
  std::map<std::string, rclcpp_action::Client<ExecuteSkill>::SharedPtr> skill_clients_;

  rclcpp::Client<etos_interfaces::srv::CompileMission>::SharedPtr compile_client_;
  rclcpp::Client<etos_interfaces::srv::AcquireLease>::SharedPtr acquire_client_;
  rclcpp::Client<etos_interfaces::srv::ReleaseLease>::SharedPtr release_client_;
  /// 物体世界状态：carrier 丢失后据此重规划（去哪儿把东西拿起来）
  rclcpp::Client<etos_interfaces::srv::QueryObject>::SharedPtr query_object_client_;
  std::mutex lease_mtx_;
  std::vector<rclcpp::Client<etos_interfaces::srv::ReleaseLease>::SharedFuture>
      pending_releases_;
  // 在飞请求的 future 收集器：超时也不能丢（见 etos_interfaces/future_bag.hpp）。
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::CompileMission>>
      pending_compiles_;
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::AcquireLease>>
      pending_acquires_;
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::RequestBid>>
      pending_bids_;
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::QueryObject>>
      pending_queries_;
  // 动作客户端的 future（send_goal / cancel_goal）：rclcpp_action 内部也走 service，
  // 丢掉它们同样会在 executor 线程抛 "client will not receive response" → terminate。
  etos_interfaces::FutureBagOf<
      std::shared_future<rclcpp_action::Client<ExecuteSkill>::GoalHandle::SharedPtr>>
      pending_goal_sends_;
  etos_interfaces::FutureBagOf<
      std::shared_future<rclcpp_action::Client<ExecuteSkill>::CancelResponse::SharedPtr>>
      pending_goal_cancels_;
  rclcpp::Publisher<etos_interfaces::msg::MissionEvent>::SharedPtr events_pub_;
  rclcpp::Subscription<etos_interfaces::msg::RobotStatus>::SharedPtr heartbeat_sub_;
  rclcpp_action::Server<ExecuteMission>::SharedPtr server_;
  rclcpp::TimerBase::SharedPtr liveness_timer_;
};

int main(int argc, char ** argv) {
  rclcpp::init(argc, argv);
  auto node = std::make_shared<Scheduler>();
  rclcpp::executors::MultiThreadedExecutor exec(rclcpp::ExecutorOptions(), 6);
  exec.add_node(node);
  exec.spin();
  rclcpp::shutdown();
  return 0;
}
