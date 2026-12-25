// 租约服务端：全系统唯一的 epoch 发号权威。
//
// 为什么必须有它？
//   上一轮踩到的坑：executor 和手工工具各自发 epoch，必然撞号，
//   结果是 fencing 把合法任务当成过期任务拒掉。
//   epoch 只能有一个来源，否则它就不是 fencing token，而是随机数。
//
// 职责三件事：
//   1. 分配租约（epoch 单调递增，全局唯一）
//   2. TTL 到期回收
//   3. 心跳丢失判定死亡 -> 回收其全部租约 -> 通知调度器重分配

#include <chrono>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include <cstdlib>

#include "rclcpp/rclcpp.hpp"

#include "etos_interfaces/msg/lease_event.hpp"
#include "etos_interfaces/msg/robot_status.hpp"
#include "etos_interfaces/srv/acquire_lease.hpp"
#include "etos_interfaces/srv/query_leases.hpp"
#include "etos_interfaces/srv/renew_lease.hpp"
#include "etos_interfaces/srv/release_lease.hpp"
#include "etos_interfaces/srv/validate_lease.hpp"

using namespace std::chrono_literals;

class LeaseServer : public rclcpp::Node {
 public:
  LeaseServer() : rclcpp::Node("etos_lease") {
    heartbeat_timeout_ = declare_parameter<double>("heartbeat_timeout_sec", 2.5);
    sweep_period_ms_ = declare_parameter<int>("sweep_period_ms", 200);

    event_pub_ = create_publisher<etos_interfaces::msg::LeaseEvent>("/etos/lease_events", 100);
    status_pub_ = create_publisher<etos_interfaces::msg::RobotStatus>("/etos/robot_status", 50);

    heartbeat_sub_ = create_subscription<etos_interfaces::msg::RobotStatus>(
        "/etos/heartbeat", 50,
        [this](etos_interfaces::msg::RobotStatus::ConstSharedPtr msg) { on_heartbeat(*msg); });

    // ---- 鉴权（共享令牌）--------------------------------------------------
    // 配了 auth_token 就启用；没配就关闭并明确警告（仅在开发/演示时允许）。
    // 为什么不做成"没配就拒绝一切"：那会让所有单机脚本起不来 ——
    // 生产部署必须配置（见文档「鉴权」一节）。
    const char * env_tok = std::getenv("ETOS_AUTH_TOKEN");
    auth_token_ = declare_parameter<std::string>("auth_token", env_tok ? env_tok : "");
    if (auth_token_.empty()) {
      RCLCPP_WARN(get_logger(), "未配置 auth_token —— 鉴权关闭（仅限开发/演示）");
    } else if (auth_token_ == "etos-demo-token-2026") {
      // 这个值写在公开仓库的 launch 默认值里，任何人都能看到 —— 只能在演示里用。
      RCLCPP_WARN(get_logger(),
                  "正在使用公开的演示令牌（etos-demo-token-2026）—— 生产/公网必须换掉");
    } else {
      RCLCPP_INFO(get_logger(), "鉴权已启用（共享令牌，%zu 字符）", auth_token_.size());
    }

    acquire_srv_ = create_service<etos_interfaces::srv::AcquireLease>(
        "/acquire_lease",
        [this](const std::shared_ptr<etos_interfaces::srv::AcquireLease::Request> req,
               std::shared_ptr<etos_interfaces::srv::AcquireLease::Response> res) {
    if (!authorized(req->token)) {
      res->granted = false;
      res->reason = "unauthorized";
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 2000,
                           "拒绝未授权的租约申请（robot=%s mission=%s）",
                           req->robot_id.c_str(), req->mission_id.c_str());
      return;
    }
          on_acquire(req, res);
        });
    release_srv_ = create_service<etos_interfaces::srv::ReleaseLease>(
        "/release_lease",
        [this](const std::shared_ptr<etos_interfaces::srv::ReleaseLease::Request> req,
               std::shared_ptr<etos_interfaces::srv::ReleaseLease::Response> res) {
          on_release(req, res);
        });
    query_srv_ = create_service<etos_interfaces::srv::QueryLeases>(
        "/query_leases",
        [this](const std::shared_ptr<etos_interfaces::srv::QueryLeases::Request>,
               std::shared_ptr<etos_interfaces::srv::QueryLeases::Response> res) {
          on_query(res);
        });
    // 执行前复核：技能在动手之前问一次"我还是当前持有者吗"
    validate_srv_ = create_service<etos_interfaces::srv::ValidateLease>(
        "/validate_lease",
        [this](const std::shared_ptr<etos_interfaces::srv::ValidateLease::Request> req,
               std::shared_ptr<etos_interfaces::srv::ValidateLease::Response> res) {
          on_validate(req, res);
        });
    // 续租：长任务在执行期间定期把有效期往后延，避免被 TTL 误杀
    renew_srv_ = create_service<etos_interfaces::srv::RenewLease>(
        "/renew_lease",
        [this](const std::shared_ptr<etos_interfaces::srv::RenewLease::Request> req,
               std::shared_ptr<etos_interfaces::srv::RenewLease::Response> res) {
          on_renew(req, res);
        });

    sweep_timer_ = create_wall_timer(std::chrono::milliseconds(sweep_period_ms_),
                                     [this]() { sweep(); });

    RCLCPP_INFO(get_logger(), "租约服务端就绪 heartbeat_timeout=%.1fs", heartbeat_timeout_);
  }

 private:
  struct Lease {
    std::string lease_id;
    std::string robot_id;
    std::string mission_id;
    std::string node_id;
    uint32_t epoch{0};
    double expire_at{0.0};
  };

  double now_s() const { return now().seconds(); }

  void publish_event(const Lease & l, const std::string & type, const std::string & reason) {
    etos_interfaces::msg::LeaseEvent ev;
    ev.lease_id = l.lease_id;
    ev.robot_id = l.robot_id;
    ev.mission_id = l.mission_id;
    ev.node_id = l.node_id;
    ev.event = type;
    ev.epoch = l.epoch;
    ev.reason = reason;
    ev.stamp = now();
    event_pub_->publish(ev);
    RCLCPP_INFO(get_logger(), "租约 %s: %s (%s)", type.c_str(), l.lease_id.c_str(),
                reason.c_str());
  }

  void publish_status(const std::string & robot_id, bool alive) {
    etos_interfaces::msg::RobotStatus st;
    st.robot_id = robot_id;
    st.alive = alive;
    st.stamp = now();
    auto it = last_seen_.find(robot_id);
    if (it != last_seen_.end()) {
      st.battery = 1.0F;  // 电量由技能节点自己上报，这里只做存活播报
    }
    status_pub_->publish(st);
  }

  void on_heartbeat(const etos_interfaces::msg::RobotStatus & msg) {
    std::lock_guard<std::mutex> lk(mtx_);
    const bool was_alive = alive_[msg.robot_id];
    last_seen_[msg.robot_id] = now_s();
    alive_[msg.robot_id] = true;
    if (!was_alive) {
      RCLCPP_INFO(get_logger(), "机器人 %s 上线", msg.robot_id.c_str());
      publish_status(msg.robot_id, true);
    }
  }

  void on_acquire(
      const std::shared_ptr<etos_interfaces::srv::AcquireLease::Request> req,
      std::shared_ptr<etos_interfaces::srv::AcquireLease::Response> res) {
    std::lock_guard<std::mutex> lk(mtx_);

    // 活着才发租约。没上报过心跳的机器人一律拒绝 —— 宁可调度失败，也不要发给幽灵节点。
    if (!alive_[req->robot_id]) {
      res->granted = false;
      res->reason = "robot_not_alive";
      RCLCPP_WARN(get_logger(), "拒绝发租约：%s 不存活", req->robot_id.c_str());
      return;
    }

    // 幂等：同一 (mission, node, robot) 重复申请返回同一张租约，避免重试导致重复执行
    for (const auto & [id, l] : leases_) {
      if (l.mission_id == req->mission_id && l.node_id == req->node_id &&
          l.robot_id == req->robot_id) {
        res->granted = true;
        res->lease_id = l.lease_id;
        res->epoch = l.epoch;
        res->expire_at = l.expire_at;
        res->reason = "existing";
        return;
      }
    }

    Lease l;
    l.epoch = ++epoch_counter_;
    l.robot_id = req->robot_id;
    l.mission_id = req->mission_id;
    l.node_id = req->node_id;
    l.expire_at = now_s() + (req->ttl_sec > 0.0 ? req->ttl_sec : 60.0);
    l.lease_id = l.robot_id + "|" + l.mission_id + "|" + l.node_id + "|" +
                 std::to_string(l.epoch);
    leases_[l.lease_id] = l;

    res->granted = true;
    res->lease_id = l.lease_id;
    res->epoch = l.epoch;
    res->expire_at = l.expire_at;
    res->reason = "granted";
    publish_event(l, "granted", "auction_won");
  }

  void on_release(const std::shared_ptr<etos_interfaces::srv::ReleaseLease::Request> req,
                  std::shared_ptr<etos_interfaces::srv::ReleaseLease::Response> res) {
    if (!authorized(req->token)) {
      res->ok = false;
      res->reason = "unauthorized";
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 2000,
                           "拒绝未授权请求（lease=%s）", req->lease_id.c_str());
      return;
    }
    std::lock_guard<std::mutex> lk(mtx_);
    auto it = leases_.find(req->lease_id);
    if (it == leases_.end()) {
      res->ok = false;
      return;
    }
    publish_event(it->second, "released", "completed");
    leases_.erase(it);
    res->ok = true;
  }

  void on_query(std::shared_ptr<etos_interfaces::srv::QueryLeases::Response> res) {
    std::lock_guard<std::mutex> lk(mtx_);
    for (const auto & [id, l] : leases_) {
      res->lease_id.push_back(l.lease_id);
      res->robot_id.push_back(l.robot_id);
      res->mission_id.push_back(l.mission_id);
      res->node_id.push_back(l.node_id);
      res->epoch.push_back(l.epoch);
      res->expire_at.push_back(l.expire_at);
    }
  }

  /// 执行前复核：是不是"当前这一刻"的合法持有者。
  /// 这是"恰好一次"的最后一道闸 —— 技能在真正动手前必须问它。
  void on_validate(const std::shared_ptr<etos_interfaces::srv::ValidateLease::Request> req,
                   std::shared_ptr<etos_interfaces::srv::ValidateLease::Response> res) {
    if (!authorized(req->token)) {
      res->valid = false;
      res->reason = "unauthorized";
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 2000,
                           "拒绝未授权复核（lease=%s）", req->lease_id.c_str());
      return;
    }
    std::lock_guard<std::mutex> lk(mtx_);
    res->valid = false;
    res->current_epoch = 0;

    auto it = leases_.find(req->lease_id);
    if (it == leases_.end()) {
      // 已交还、被撤销、或过期后被 sweep 清掉 —— 三种都等于"你没权了"
      res->reason = "unknown";
      return;
    }
    const Lease & l = it->second;
    res->current_epoch = l.epoch;
    if (now_s() > l.expire_at) {
      res->reason = "expired";
      return;
    }
    if (l.epoch != req->epoch) {
      res->reason = "superseded";   // 同一节点已被重新授权给别人
      return;
    }
    res->valid = true;
    res->reason = "ok";
  }

  /// 续租：只允许"当前持有者本人"续，且必须带对 epoch。
  /// 已撤销/已释放/epoch 不符的，一律拒绝并回原因 —— 旧持有者不能靠续租复活。
  void on_renew(const std::shared_ptr<etos_interfaces::srv::RenewLease::Request> req,
                std::shared_ptr<etos_interfaces::srv::RenewLease::Response> res) {
    if (!authorized(req->token)) {
      res->ok = false;
      res->reason = "unauthorized";
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 2000,
                           "拒绝未授权请求（lease=%s）", req->lease_id.c_str());
      return;
    }
    std::lock_guard<std::mutex> lk(mtx_);
    res->ok = false;
    res->expire_at = 0.0;
    auto it = leases_.find(req->lease_id);
    if (it == leases_.end()) {
      res->reason = "unknown";
      return;
    }
    Lease & l = it->second;
    if (l.epoch != req->epoch) {
      res->reason = "superseded";
      return;
    }
    if (now_s() > l.expire_at) {
      res->reason = "expired";
      return;
    }
    l.expire_at = now_s() + (req->ttl_sec > 0.0 ? req->ttl_sec : 60.0);
    res->ok = true;
    res->reason = "renewed";
    res->expire_at = l.expire_at;
  }

  void sweep() {
    std::lock_guard<std::mutex> lk(mtx_);
    const double t = now_s();

    // 1) TTL 到期
    std::vector<std::string> expired;
    for (const auto & [id, l] : leases_) {
      if (t > l.expire_at) expired.push_back(id);
    }
    for (const auto & id : expired) {
      publish_event(leases_[id], "expired", "ttl");
      leases_.erase(id);
    }

    // 2) 心跳丢失 -> 死亡 -> 收回它名下全部租约
    std::vector<std::string> dead;
    for (const auto & [robot, seen] : last_seen_) {
      if (alive_[robot] && (t - seen) > heartbeat_timeout_) {
        dead.push_back(robot);
      }
    }
    for (const auto & robot : dead) {
      alive_[robot] = false;
      RCLCPP_ERROR(get_logger(), "机器人 %s 心跳丢失，回收其全部租约", robot.c_str());
      std::vector<std::string> owned;
      for (const auto & [id, l] : leases_) {
        if (l.robot_id == robot) owned.push_back(id);
      }
      for (const auto & id : owned) {
        publish_event(leases_[id], "revoked", "robot_lost");
        leases_.erase(id);
      }
      publish_status(robot, false);
    }
  }

  double heartbeat_timeout_{2.5};
  int sweep_period_ms_{200};
  uint32_t epoch_counter_{0};

  std::mutex mtx_;
  std::map<std::string, Lease> leases_;
  std::map<std::string, double> last_seen_;
  std::map<std::string, bool> alive_;

  rclcpp::Publisher<etos_interfaces::msg::LeaseEvent>::SharedPtr event_pub_;
  rclcpp::Publisher<etos_interfaces::msg::RobotStatus>::SharedPtr status_pub_;
  rclcpp::Subscription<etos_interfaces::msg::RobotStatus>::SharedPtr heartbeat_sub_;

  /// 鉴权：共享令牌（配了就启用；空 = 关闭，仅限开发/演示）。
  std::string auth_token_;
  bool authorized(const std::string & token) const {
    return auth_token_.empty() || token == auth_token_;
  }

  rclcpp::Service<etos_interfaces::srv::AcquireLease>::SharedPtr acquire_srv_;
  rclcpp::Service<etos_interfaces::srv::ReleaseLease>::SharedPtr release_srv_;
  rclcpp::Service<etos_interfaces::srv::QueryLeases>::SharedPtr query_srv_;
  rclcpp::Service<etos_interfaces::srv::ValidateLease>::SharedPtr validate_srv_;
  rclcpp::Service<etos_interfaces::srv::RenewLease>::SharedPtr renew_srv_;
  rclcpp::TimerBase::SharedPtr sweep_timer_;
};

int main(int argc, char ** argv) {
  rclcpp::init(argc, argv);
  rclcpp::spin(std::make_shared<LeaseServer>());
  rclcpp::shutdown();
  return 0;
}
