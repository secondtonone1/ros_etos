#pragma once

// 服务请求 future 的"收集器"：**请求超时后也必须保留 future**，不能让它随栈变量析构。
//
// 为什么（2026-12-25 实测）：
//   请求发出去后如果超时就直接 return，future 在栈上析构。服务端晚到的响应会让
//   rclcpp 在 **executor 线程里**抛 `client will not receive response`
//   （at ./src/rmw_response.cpp:154）；那条线程没人接异常 → 整个进程 terminate。
//   三幕演示第三幕就因此偶发崩过 scheduler_node（exit -6），表现为"方块没被拿起"。
//
// 用法（三步，顺序不能错）：
//   auto f  = client->async_send_request(req);
//   auto sf = f.future.share();     // share() 会**转移**所有权，之后 f.future 失效
//   bag.keep(sf);                   // 先登记：哪怕下面等超时了，future 也还在
//   if (sf.wait_for(5s) != std::future_status::ready) { ... }   // 再用 sf 等待
//   auto resp = sf.get();
//
// 每次 keep() 会顺手清掉已完成的，容器大小 ≈ 在飞请求数（10Hz 推送也只有个位数）。

#include <algorithm>
#include <chrono>
#include <future>
#include <mutex>
#include <utility>
#include <vector>

namespace etos_interfaces {

/// 通用版：任何 shared_future 都能收集（动作客户端的 send_goal / cancel_goal
/// 返回的也是 shared_future；rclcpp_action 内部同样走 service，
/// 丢掉它们一样会触发 "client will not receive response"）。
template<typename FutureT>
class FutureBagOf {
 public:
  using Future = FutureT;

  void keep(Future fut) {
    std::lock_guard<std::mutex> lk(mtx_);
    // erase(remove_if(...), end())：只销毁已完成的。
    // 早先写成 erase(begin(), remove_if(...)) 是反的：被 remove_if 搬空的元素
    // 会留在容器里，它们已经没有共享状态，下次 wait_for 直接抛
    // `std::future_error: No associated state`（实测让整幕调度失败）。
    bag_.erase(std::remove_if(bag_.begin(), bag_.end(),
                              [](const Future & f) {
                                return f.wait_for(std::chrono::seconds(0)) ==
                                       std::future_status::ready;
                              }),
               bag_.end());
    bag_.push_back(std::move(fut));
  }

  std::size_t size() {
    std::lock_guard<std::mutex> lk(mtx_);
    return bag_.size();
  }

 private:
  std::mutex mtx_;
  std::vector<Future> bag_;
};

/// 便捷别名：服务客户端（ClientT::SharedFuture）
template<typename ClientT>
using FutureBag = FutureBagOf<typename ClientT::SharedFuture>;

}  // namespace etos_interfaces
