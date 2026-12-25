# 一个技能的"能力声明"。调度器只依赖它，不依赖具体机器人。
string   robot_id
string   skill_name
string   version
string   params_schema_json   # JSON Schema，编译器据此校验参数
string[] preconditions        # 如 "holding==false"
string[] effects              # 如 "at(pose_id)"
string[] resource_locks       # chassis | arm | camera | audio
float32  base_cost
float32  timeout_sec
