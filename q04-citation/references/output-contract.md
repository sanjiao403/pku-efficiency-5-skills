# 输出契约与字段说明

本文件解释 `result.json` 每个字段的含义、取值域与"怎么复核"。

## 1. 顶层

| 字段 | 类型 | 说明 |
|-|-|-|
| `case_id` | str | 原样回填 `case.json` 的 `case_id`；缺失时用文件名兜底并在 `uncertainty` 标注 |
| `status` | str | `success` = 种子+边+契约全部就绪；`partial` = 有缺口但可用；`failed` = 无种子且无题录/输入不可解析 |
| `summary` | str | 一句话主结果（方向计数、覆盖、去重、关联、路径、状态） |
| `result` | obj | 主结果块（见第 3 节） |
| `claims` | list | 证据链：每条 claim 可回指 `source_id` / `location` / `evidence` |
| `uncertainties` | obj | `{summary, items[], human_review[]}`，`human_review` 是需要人工确认的条目 |
| `changelog` | list | 真实运行记录：`{step, action, detail}`，含降级/联网/去重等事件 |
| `checks` | obj | Q1–Q8 自检；`items[].ok=false` 表示有实质问题 |
| `metrics` | obj | 规模与计数（论文/边/层/去重/关联/路径/耗时/联网调用） |
| `verification` | obj | 可核验性包：`summary`、`inputs{case_sha256,materials[]}`、`edges[]`（标识符+原文片段）、`papers[]`、`unverifiable[]`、`replay` |
| `coverage_audit` | obj | 声明计数对账：`summary`、`rows[]{owner,kind,declared,parsed_edges,missing,status,reason}`、`import_states[]` |
| `recall_probe` | obj | 1/2/3 层扩展曲线：`curve[]{nodes_reached,edges_covered,marginal_edges,...}`、`recommendation` |
| `sources` | list | 所有数据源：`case.json`、`file:…`、`api:…`、`derivation`（算法） |
| `evidence` | obj | 边缘证据策略、种子解析方法、样例边（前 5 条） |
| `outputs` | obj | 产出的文件名映射（相对 `/app/output`） |
| `contract` | obj | `covered`（命中内置映射）/`auto_filled`（兜底，需人工校正）/`fields`（逐字段去向） |

## 2. output_contract 适配

`case.json` 的 `output_contract` 支持四种形状，脚本都能吃：

```json
{"case_id":"案例标识","result":"主结果","claims":"证据链"}
[ "case_id", "status", "result" ]
{"required_fields":["case_id","status","result"]}
{"fields":{"case_id":{"description":"案例标识"}}}
```

内置别名映射（大小写与下划线不敏感）：`case_id / status / result / claims / uncertainties /
changelog / summary / outputs / evidence / sources / metrics / papers / edges / duplicates /
paths / report / seed / gaps / queries / notes / findings / coverage / method`。

未命中映射时按字段描述启发式猜测，并在 `contract.auto_filled` 中列出；**这就是要人工回填的地方**。

## 3. `result` 块

| 键 | 内容 |
|-|-|
| `seed` | 种子身份与 `source_ref`；`inferred=true` 表示按连接度推断 |
| `trace_results` | 边表（同 `edges.csv`）：`direction` 相对种子的走法，`layer` 层级，`relation` 关系类型，`related_basis` 一句话依据，`source_ref` 可回指定位 |
| `trace_summary` | 每层方向计数、停止理由、`material_gaps`、`pending_reason` |
| `papers` | 可达 + 不连通但保留的题录；`unresolved=true` 表示只有标识符 |
| `duplicates` | 重复/版本/同名不同文组；只标记不删除 |
| `merge_records` | 同一 identity 吸收多条记录的证据 |
| `paths` | 种子→远端路径，逐跳方向与来源 |
| `related_works` | 非直接引用但同脉络的平行工作对 + 信号明细 |
| `citation_network` | 奠基性节点 / 桥接节点 / 近期热点 / 连通分量 |
| `aspect_coverage` | 五个方向各一条，`status ∈ checked_no_issue｜checked_findings｜no_data｜unchecked` |
| `material_gaps` | 材料层面的缺口（引用计数与列表不符、未连通记录、未解析字段…） |
| `run_status` / `verdict` / `verdict_basis` | 状态、结论与结论依据 |
| `report` | 与人读 `citation_report.md` 一致的摘要说明 |

## 4. CSV 列

- `papers.csv`: `id,title,doi,year,first_author,authors,venue,venue_kind,arxiv,pmid,depth_from_seed,relevance,rank_score,cited_by_count,unresolved,flags,labels,source_count,sources,doi_url,identifiers,raw_reference,parse_rule,verifiable_id`
- `edges.csv`: `from_id,from_title,from_doi,to_id,to_title,to_doi,relation,hop_direction,depth_from_seed,confidence,source,source_locator,evidence,to_verifiable_id,evidence_quote,verifiable`
- `duplicates.csv`: `group_id,members,member_titles,match_key,reason,confidence,kind,action,merged_fields,evidence_records,conflict`
- `associations.csv`: `paper_a,paper_a_title,paper_a_doi,paper_b,paper_b_title,paper_b_doi,relation_to_seed,score,why,signals,depth_a,depth_b,topic_relevance`

## 5. 复核入口（给评审/他人）

1. `edges.csv` 任取一行 → 按 `source` + `source_locator` 回到原文件/API URL 复核；
   `evidence_quote` 是同一份材料里的原文片段，`to_verifiable_id` 是可独立解析的 DOI/URL。
2. `verification.json` 的 `inputs.materials[].sha256` 固化本次读到的材料快照——
   复核者据此确认自己看的是同一份输入；`edges[].quote_method` 说明片段是怎么取的
   （`json-record` / `line:N`）。
3. `coverage_audit.json` 的 `rows[]` 给出"材料声明 vs 实际抽出"的差额与原因；
   `import_states[]` 原样登记 organizer 的增量导入状态，不做解读。
4. `duplicates.csv` 的 `evidence_records` 给出合并依据的原始定位。
5. `paths.json` 任取一条路径 → 逐跳 `citation_direction`("A cites B") 可在 `edges.csv` 中定位。
6. `sources.json` 的 `online_calls` 记录每次 API 请求的 URL 与状态，可重放。
7. `python3 scripts/verify_result.py --out <产物目录> --case <case.json>` 一条命令跑完
   13 项独立检查（契约、来源定位、DOI 形状、metrics 自洽、可核验覆盖、checks 自洽）。
8. `python3 scripts/determinism_check.py --case … --input …` 验证重复运行内容一致；
   加 `--raw` 走字节级比较（入口自动带 `--deterministic`）。
