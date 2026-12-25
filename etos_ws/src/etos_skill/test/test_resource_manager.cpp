/*
 * ResourceManager 单元测试。
 * 不依赖 ROS，`colcon test` 或直接 ./test_resource_manager 都能跑。
 */
#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <thread>

#include "etos_skill/resource_manager.hpp"

using namespace std::chrono_literals;
using etos_skill::ResourceManager;

namespace {
const std::function<bool()> kNeverAbort = []() { return false; };
}

TEST(ResourceManager, EmptyResourcesAlwaysGranted) {
  ResourceManager rm;
  EXPECT_TRUE(rm.acquire({}, "a", 0, kNeverAbort, 10ms));
}

TEST(ResourceManager, SameOwnerIsReentrant) {
  ResourceManager rm;
  EXPECT_TRUE(rm.acquire({"arm"}, "a", 0, kNeverAbort, 10ms));
  EXPECT_TRUE(rm.acquire({"arm", "chassis"}, "a", 0, kNeverAbort, 10ms));
  rm.release("a");
  EXPECT_FALSE(rm.is_owner("a"));
}

TEST(ResourceManager, MutualExclusion) {
  ResourceManager rm;
  std::atomic<bool> second_got{false};
  std::atomic<bool> first_holds{false};

  std::thread first([&]() {
    EXPECT_TRUE(rm.acquire({"arm"}, "a", 0, kNeverAbort, 1s));
    first_holds = true;
    std::this_thread::sleep_for(200ms);
    rm.release("a");
  });

  std::this_thread::sleep_for(50ms);
  std::thread second([&]() {
    // 等的时候 first 一定还持有着，说明互斥真的生效
    EXPECT_TRUE(first_holds.load());
    EXPECT_TRUE(rm.acquire({"arm"}, "b", 0, kNeverAbort, 1s));
    second_got = true;
    rm.release("b");
  });

  first.join();
  second.join();
  EXPECT_TRUE(second_got);
}

TEST(ResourceManager, DifferentResourcesDoNotBlock) {
  ResourceManager rm;
  EXPECT_TRUE(rm.acquire({"chassis"}, "nav", 0, kNeverAbort, 10ms));
  // 机械臂和底盘是不同资源，但真实机器人上"边走边抬臂"不安全，
  // 所以技能声明里 grasp 会同时锁 arm+chassis。这里只验证管理器本身的语义。
  EXPECT_TRUE(rm.acquire({"arm"}, "grasp", 0, kNeverAbort, 10ms));
  rm.release("nav");
  rm.release("grasp");
}

TEST(ResourceManager, TimeoutWhenHeld) {
  ResourceManager rm;
  EXPECT_TRUE(rm.acquire({"arm"}, "a", 0, kNeverAbort, 10ms));
  const auto t0 = std::chrono::steady_clock::now();
  EXPECT_FALSE(rm.acquire({"arm"}, "b", 0, kNeverAbort, 100ms));
  const auto elapsed = std::chrono::steady_clock::now() - t0;
  EXPECT_GE(std::chrono::duration_cast<std::chrono::milliseconds>(elapsed).count(), 90);
}

TEST(ResourceManager, AbortPredicateStopsWaiting) {
  ResourceManager rm;
  EXPECT_TRUE(rm.acquire({"arm"}, "a", 0, kNeverAbort, 10ms));
  std::atomic<bool> abort{false};
  std::thread canceller([&]() {
    std::this_thread::sleep_for(50ms);
    abort = true;
  });
  EXPECT_FALSE(rm.acquire({"arm"}, "b", 0, [&]() { return abort.load(); }, 5s));
  canceller.join();
}

TEST(ResourceManager, HigherPriorityJumpsQueue) {
  ResourceManager rm;
  EXPECT_TRUE(rm.acquire({"arm"}, "holder", 0, kNeverAbort, 10ms));

  std::string order;
  std::mutex order_mtx;

  auto worker = [&](const std::string & name, uint8_t prio) {
    std::thread([&, name, prio]() {
      if (rm.acquire({"arm"}, name, prio, kNeverAbort, 2s)) {
        std::lock_guard<std::mutex> lk(order_mtx);
        order += name;
        rm.release(name);
      }
    }).detach();
  };

  // 先来的是低优先级，后来的是高优先级 —— 高优先级应当先拿到
  worker("low", 10);
  std::this_thread::sleep_for(30ms);
  worker("high", 200);
  std::this_thread::sleep_for(100ms);

  rm.release("holder");
  std::this_thread::sleep_for(300ms);

  std::lock_guard<std::mutex> lk(order_mtx);
  ASSERT_GE(order.size(), 2u);
  EXPECT_EQ(order.substr(0, 4), "high") << "实际顺序: " << order;
}

TEST(ResourceManager, ReleaseUnknownOwnerIsNoop) {
  ResourceManager rm;
  EXPECT_NO_THROW(rm.release("nobody"));
}

TEST(ResourceManager, SnapshotReportsHoldersAndWaiters) {
  ResourceManager rm;
  EXPECT_TRUE(rm.acquire({"arm"}, "a", 0, kNeverAbort, 10ms));

  std::thread waiter([&]() { rm.acquire({"arm"}, "b", 0, kNeverAbort, 200ms); });
  std::this_thread::sleep_for(50ms);

  const auto snap = rm.snapshot();
  bool arm_held = false;
  for (size_t i = 0; i < snap.resource.size(); ++i) {
    if (snap.resource[i] == "arm" && snap.owner[i] == "a") arm_held = true;
  }
  EXPECT_TRUE(arm_held);
  EXPECT_FALSE(snap.waiting.empty());

  waiter.join();
  rm.release("a");
}

TEST(ResourceManager, NoHeadOfLineBlocking) {
  // 队首在等 arm，但后面的请求只要 camera（空闲）——必须立刻拿到。
  // 旧实现"只有队首能拿"，这个请求会被堵到队首超时为止。
  ResourceManager rm;
  ASSERT_TRUE(rm.acquire({"arm"}, "holder", 0, kNeverAbort, 10ms));

  std::atomic<bool> camera_got{false};
  std::thread cam([&]() {
    if (rm.acquire({"camera"}, "peer", 0, kNeverAbort, 800ms)) {
      camera_got = true;
      rm.release("peer");
    }
  });

  // 让 "peer" 先进入队列（它排在 holder 之后，但不是队首）
  std::this_thread::sleep_for(100ms);
  EXPECT_TRUE(camera_got.load()) << "只想要空闲资源的请求被队首堵住了";

  rm.release("holder");
  cam.join();
}

TEST(ResourceManager, PriorityStillRespectedWhenContended) {
  // 都抢同一资源时，优先级仍然生效
  ResourceManager rm;
  ASSERT_TRUE(rm.acquire({"arm"}, "holder", 0, kNeverAbort, 10ms));
  std::string order;
  std::mutex m;
  auto worker = [&](const std::string & name, uint8_t prio) {
    std::thread([&, name, prio]() {
      if (rm.acquire({"arm"}, name, prio, kNeverAbort, 2s)) {
        std::lock_guard<std::mutex> lk(m);
        order += name;
        rm.release(name);
      }
    }).detach();
  };
  worker("low", 10);
  std::this_thread::sleep_for(30ms);
  worker("high", 200);
  std::this_thread::sleep_for(100ms);
  rm.release("holder");
  std::this_thread::sleep_for(300ms);
  std::lock_guard<std::mutex> lk(m);
  ASSERT_GE(order.size(), 2u);
  EXPECT_EQ(order.substr(0, 4), "high") << "实际顺序: " << order;
}
