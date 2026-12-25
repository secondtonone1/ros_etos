# 租约生命周期事件。调度器订阅它来触发重分配。
string lease_id
string robot_id
string mission_id
string node_id
string event             # granted | released | expired | revoked
uint32 epoch
string reason
builtin_interfaces/Time stamp
