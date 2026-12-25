#pragma once

#include <atomic>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include <rclcpp/rclcpp.hpp>
#include <rclcpp_action/rclcpp_action.hpp>

#include "etos_interfaces/action/execute_skill.hpp"
#include "etos_interfaces/msg/mission_event.hpp"
#include "etos_interfaces/msg/robot_status.hpp"
#include "etos_interfaces/msg/resource_state.hpp"
#include "etos_interfaces/msg/skill_manifest.hpp"
#include "etos_interfaces/msg/skill_manifest_array.hpp"
#include "etos_interfaces/srv/renew_lease.hpp"
#include "etos_interfaces/srv/acquire_object.hpp"
#include "etos_interfaces/srv/release_object.hpp"
#include "etos_interfaces/srv/request_bid.hpp"
#include "etos_interfaces/srv/validate_lease.hpp"
#include "future_bag.hpp"
#include "etos_skill/resource_manager.hpp"

namespace etos_skill {

using ExecuteSkill = etos_interfaces::action::ExecuteSkill;
using GoalHandle = rclcpp_action::ServerGoalHandle<ExecuteSkill>;

/// 取消令牌：技能内部用它感知"已被要求停止"。
///
/// 为什么不用 `gh->is_canceling()`：那要等取消请求走完 DDS 往返才置位，
/// 而且技能拿不到"底层驱动已经停了吗"。用一个独立的原子标志，
/// on_cancel 一进来就置位，技能在自己的循环里立刻能看到。
using CancelToken = std::shared_ptr<std::atomic<bool>>;

/// 一次技能调用的完整上下文。把该带的信息一次给全，
/// 避免技能实现去解析 lease_id 字符串（那是拼接出来的，别当契约用）。
struct SkillContext {
  std::string robot_id;
  std::string skill_name;
  std::string params_json;
  std::string lease_id;
  std::string mission_id;
  std::string node_id;
  std::string target_pose;
  /// 目标坐标 "x,y"（空=按 target_pose 点位名导航）。物体掉在半路时用它。
  std::string target_xy;
  /// 本节点操作的物体（空=不涉及）。grasp 前要向世界服务申请持有权。
  std::string object_id;
  uint32_t epoch{0};
  uint8_t priority{0};
  CancelToken cancel;
  /// 上报进度。技能不需要拿到 GoalHandle，只调这个回调即可。
  std::function<void(float progress, const std::string & state)> feedback;
};

/// 技能声明。一个机器人"会做什么"的完整描述。
struct SkillSpec {
  std::string name;
  std::string version{"1.0.0"};
  std::string params_schema_json{"{}"};
  std::vector<std::string> preconditions;
  std::vector<std::string> effects;
  std::vector<std::string> resource_locks;
  float base_cost{1.0F};
  float timeout_sec{30.0F};
  /// 同一张租约只允许产生一次物理动作（默认开）。
  /// 这是"恰好一次"的最后一道：复核只能把窗口压到几十毫秒，
  /// 真正幂等要靠"这张租约干过就不再干"。
  bool idempotent{true};
  /// 底层停止钩子：收到取消时立刻调用它把硬件停下
  /// （导航场景是 Nav2 的 cancel，舵机场景是停止/抱闸）。
  /// 没设就只置取消令牌，由技能自己在循环里退出。
  std::function<void()> stop_hook;
};

/// 技能实现。返回 effects_json；抛异常表示失败。
/// params_json 原样透传 —— C++ 侧不解析业务 JSON，解析由 Python 编译器负责。
using SkillFn = std::function<std::string(const SkillContext & ctx)>;

class SkillServer : public rclcpp::Node {
 public:
  SkillServer(const std::string & node_name, const std::string & robot_id);

  void add_skill(const SkillSpec & spec, SkillFn fn);

  void publish_manifest();
  /// 只在内容变化时上报能力清单（电量变化 / 技能集变化）。
  /// 2s 无脑重发会制造无效流量；但要留一个慢速兜底，否则后加入的调度器发现不到。
  void maybe_publish_manifest();
  void publish_heartbeat();

  const std::string & robot_id() const { return robot_id_; }

  /// 仿真位姿。真实机器人上由 odom 提供，这里由技能自己更新，供可视化消费。
  std::pair<double, double> sim_pose() const;
  void set_sim_pose(double x, double y);
  bool lookup_pose(const std::string & pose_id, double & x, double & y) const;

 private:
  void on_request_bid(
      const std::shared_ptr<etos_interfaces::srv::RequestBid::Request> req,
      std::shared_ptr<etos_interfaces::srv::RequestBid::Response> res);
  std::string validate_lease(const std::string & lease_id, uint32_t epoch);
  double pose_distance(const std::string & target_pose) const;
  static bool parse_xy(const std::string & s, double & x, double & y);

  rclcpp_action::GoalResponse on_goal(
      const rclcpp_action::GoalUUID & uuid,
      std::shared_ptr<const ExecuteSkill::Goal> goal);
  rclcpp_action::CancelResponse on_cancel(std::shared_ptr<GoalHandle> goal_handle);
  void on_accepted(std::shared_ptr<GoalHandle> goal_handle);
  std::string run(const SkillContext & ctx);
  void publish_lock_state();

  /// 排队与执行期间的心跳上报（事件流里能看到"等了多久"）
  void emit_event(const std::string & mission_id, const std::string & node_id,
                  const std::string & type, const std::string & detail);
  /// 执行期间自动续租，避免长任务被 TTL 误回收
  void renew_active_leases();
  static std::string uuid_str(const rclcpp_action::GoalUUID & uuid);

  std::string robot_id_;
  std::map<std::string, SkillSpec> specs_;
  std::map<std::string, SkillFn> impls_;
  std::unique_ptr<ResourceManager> locks_;
  rclcpp_action::Server<ExecuteSkill>::SharedPtr server_;
  rclcpp::Publisher<etos_interfaces::msg::SkillManifestArray>::SharedPtr manifest_pub_;
  rclcpp::Publisher<etos_interfaces::msg::ResourceState>::SharedPtr lock_pub_;
  rclcpp::Publisher<etos_interfaces::msg::RobotStatus>::SharedPtr heartbeat_pub_;
  rclcpp::Publisher<etos_interfaces::msg::MissionEvent>::SharedPtr events_pub_;
  rclcpp::Service<etos_interfaces::srv::RequestBid>::SharedPtr bid_srv_;
  rclcpp::Client<etos_interfaces::srv::ValidateLease>::SharedPtr validate_client_;
  rclcpp::Client<etos_interfaces::srv::RenewLease>::SharedPtr renew_client_;
  /// 物体持有权（全局独占资源）：grasp 前申请、release 后释放、续租时一并续期
  rclcpp::Client<etos_interfaces::srv::AcquireObject>::SharedPtr acquire_object_client_;
  rclcpp::Client<etos_interfaces::srv::ReleaseObject>::SharedPtr release_object_client_;
  // 在飞请求的 future 收集器：**超时/不等结果也不能丢**，否则服务端晚到的响应会让
  // rclcpp 在 executor 线程抛 "client will not receive response" → terminate。
  // 尤其"10Hz 位置推送"是 fire-and-forget，必须登记（见 etos_interfaces/future_bag.hpp）。
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::RenewLease>>
      pending_renews_;
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::ValidateLease>>
      pending_validates_;
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::AcquireObject>>
      pending_object_acquires_;
  etos_interfaces::FutureBag<rclcpp::Client<etos_interfaces::srv::ReleaseObject>>
      pending_object_releases_;
  bool acquire_object(const std::string & object_id, const std::string & lease_id,
                      uint32_t epoch, double ttl, std::string & err);
  void release_object(const std::string & object_id, uint32_t epoch);
  /// 正在被这台车拿着的物体（object_id -> epoch）。
  /// 心跳里会周期性刷新它们的位置，这样半路失联时物体掉在"最后心跳位置"。
  std::map<std::string, uint32_t> held_objects_;
  std::mutex held_object_mtx_;
  /// 鉴权令牌（与租约服务端共享；为空=不启用）
  std::string auth_token_;
  /// 只看"我手上有什么"，异步把当前位置推给世界服务。
  /// 不等待响应：这是高频（5Hz）位置心跳，等响应会把执行器线程占满
  /// （实测 5Hz × 300ms 等待 → 技能集体 skill_timeout、租约续不上）。
  void push_held_object_positions();
  std::mutex validate_mtx_;
  double lease_check_timeout_ms_{300.0};
  bool lease_check_required_{true};
  bool lease_check_fail_closed_{false};
  rclcpp::TimerBase::SharedPtr manifest_timer_;
  rclcpp::TimerBase::SharedPtr lock_timer_;
  rclcpp::TimerBase::SharedPtr heartbeat_timer_;
  rclcpp::TimerBase::SharedPtr renew_timer_;
  double last_manifest_battery_{-1.0};
  size_t last_manifest_skill_count_{0};
  double lock_timeout_sec_{30.0};
  double renew_interval_sec_{20.0};
  double ttl_assumed_sec_{60.0};
  double battery_{0.9};
  double dist_weight_{0.5};
  double load_weight_{0.5};
  double battery_weight_{3.0};
  double sim_x_{0.0};
  double sim_y_{0.0};
  mutable std::mutex pose_mtx_;
  std::map<std::string, std::pair<double, double>> pose_table_;
  std::atomic<int> active_goals_{0};
  uint32_t last_epoch_{0};
  mutable std::mutex epoch_mtx_;

  /// 取消令牌表：goal uuid -> token
  std::mutex cancel_mtx_;
  std::map<std::string, CancelToken> cancels_;
  /// 幂等缓存：lease_id -> effects_json（同一张租约只执行一次）
  std::mutex idem_mtx_;
  std::map<std::string, std::string> executed_;
  /// 在执行中的租约（用于自动续约）
  struct ActiveLease {
    uint32_t epoch{0};
    double ttl{60.0};         // 该租约的有效期
    double last_renew{0.0};   // 上次续租时刻（秒）
    std::string object_id;    // 这张租约正在操作的物体（续租时要一并续物体持有权）
  };
  std::mutex active_lease_mtx_;
  std::map<std::string, ActiveLease> active_leases_;
};

}  // namespace etos_skill
