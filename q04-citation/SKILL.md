---
name: citation-track
description: >
  引文追踪与关联文献发现：从种子论文出发做方向感知的前向/后向引用扩展，输出每条引用边
  可回指的来源、层级与依据；识别共被引/文献耦合/作者/主题关联的平行工作；给出
  seed→远端文献的可解释引用路径；合并预印本/会议版/期刊版并保留合并证据，区分同名不同文。
  触发词：引文追踪、引用追踪、参考文献、施引文献、被引文献、共被引、文献耦合、关联文献、
  引用网络、证据路径、文献去重、身份合并、citation tracking、forward/backward citation、
  co-citation、bibliographic coupling、reference graph、seed paper、citation network。
  不负责普通关键词检索、全文阅读、引文内容理解或未经授权的数据抓取。
---

# citation-track · 引文追踪与关联文献发现

给定一篇**种子论文**和一份引文材料（`/input/case.json`，可能还有 `/input` 下的 json/csv/md/bib），
沿引用关系"顺藤摸瓜"，产出**每一条都能回指来源**的文献集与证据。核心原则：

> **只处理给定材料或真实 API 返回；绝不编造文献、引用边、元数据或数据源。**

## 0. 最短路径（照做即可，不要自由发挥）

```bash
# ① 一条命令跑完解析→扩展→去重→写出（默认读 /input/case.json，写 /app/output）
python3 /skills/weekly-skill/scripts/q04_track.py \
  --case /input/case.json --input /input --out /app/output

# ② 若命令提示"材料内没有可用的引用边"或前向记录缺失，且本题允许联网，再补一次：
python3 /skills/weekly-skill/scripts/q04_track.py \
  --case /input/case.json --input /input --out /app/output --online

# ③ 读 /app/output/result.json 的 checks / uncertainty / aspect_coverage，确认无 FAIL
# ④ 只补真实缺口：材料里确实存在但脚本未识别的字段，可手写补进 result 的对应字段；
#    缺的文献一律写进 uncertainty / material_gaps，不要凭记忆补文献。
```

脚本幂等、纯标准库、单案例秒级。**退出码恒为 0**（只有参数/目录错误才是 2）——判据看 `result.json`
的 `status`（`success/partial/failed`）与 `checks`，不要用退出码判断成败；输入坏掉时也会写出 `failed` 骨架。
**先跑脚本拿到完整骨架，再考虑手工增强**；不要一上来手写 result.json。

## 1. 何时使用 / 何时不用

| 用 | 不用 |
|-|-|
| 给了一篇种子论文，要找它的方法/数据出处（后向）与后续改进/批评（前向） | 只有主题词、没有种子论文（用关键词检索类 Skill） |
| 要给出"谁引用了谁"的边表且每条可复核 | 要读全文/抽取引文语境句子（本 Skill 不做引文内容理解） |
| 要合并同一工作的预印本/会议版/期刊版 | 要抓取未授权全文或翻墙数据源 |

## 2. 输入自适应判断树（脚本已内置，Agent 只需理解）

```
读 /input/case.json
├─ case_id 在 keys: case_id / id / caseId …
├─ output_contract 形状: {字段:说明} | [字段…] | {required_fields:[…]} | {fields:{…}}
├─ 种子: seed / seed_paper / seed_doi / task.md 里的"种子论文：…" / DOI 反查
│   └─ 都找不到 → 取引用图中连接度最高的题录并**标注为推断**（uncertainty）
├─ 论文集: papers / records / works / nodes / candidates / documents / 任意含 title|doi 的列表
├─ 引用边: edges / links / citations / relations / reference_graph / 含 source+target 的列表
│          以及嵌套在论文下的 references / cited_by / referenced_works / citations
└─ 只有引用计数没有列表 → 记录"该方向材料不可得"，不补造
```

材料目录 `/input` 下其它文件会自动摄入：`.json/.jsonl`、`.csv/.tsv`（自动识别边表列
`source/target`、`from/to`、`citing/cited`）、`.bib`、`.md/.txt/.yaml`（抽 DOI 与题录行）。
识别不了的字段不猜，写进 `notes` / `uncertainty`。

**联网（可选，默认关）**：仅当 `case.json` 声明允许（`allow_network:true` 或 sources 列出
Crossref/OpenAlex/EuropePMC/Semantic Scholar）或显式加 `--online` 时启用；每次超时 15s、
总调用上限 12 次，失败/限流/无权限一律降级并写入 `sources.json` 的 `online_calls`。

## 3. 输出契约

写 `/app/output/`：`result.json`（必需）+ `papers.csv` + `edges.csv` + `duplicates.csv` +
`associations.csv` + `paths.json` + `citation_report.md` + `evidence_log.json` + `sources.json` +
`metrics.json` + `run.log`。

`result.json` **顶层** = `case_id` + `case.json` 里 `output_contract` 声明的**全部字段** + 默认字段：

```jsonc
{
  "case_id": "…", "status": "success|partial|failed",
  "result": {
    "seed": {seed_id,title,doi,year,inferred,source_ref},
    "trace_results": [{direction:"backward|forward|lateral", layer, from_id, to_id,
                       relation, related_basis, source_ref, citation_direction}],
    "trace_summary": {per_layer, backward_total, forward_total, stop_reason, material_gaps},
    "papers": [...], "duplicates": [...], "merge_records": [...],
    "paths": [{target_id, depth, kind, note, hops:[{traversal, citation_direction, source_ref}]}],
    "related_works": [...], "citation_network": {foundational_nodes, bridge_nodes, recent_hotspots},
    "aspect_coverage": [{aspect, status, count, summary}],   // 5 个方向都必须出现
    "material_gaps": [...], "run_status": {state, reason},
    "verdict": "complete|partial|no_result", "verdict_basis": "…", "report": "…"
  },
  "claims": [{claim_id, text, kind, source_id, location, evidence}],
  "uncertainties": {summary, items[], human_review[]},
  "changelog": [{step, action, detail}],
  "checks": {passed,total,items[{code,title,ok,detail}]},
  "sources": [...], "evidence": {...}, "metrics": {...}, "contract": {covered,auto_filled}
}
```

契约字段名不在内置映射时，脚本会按字段描述兜底填充并在 `contract.auto_filled` 中标记，
**Agent 应检查该列表并手工校正**（这是最常见的丢分点）。

## 4. 五个方向（aspect_coverage 必须逐面登记）

| aspect | 做什么 | 无数据时 |
|-|-|-|
| `forward_backward_trace` | 后向找方法/数据出处，前向找改进/批评；多层扩展 + 剪枝 + 停止判据 | `no_data` 并说明"材料未提供该方向记录" |
| `related_discovery` | 共被引 / 文献耦合 / 作者重叠 / 主题词重叠，给关联理由，与直接引用分开 | `checked_no_issue` + count 0 |
| `citation_network` | 奠基性节点（图内被引最多）、桥接节点、近期热点、连通分量 | 无引用边则 `no_data` |
| `path_explanation` | seed→远端文献的最短路径，逐跳标 `traversal`(backward/forward) 与 `citation_direction`（"A cites B"） | `no_data` |
| `dedup_identity` | DOI>标题>标题+首作者±年>模糊；版本词（preprint/extended/journal…）识别；同名不同文单独成组 | `checked_no_issue` |

## 5. 异常处置（脚本已实现，Agent 只如实转述）

| 场景 | 行为 |
|-|-|
| 种子无引文 / 材料只有空 `references`/`citing` | `status=partial`；`aspect_coverage` 记 `no_data`；不补造 |
| 只有被引列表不给方向 | 边标 `lateral`/`outside` 并注明依据；Q3 自检会显示数量 |
| 同名歧义（同标题不同 DOI 且作者/年份不相容） | 判"同名不同文"，两条都保留，写入 `duplicates.csv` 与 `uncertainty` |
| 跨库字段冲突（DOI/年份/作者不一致） | 保留各方字段值于 `merged_fields`，组标 `conflict:true` |
| 预印本/会议版/期刊版 | 合并为同一 identity 并记录 `merge_records`；或分组标 `version_merge` |
| 撤稿/更正 | 题名或 `type` 命中 `retraction/erratum/correction` 时在 `papers.flags` 标记 |
| 接口限流/无权限/超时 | 降级为离线材料，`sources.json` 记录 `rate_limited`/`no_permission`/`network_error` |
| case.json 不可解析/无种子且无题录 | `status=failed`，仍写出可解析的 `result.json` 并说明所需形状 |
| 引用目标只有 ID 没有题录 | 建 `unresolved` stub，标注来源，绝不补标题/作者 |

## 6. 已知限制

- 不做关键词检索、不做全文/引文语境语义判断；`relation` 字段由题名字面线索推断，属启发式。
- 联网默认关闭；开放引文库本身有缺失（新预印本常无施引记录），结果只代表材料与 API 的并集。
- 相关性剪枝阈值默认 0.05，只影响"是否继续向下扩展"，被剪枝节点仍保留在结果集中。
- 判分口径以 `checks`（Q1–Q8）+ `aspect_coverage` + `uncertainty` 为准，不要为了让 status=success 而删证据。

## 7. 资源

- `scripts/q04_track.py`：唯一入口；`scripts/citlib/`：text/identity/ingest/analyze/emit/online。
- `references/output-contract.md`：字段逐项说明与契约适配示例。
- `references/method-notes.md`：方向判定、去重键、路径与停止判据的设计说明。
- `examples/example-case.json` + `examples/README.md`：**合成的**最小调用示例（非官方案例）。

版本 1.0.0 · 纯标准库 · DSH 0.2.2-rc.5 实测。
