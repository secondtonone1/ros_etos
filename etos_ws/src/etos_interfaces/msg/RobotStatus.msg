# 机器人心跳 + 能力摘要。租约服务端靠它判断"谁还活着"。
string robot_id
bool   alive
float32 battery
string sim_pose          # "x,y"，M6 接 odom 后替换
string[] skills
uint32 active_goals      # 当前正在执行的技能数，用于询价时算负载
builtin_interfaces/Time stamp
