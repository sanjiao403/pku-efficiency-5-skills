# CHANGELOG（academic-literature-search）

## v1.1.0（效率赛 5 期 · skill-v5，2026-12-10）

只做确定性、可本地复现的改动，不改检索/排序算法行为（6 个合成案例的
`candidates / metrics / checks` 与 v1.0.0 逐项一致，只有版本号与时间戳不同）。

1. **输出契约支持 JSON Schema 形状**（`scripts/ls_core.py` `parse_output_contract`）：
   存在 `properties` 时只把其键当输出字段；跳过 `type/description/format/enum/const/
   items/additionalProperties/$defs/allOf…` 等 schema 关键字；`required` 仍当字段；
   子层 `required` 记入 `output_contract_fields.nested_required` 审计，不提升为顶层。
   修复前：`declared=[…, "type"]`、`unbound=["type"]`、S8 FAIL、`status=partial`、退出码 3。
   修复后：`declared` 含 `coverage/metrics`、`unbound=[]`、`status=success`、退出码 0。
2. **退出码语义**（`scripts/litsearch.py`）：`partial` 不再返回 3，只要 `result.json`
   写出就返回 0；质量状态只写在 `result.json.status`。避免 Agent 把 partial 误判成
   失败而重跑，烧掉 64 请求预算。
3. **兜底产物**：任何未捕获异常都会写一份最小 `result.json`（`status=failed` +
   异常摘要 + 空候选），并打印 `STATUS/CHECKS`；只有连兜底都写不成才返回 1。
4. **最短路径零歧义**（`SKILL.md`）：单个 `set -e` 代码块；`SKILL_DIR` 优先
   `/skills/weekly-skill`，失败时用 `find` + 脚本位置兜底；`--out` 固定绝对路径
   `/app/output`；跑完必须原样打印 `STATUS / CHECKS / CASE_ID+UNBOUND` 三行。
5. **自定位包装器** `scripts/run.sh`：用 `${BASH_SOURCE[0]}` 定位 Skill 根目录，
   不依赖调用者 cwd 或固定挂载点。
6. 文档同步：`references/FAILURE-MODES.md`、`examples/example-command.md` 的退出码
   说明更新为 v5 语义。

### 兼容性

- 输入形状、命令行参数、输出文件名与字段名均未变；v1.0.0 的调用方式仍有效。
- 仍为 CPython ≥3.9 纯标准库，无网络也能完整运行。
