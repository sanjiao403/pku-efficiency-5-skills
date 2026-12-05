# 输出契约与字段字典（OUTPUT-CONTRACT）

本文件说明 `result.json` 的字段来源与 `case.json` 中 `output_contract` 的兼容规则。

## 1. 契约解析

`case.json` 的 `output_contract` 可能是：

- `{field: 描述}` 映射（最常见）；
- `["field", ...]` 字符串数组；
- `[{name/field/key: ...}, ...]` 对象数组；
- 嵌套 `{"required": [...], "fields": {...}}`。

`ls_core.parse_output_contract` 会把上述形状统一展开成字段名列表；
`ls_core.project_to_contract` 再保证这些字段**出现在 result.json 顶层**：

| 情况 | 处理 | 记录位置 |
|---|---|---|
| 结果里已有同名字段 | 直接保留 | `output_contract_fields.bound[f] = "native"` |
| 名称不同但语义已知（见下表别名） | 取别名值 | `... = "alias"` |
| 输入中确无对应证据 | 写 `null`，**不编造** | `unbound` + `uncertainty` |

## 2. 常见契约字段 → 实际取值

| 契约字段 | 取值 |
|---|---|
| `case_id` | 原样来自 case.json（缺失则空串并登记） |
| `status` | `success` / `partial` / `failed`（另给 `verdict`、`run_status.state`） |
| `summary` / `notes` | 一句话结论 / 处理备注 |
| `question` / `research_question` | case 里的研究问题 |
| `queries` / `query_plan` / `search_plan` | 多轮查询计划（round/strategy/expression/fields） |
| `queries_executed` | 真实执行记录（材料快照 + 真实 HTTP 请求，含状态码） |
| `candidates` / `records` / `papers` / `works` | 全量候选（含 rank/score/decision/reasons/source_locator） |
| `ranked_results` / `results` | 排序结果（含 paper_id/rank/score/relevance/decision） |
| `included` / `selected`、`excluded`、`uncertain` | 三类判定子集 |
| `dedup` / `duplicates` | 重复组（kept/merged/basis），只标记不删除 |
| `evidence` / `claims` | 逐条证据与证据链（含真实短引） |
| `coverage` / `metrics` | 计数闭合的覆盖与指标 |
| `gaps` / `missing` | 缺口与遗漏说明 |
| `sources` | 来源定位、API URL、HTTP 状态、抓取时间 |
| `uncertainty` / `uncertainties` | 逐条不确定性 + 分类视图 |
| `checks` | 自查清单 S1–S10 |
| `result` | 嵌套主结果（family A 常用），包含 papers/records/coverage/gaps/search_report 等 |
| `changelog` / `change_log` / `steps` | 变更记录与可复现步骤 |
| `environment` | python 版本、依赖（stdlib-only）、网络使用情况 |
| `output_contract_fields` | 契约清单与落位方式 |

## 3. 产物文件

| 文件 | 内容 |
|---|---|
| `result.json` | 主结果（上述全部字段） |
| `screening.csv` | 逐条：rank/id/title/year/doi/decision/score/hits/reasons/source_locator |
| `duplicates.csv` | 重复组：kept_id/duplicate_id/kind/note |
| `search_strategy.json` | 概念-同义词组、布尔式、多轮计划、覆盖检查 |
| `search_report.md` | 人读报告（含复核方法） |
| `sources.json` | 来源清单 + 真实 API 调用日志 |
| `metrics.json` | 机器可读指标 |
| `run.log` | 追加式运行日志 |

## 4. 编号闭合关系（可复算）

- `coverage.total_raw = case 候选 + 材料抽取 + API 返回`
- `coverage.total_unique = len(candidates)`（去重后仍保留的记录数）
- `coverage.traceable_items = 有 source_locator 的记录数`，`traceability_ratio = traceable/total_unique`
- `metrics.included + metrics.excluded + metrics.uncertain = metrics.records`
- `metrics.duplicate_records = len(duplicates.csv 数据行) = coverage.duplicates_marked`
