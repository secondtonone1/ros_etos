// 物体世界状态服务。
//
// 解决的问题：物体不是"事件"，而是**有位置、有持有者的全局资源**。
// 早先系统只把 grasp/release 当成普通技能：拿起来的那台车半路死掉之后，
// 后续节点会被重新拍卖给别的车，于是出现"空手车跑到门口执行 release、
// 任务还报成功"的假成功。
//
// 本节点维护：
//   - 每个物体在哪（点位名 或 坐标）
//   - 谁拿着它（同一时刻只能有一个持有者 = 全局独占）
//   - 持有者失联时，物体**掉落在最后心跳位置**（不是跟着幽灵车走）
//
// 调度器通过 /query_object 得知"东西现在在哪"，从而重规划
// "去那里把它重新拿起来"，而不是假装搬完了。

#include <cmath>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include <cstdlib>

#include "rclcpp/rclcpp.hpp"

#include "etos_interfaces/msg/object_state.hpp"
#include "etos_interfaces/srv/acquire_object.hpp"
#include "etos_interfaces/srv/query_object.hpp"
#include "etos_interfaces/srv/release_object.hpp"

using namespace std::chrono_literals;

namespace etos_world {

/// 一个物体的状态
struct Object {
  std::string object_id;
  bool held{false};
  std::string holder;         // 持有者 robot_id
  std::string pose_name;      // 已知点位名（掉落半路时为空）
  double x{0.0};
  double y{0.0};
  std::string lease_id;       // 建立持有关系时的租约
  uint32_t epoch{0};
  double expire_at{0.0};      // 持有权到期时间（秒）
};

class WorldServer : public rclcpp::Node {
 public:
  WorldServer() : Node("etos_world") {
    pose_table_ = parse_pose_table(
        declare_parameter<std::string>(
            "pose_table",
            "home:0,0;door:8,0;table:2,3;room_a:2,2;room_b:6,2;room_c:4,6"));

    // 初始物体：object_id:pose_name 逗号分隔，例如 "box:red:table,box:blue:table"
    const auto initial = declare_parameter<std::string>("initial_objects", "");
    for (const auto & item : split(initial, ',')) {
      const auto parts = split(item, ':');
      if (parts.size() < 3) continue;
      Object o;
      o.object_id = parts[0] + ":" + parts[1];
      o.pose_name = parts[2];
      auto it = pose_table_.find(o.pose_name);
      if (it != pose_table_.end()) {
        o.x = it->second.first;
        o.y = it->second.second;
      }
      objects_[o.object_id] = o;
    }
    if (objects_.empty()) {
      // 默认场景：桌上有一个红箱子
      Object o;
      o.object_id = "box:red";
      o.pose_name = "table";
      auto it = pose_table_.find("table");
      if (it != pose_table_.end()) { o.x = it->second.first; o.y = it->second.second; }
      objects_[o.object_id] = o;
    }

    state_pub_ = create_publisher<etos_interfaces::msg::ObjectState>("/etos/objects", 20);
    // 说明：这里**不再订阅 /etos/heartbeat**。
    // 早先靠心跳判断"持有者还在不在"，但本节点实际收不到心跳消息（别处正常），
    // 而且物体持有权本身就是 TTL 续期制 —— "没过期"即"持有者还活着"。
    // 删掉这条订阅：少一个不可靠依赖，也少一段死代码。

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

    acquire_srv_ = create_service<etos_interfaces::srv::AcquireObject>(
        "/acquire_object",
        [this](const std::shared_ptr<etos_interfaces::srv::AcquireObject::Request> req,
               std::shared_ptr<etos_interfaces::srv::AcquireObject::Response> res) {
          on_acquire(req, res);
        });
    release_srv_ = create_service<etos_interfaces::srv::ReleaseObject>(
        "/release_object",
        [this](const std::shared_ptr<etos_interfaces::srv::ReleaseObject::Request> req,
               std::shared_ptr<etos_interfaces::srv::ReleaseObject::Response> res) {
          on_release(req, res);
        });
    query_srv_ = create_service<etos_interfaces::srv::QueryObject>(
        "/query_object",
        [this](const std::shared_ptr<etos_interfaces::srv::QueryObject::Request> req,
               std::shared_ptr<etos_interfaces::srv::QueryObject::Response> res) {
          on_query(req, res);
        });

    // 200ms 巡检：处理"持有者失联 -> 物体掉落"，并按 1Hz 发布状态
    // 100ms：被拿着的物体要高频率重发位置（与技能的推送频率对齐，
    // 两个流频率不一致会产生固定相位差，回放里就是"箱子贴在车尾外面"）。
    timer_ = create_wall_timer(100ms, [this]() { tick(); });

    RCLCPP_INFO(get_logger(), "物体世界状态就绪：%zu 个物体", objects_.size());
    for (const auto & [id, o] : objects_) {
      RCLCPP_INFO(get_logger(), "  %s @ %s (%.1f, %.1f)", id.c_str(),
                  o.pose_name.empty() ? "-" : o.pose_name.c_str(), o.x, o.y);
    }
  }

 private:
  // ---------------------------------------------------------------- 服务
  /// 申请物体持有权。同一时刻只允许一个持有者。
  void on_acquire(const std::shared_ptr<etos_interfaces::srv::AcquireObject::Request> req,
                  std::shared_ptr<etos_interfaces::srv::AcquireObject::Response> res) {
    if (!authorized(req->token)) {
      res->granted = false;
      res->reason = "unauthorized";
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 2000,
                           "拒绝未授权的物体申请（robot=%s object=%s）",
                           req->robot_id.c_str(), req->object_id.c_str());
      return;
    }
    std::lock_guard<std::mutex> lk(mtx_);
    res->granted = false;
    res->reason = "unknown_object";
    auto it = objects_.find(req->object_id);
    if (it == objects_.end()) {
      return;
    }
    Object & o = it->second;

    // 同一台车重复申请：幂等刷新（不改变 epoch 语义）
    if (o.held && o.holder == req->robot_id) {
      o.expire_at = now_s() + (req->ttl_sec > 0 ? req->ttl_sec : 60.0);
      // 刷新时一并更新位置：技能会周期性上报"我带着东西走到哪了"，
      // 这样它半路失联时，物体才会掉在**最后心跳位置**而不是最初拿起点。
      if (req->x != 0.0 || req->y != 0.0) {
        o.x = req->x;
        o.y = req->y;
        o.pose_name = req->pose_name.empty() ? nearest_pose(o.x, o.y) : req->pose_name;
      }
      res->granted = true;
      res->reason = "ok";
      res->holder_robot = o.holder;
      return;
    }
    // 别人拿着：看**持有权有没有过期**，而不是看心跳。
    //
    // 为什么不用心跳：本节点对 /etos/heartbeat 的订阅实测收不到消息（已删除该订阅），
    // 而且"持有权还在有效期内"本身就等价于"持有者还活着"——有效期是持有者
    // 按 10Hz 续出来的，续不动就到期，和租约同一套时钟，语义自洽。
    if (o.held && o.holder != req->robot_id) {
      const bool holder_active = now_s() < o.expire_at;
      if (holder_active && req->epoch <= o.epoch) {
        // 持有者还活着且 epoch 不更新：拒绝（防止两台车同时抓同一个箱子）
        res->reason = "held_by_other";
        res->holder_robot = o.holder;
        return;
      }
      if (holder_active && req->epoch > o.epoch) {
        // epoch 更大 = 旧的持有权已作废（例如重拍后旧车复活）
        RCLCPP_WARN(get_logger(), "%s 的旧持有权被 epoch %u 覆盖（原 %u, %s）",
                    o.object_id.c_str(), req->epoch, o.epoch, o.holder.c_str());
      }
      // 持有权已过期（持有者掉线）：允许接管
    }

    o.held = true;
    o.holder = req->robot_id;
    o.lease_id = req->lease_id;
    o.epoch = req->epoch;
    o.expire_at = now_s() + (req->ttl_sec > 0 ? req->ttl_sec : 60.0);
    // 位置由技能上报（拿起时物体在车/桌边）。不依赖心跳 —— 心跳只是补充。
    // 位置一律由技能上报（心跳不可用也不影响；上报是权威来源）
    if (req->pose_name != "" || req->x != 0.0 || req->y != 0.0) {
      o.pose_name = req->pose_name;
      o.x = req->x;
      o.y = req->y;
    }
    res->granted = true;
    res->reason = "ok";
    res->holder_robot = o.holder;
    publish_one(o);
    RCLCPP_INFO(get_logger(), "%s 由 %s 持有（epoch=%u）", o.object_id.c_str(),
                o.holder.c_str(), o.epoch);
  }

  /// 释放持有权（放下物体）。epoch 必须匹配，防止旧持有者放掉新持有者的东西。
  void on_release(const std::shared_ptr<etos_interfaces::srv::ReleaseObject::Request> req,
                  std::shared_ptr<etos_interfaces::srv::ReleaseObject::Response> res) {
    if (!authorized(req->token)) {
      res->ok = false;
      res->reason = "unauthorized";
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 2000,
                           "拒绝未授权的物体释放（robot=%s object=%s）",
                           req->robot_id.c_str(), req->object_id.c_str());
      return;
    }
    std::lock_guard<std::mutex> lk(mtx_);
    res->ok = false;
    res->reason = "unknown_object";
    auto it = objects_.find(req->object_id);
    if (it == objects_.end()) {
      return;
    }
    Object & o = it->second;
    if (!o.held || o.holder != req->robot_id) {
      res->reason = "not_holder";
      return;
    }
    // epoch 校验放宽为"不低于建立持有关系时的 epoch"。
    // 为什么：建立持有关系的是 grasp 那张租约，而 release 节点用的是**它自己**
    // 的租约 —— 后者 epoch 必然更大（epoch 单调递增），严格相等会把正常释放也拒掉。
    // 只拒绝更小的 epoch：那是"旧持有者复活后想放掉新持有者的东西"。
    if (req->epoch < o.epoch) {
      res->reason = "superseded";
      return;
    }
    // 落点：技能上报的坐标优先。拿不到才退回机器人最后心跳。
    // （早先只用心跳：心跳订阅不可靠时，箱子会"放下在原处"，实测出现过
    //  任务成功但箱子仍显示在 table 的情况。）
    if (req->pose_name != "" || req->x != 0.0 || req->y != 0.0) {
      o.pose_name = req->pose_name;
      if (req->x != 0.0 || req->y != 0.0) {
        o.x = req->x;
        o.y = req->y;
        if (o.pose_name.empty()) {
          o.pose_name = nearest_pose(o.x, o.y);
        }
      }
    } else {
      o.pose_name = nearest_pose(o.x, o.y);
    }
    o.held = false;
    o.holder.clear();
    o.expire_at = 0.0;
    res->ok = true;
    res->reason = "released";
    publish_one(o);
    RCLCPP_INFO(get_logger(), "%s 被放下于 %s (%.1f, %.1f)", o.object_id.c_str(),
                o.pose_name.empty() ? "半路" : o.pose_name.c_str(), o.x, o.y);
  }

  void on_query(const std::shared_ptr<etos_interfaces::srv::QueryObject::Request> req,
                std::shared_ptr<etos_interfaces::srv::QueryObject::Response> res) {
    std::lock_guard<std::mutex> lk(mtx_);
    auto it = objects_.find(req->object_id);
    if (it == objects_.end()) {
      res->found = false;
      return;
    }
    const Object & o = it->second;
    res->found = true;
    res->held = o.held;
    res->holder_robot = o.holder;
    res->pose_name = o.pose_name;
    res->x = o.x;
    res->y = o.y;
    res->last_lease_id = o.lease_id;
    res->last_epoch = o.epoch;
    res->stamp = now();
  }

  // ---------------------------------------------------------------- 周期
  void tick() {
    std::lock_guard<std::mutex> lk(mtx_);
    const double t = now_s();
    for (auto & [id, o] : objects_) {
      if (!o.held) continue;
      // ------------------------------------------------------------------
      // 判定"持有者还在不在"用 **TTL 续期**，而不是依赖心跳订阅。
      //
      // 为什么：物体持有权和租约本质相同 —— 都是"有期限的独占凭证"。
      // 技能本来就会按 lease TTL/3 续租，顺手把物体持有权一起续上即可。
      // 到期没有刷新 = 持有者掉线/死亡 => 物体掉在最后已知位置。
      // 这样"carrier 死亡"的判定和租约是同一套时钟，不会两边不一致。
      // ------------------------------------------------------------------
      if (t < o.expire_at) {
        // 有效期内：位置由持有它的技能以 10Hz 上报（见 on_acquire），
        // 这里只负责把它按 10Hz 播出去 —— 频率低了回放里箱子会"跳"。
        publish_one(o);
        continue;
      }
      // 持有者失联/心跳超时 -> 物体掉落在最后已知位置
      // 这是"carrier 死了"的关键语义：东西还在原地，不会跟着幽灵车走。
      o.held = false;
      o.holder.clear();
      o.pose_name = nearest_pose(o.x, o.y);
      o.expire_at = 0.0;
      publish_one(o);
      RCLCPP_WARN(get_logger(), "%s 的持有权到期未续（持有者失联），物体掉落在 %s (%.1f, %.1f)",
                  id.c_str(), o.pose_name.empty() ? "半路" : o.pose_name.c_str(), o.x,
                  o.y);
    }
    // 未被拿着的物体：1Hz 心跳式发布（状态基本不变，够用）
    if (++tick_count_ % 5 == 0) {
      for (auto & [id, o] : objects_) {
        if (!o.held) publish_one(o);
      }
    }
  }

  // ---------------------------------------------------------------- 工具
  void publish_one(const Object & o) {
    etos_interfaces::msg::ObjectState m;
    m.object_id = o.object_id;
    m.held = o.held;
    m.holder_robot = o.holder;
    m.pose_name = o.pose_name;
    m.x = o.x;
    m.y = o.y;
    m.lease_id = o.lease_id;
    m.epoch = o.epoch;
    m.stamp = now();
    state_pub_->publish(m);
  }

  std::string nearest_pose(double x, double y) const {
    std::string best;
    double best_d = 0.9;   // 0.9m 内才认为是"某个点位"
    for (const auto & [name, xy] : pose_table_) {
      const double d = std::hypot(xy.first - x, xy.second - y);
      if (d <= best_d) {
        best_d = d;
        best = name;
      }
    }
    return best;
  }

  static std::vector<std::string> split(const std::string & s, char sep) {
    std::vector<std::string> out;
    std::string cur;
    for (const char c : s) {
      if (c == sep) {
        out.push_back(cur);
        cur.clear();
      } else {
        cur.push_back(c);
      }
    }
    out.push_back(cur);
    return out;
  }

  std::map<std::string, std::pair<double, double>> parse_pose_table(const std::string & text) {
    std::map<std::string, std::pair<double, double>> out;
    for (const auto & item : split(text, ';')) {
      const auto k = item.find(':');
      if (k == std::string::npos) continue;
      const auto name = item.substr(0, k);
      const auto xy = item.substr(k + 1);
      double x = 0.0, y = 0.0;
      if (!parse_xy(xy, x, y)) continue;
      out[name] = {x, y};
    }
    return out;
  }

  static bool parse_xy(const std::string & s, double & x, double & y) {
    const auto comma = s.find(',');
    if (comma == std::string::npos) return false;
    try {
      x = std::stod(s.substr(0, comma));
      y = std::stod(s.substr(comma + 1));
    } catch (const std::exception &) {
      return false;
    }
    return true;
  }

  rclcpp::Time now() { return this->get_clock()->now(); }
  double now_s() { return this->get_clock()->now().seconds(); }

  // ---------------------------------------------------------------- 成员
  std::map<std::string, std::pair<double, double>> pose_table_;
  std::map<std::string, Object> objects_;
  std::mutex mtx_;
  size_t tick_count_{0};

  rclcpp::Publisher<etos_interfaces::msg::ObjectState>::SharedPtr state_pub_;

  /// 鉴权：共享令牌（配了就启用；空 = 关闭，仅限开发/演示）。
  std::string auth_token_;
  bool authorized(const std::string & token) const {
    return auth_token_.empty() || token == auth_token_;
  }

  rclcpp::Service<etos_interfaces::srv::AcquireObject>::SharedPtr acquire_srv_;
  rclcpp::Service<etos_interfaces::srv::ReleaseObject>::SharedPtr release_srv_;
  rclcpp::Service<etos_interfaces::srv::QueryObject>::SharedPtr query_srv_;
  rclcpp::TimerBase::SharedPtr timer_;
};

}  // namespace etos_world

int main(int argc, char ** argv) {
  rclcpp::init(argc, argv);
  auto node = std::make_shared<etos_world::WorldServer>();
  rclcpp::spin(node);
  rclcpp::shutdown();
  return 0;
}
