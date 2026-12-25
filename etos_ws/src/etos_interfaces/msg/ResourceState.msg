# 资源占用快照，用于观测"谁占了什么、谁在等"。
# 三个数组等长、下标对齐。
string[] resource      # chassis / arm / camera / audio
string[] owner         # 持有者（goal uuid 或 mission 标记）
string[] waiting       # 正在排队的资源名（可能重复，表示多个等待者）
