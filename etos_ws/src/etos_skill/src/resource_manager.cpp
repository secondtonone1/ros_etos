#include "etos_skill/resource_manager.hpp"

#include <algorithm>

namespace etos_skill {

bool ResourceManager::acquire(const std::vector<std::string> & resources,
                              const std::string & owner, uint8_t priority,
                              const std::function<bool()> & should_abort,
                              std::chrono::milliseconds timeout) {
  if (resources.empty()) {
    return true;  // 不占资源的技能直接放行
  }

  std::unique_lock<std::mutex> lk(mtx_);

  // 已经持有就直接返回（重入场景）。
  // 注意：这里不能调 is_owner()，它会二次加锁 —— 死锁就藏在这种地方。
  if (owned_.find(owner) != owned_.end()) {
    return true;
  }

  waiters_.push_back(Waiter{owner, resources, priority, seq_++});
  std::stable_sort(waiters_.begin(), waiters_.end(),
                   [](const Waiter & a, const Waiter & b) {
                     if (a.priority != b.priority) {
                       return a.priority > b.priority;  // 大的排前面
                     }
                     return a.seq < b.seq;  // 同优先级先来先服务
                   });

  const auto deadline = Clock::now() + timeout;

  while (true) {
    // 按优先级扫一遍队列，**任何**资源够用的请求都直接授予。
    //
    // 以前是"只有队首能拿"：队首在等 arm 时，后面只想要 camera 的请求
    // 明明资源空闲也得跟着等（head-of-line blocking）。实测表现为
    // 一个长任务把整台机器的所有技能都堵住。
    // 现在：优先级只决定"谁先被检查"，不再决定"谁能绕过队列"。
    try_grant_any_locked();

    if (owned_.find(owner) != owned_.end()) {
      return true;
    }

    if (should_abort && should_abort()) {
      drop_waiter_locked(owner);
      cv_.notify_all();
      return false;
    }

    // 用短轮询而不是一直等到 deadline：
    // should_abort() 是外部状态（goal 被 cancel），不会触发 cv_ 通知，
    // 如果直接 sleep 到 deadline，被取消的请求会占着队列位最多 timeout 那么久。
    // 代价是排队期间每 50ms 醒一次，换取消响应的及时性。
    const auto slice = std::min(deadline, Clock::now() + std::chrono::milliseconds(50));
    if (cv_.wait_until(lk, slice) == std::cv_status::timeout && Clock::now() >= deadline) {
      drop_waiter_locked(owner);
      cv_.notify_all();
      return false;
    }
  }
}

void ResourceManager::try_grant_any_locked() {
  bool granted_any = false;
  for (auto it = waiters_.begin(); it != waiters_.end();) {
    if (free_for_locked(it->resources, it->owner)) {
      grant_locked(it->resources, it->owner);
      it = waiters_.erase(it);
      granted_any = true;
    } else {
      ++it;
    }
  }
  if (granted_any) {
    cv_.notify_all();
  }
}

void ResourceManager::release(const std::string & owner) {
  std::lock_guard<std::mutex> lk(mtx_);
  auto it = owned_.find(owner);
  if (it == owned_.end()) {
    return;
  }
  for (const auto & res : it->second) {
    auto h = holders_.find(res);
    if (h != holders_.end() && h->second == owner) {
      holders_.erase(h);
    }
  }
  owned_.erase(it);
  cv_.notify_all();
}

bool ResourceManager::is_owner(const std::string & owner) const {
  std::lock_guard<std::mutex> lk(mtx_);
  return owned_.find(owner) != owned_.end();
}

ResourceManager::Snapshot ResourceManager::snapshot() const {
  std::lock_guard<std::mutex> lk(mtx_);
  Snapshot s;
  for (const auto & [res, owner] : holders_) {
    s.resource.push_back(res);
    s.owner.push_back(owner);
  }
  for (const auto & w : waiters_) {
    for (const auto & res : w.resources) {
      s.waiting.push_back(res);
    }
  }
  return s;
}

bool ResourceManager::free_for_locked(const std::vector<std::string> & res,
                                      const std::string & owner) const {
  for (const auto & r : res) {
    auto it = holders_.find(r);
    if (it != holders_.end() && it->second != owner) {
      return false;
    }
  }
  return true;
}

void ResourceManager::grant_locked(const std::vector<std::string> & res,
                                   const std::string & owner) {
  auto & list = owned_[owner];
  for (const auto & r : res) {
    holders_[r] = owner;
    if (std::find(list.begin(), list.end(), r) == list.end()) {
      list.push_back(r);
    }
  }
}

void ResourceManager::drop_waiter_locked(const std::string & owner) {
  waiters_.erase(std::remove_if(waiters_.begin(), waiters_.end(),
                                [&](const Waiter & w) { return w.owner == owner; }),
                 waiters_.end());
}

}  // namespace etos_skill
