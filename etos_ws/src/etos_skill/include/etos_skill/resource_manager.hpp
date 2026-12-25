#pragma once

#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <map>
#include <mutex>
#include <string>
#include <vector>

namespace etos_skill {

/// 物理资源租约管理器：机械臂、底盘、相机、音频的独占访问。
///
/// 四条设计原则（答辩时按这四条讲）：
///  1. **一次性申请全部资源，绝不分段申请** —— 从根上消除"持有并等待"，
///     不可能出现循环等待，也就不可能死锁。这是拿并发度换正确性。
///  2. **同一 owner 可重入** —— 一个 goal 内部的多步操作不用反复申请释放。
///  3. **队列按优先级降序 + 同优先级先来先服务** —— 高优先级先被检查，但
///     任何资源够用的请求都会被立即授予，不再要求它必须是队首。
///  4. **申请可被取消打断** —— goal 被 cancel 时不能卡在等待队列里占着 executor 线程。
///
/// 关于队首阻塞：早期实现只有队首能拿资源，导致"一个长任务等 arm 时，
/// 只想要 camera 的请求也被堵住"。现在每次唤醒都按优先级扫全队列，
/// 谁够用谁拿 —— 优先级只决定检查顺序，不再制造无谓等待。
class ResourceManager {
 public:
  using Clock = std::chrono::steady_clock;

  struct Snapshot {
    std::vector<std::string> resource;
    std::vector<std::string> owner;
    std::vector<std::string> waiting;
  };

  /// 阻塞直到拿到全部资源，或超时/被取消。
  /// should_abort 每个等待周期调用一次，返回 true 表示放弃（例如 goal 被 cancel）。
  bool acquire(const std::vector<std::string> & resources, const std::string & owner,
               uint8_t priority, const std::function<bool()> & should_abort,
               std::chrono::milliseconds timeout);

  void release(const std::string & owner);

  bool is_owner(const std::string & owner) const;

  Snapshot snapshot() const;

 private:
  struct Waiter {
    std::string owner;
    std::vector<std::string> resources;
    uint8_t priority{0};
    uint64_t seq{0};
  };

  bool free_for_locked(const std::vector<std::string> & res, const std::string & owner) const;
  void grant_locked(const std::vector<std::string> & res, const std::string & owner);
  void drop_waiter_locked(const std::string & owner);
  /// 按优先级顺序，把所有当前能授予的请求都授予出去。
  void try_grant_any_locked();

  mutable std::mutex mtx_;
  std::condition_variable cv_;
  std::map<std::string, std::string> holders_;                  // resource -> owner
  std::map<std::string, std::vector<std::string>> owned_;       // owner -> resources
  std::vector<Waiter> waiters_;                                 // 已按优先级排好序
  uint64_t seq_{0};
};

}  // namespace etos_skill
