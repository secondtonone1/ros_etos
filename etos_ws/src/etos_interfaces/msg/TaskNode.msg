string   node_id
string   skill_name
string   params_json          # 由编译器按 schema 校验过
string   target_pose          # 目标点位（从 params 里提取），供调度器算距离代价，避免 C++ 解析 JSON
string[] depends_on           # DAG 边
uint8    priority             # 越大越优先，支持抢占
float32  deadline_sec

# 亲和性分组：同一 affinity（非空）的节点必须由**同一台机器人**执行。
# 用途：抓取/搬运动作是"状态连续"的 —— 抓起物体的车才应该把它送到门口。
# 不约束时留空，调度器按常规拍卖分配（例如巡检的三个点位可以分给三台车）。
string   affinity

# 该节点操作的物体（空 = 不涉及物体）。
# 物体是有位置的全局资源：同一物体同一时刻只能被一台车持有，
# 它掉落/被拿起的位置变化会影响后续节点的规划。
string   object_id

# 目标坐标 "x,y"（空 = 用 target_pose 的点位名）。
# 物体掉在半路（不是任何点位）时，重规划出来的导航节点用它。
string   target_xy
