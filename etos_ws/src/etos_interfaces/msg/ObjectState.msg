# 物体的世界状态。物体是"有位置的全局资源"：
#   - 同一时刻只能被一台机器人持有（独占）
#   - 位置随"被拿起 / 被放下 / 持有者失联掉落"变化
# 调度器据此决定：carrier 挂了以后，其他车该去哪里把东西拿起来。

string   object_id          # 物体标识，如 "box:red"（跨任务稳定）
bool     held               # 是否正被某台机器人拿着
string   holder_robot       # 持有者（held=false 时为空）
string   pose_name          # 位置：已知点位名（table/door…），掉落半路时为空
float64  x                  # 位置坐标（pose_name 为空时用它，支持"掉在半路"）
float64  y
string   lease_id           # 建立这次持有关系时的租约（便于追溯/幂等）
uint32   epoch              # 同上
builtin_interfaces/Time stamp
