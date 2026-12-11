# CHANGELOG · q03 lit-search v2-lite（final 窗口实验）

假设：q03 `evaluation_error` 由 judge 侧超时触发（复杂包 error 7 次、极简 canary 2/2 成功）。

本实验只改**联网预算**，不动召回/排序/输出逻辑：
- `ls_retrieve._http_get_json`: timeout 10s→4s, retries 1→0
- `retrieve_online`: per_source 20→10, timeout 10s→4s, retries 1→0, max_calls 6→2
- `collect_all`: 同上默认值

验收：6 个 sample 全绿；离线/少材料案例运行时间 < 25s→目标 <10s。
