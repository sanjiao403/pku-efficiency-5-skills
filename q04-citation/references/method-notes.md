# 方法说明：方向、身份、剪枝与路径

## 1. 引用方向

所有边统一归一为 `A cites B`（A 的参考文献里有 B），再标注**相对种子的走法**：

| 原始字段 | 解释 | 结果 |
|-|-|-|
| `references` / `referenced_works` / `bibliography` / `refs`（挂在某论文下） | 该论文引用了列表里的工作 | `owner cites item`，走法 `backward` |
| `citations` / `cited_by` / `citing`（挂在某论文下） | 列表里的工作引用了该论文 | `item cites owner`，走法 `forward` |
| `{source,target}` / `{from,to}` 边表 | 左边引用右边 | 走法由层级差决定 |
| 边表带 `direction=cited_by` | 语义反转 | 已翻转并在 `evidence` 注明 |
| 材料只给被引列表、无上下文 | 无法确定相对方向 | 标 `lateral`/`outside`，计入 Q3 统计 |

`hop_direction` 取值：`backward`（沿参考文献向下）、`forward`（沿施引向上）、
`lateral`（同一层之间的横边）、`outside`（不在种子可达域内）。

## 2. 身份匹配与去重键（按优先级）

1. 显式 id 标签：`id / paper_id / ref_id / node_id / seed_id / openalex_id / pmid / arxiv / key`
2. `DOI`（大小写、`https://doi.org/` 前缀、尾标点全部归一；**必须真的匹配 DOI 正则**）
3. `arXiv` id
4. 标题归一化键（小写、去标点与 HTML 标签、副标题连字符统一）
5. 标题变体（去空格版、冒号/连字符前的主标题）
6. 模糊：标题相似度 ≥0.90 且年份差 ≤2 且（同首作者 或 一方作者缺失）

**DOI 冲突规则**：标题相同但 DOI 不同时，只有"同首作者"或"年份差 ≤1"才合并为版本；
否则判为**同名不同文**，两条都保留并写入 `duplicates.csv`（`kind=same_title_different_work`，
`action=kept_separate`）与 `uncertainty`。

**版本变体**：一方标题是另一方的前缀且剩余部分含 `preprint / extended / accepted /
supplementary / release / journal / conference / erratum / retraction / v1..v3 / 预印本 /
扩展版 / 会议版 / 期刊版` 时，判为同一工作的不同版本（`version_merge`）。

**同名不同文之外的冲突**：组内 DOI/年份/首作者互斥时标 `conflict:true`，字段值全部保留在
`merged_fields`，不擅自选一个。

## 3. 扩展、剪枝与停止判据

- 方向感知 BFS，默认 `--max-hops 2`、`--max-nodes 150`。
- 剪枝：深度 ≥1 且与种子的主题词覆盖度 < `--min-relevance`（默认 0.05）的节点不再向下扩展，
  但**仍保留在结果集中**，并写入 `pruned[]` 说明理由。
- 停止条件（写入 `stop_criteria`）：达到层数上限 / 达到节点预算 / 无新增节点 / 引用图穷尽 /
  低相关节点被剪枝。
- 覆盖度 = `|种子词 ∩ 节点词| / min(|种子词|,|节点词|)`，对标题+摘要+关键词计算。

## 4. 关联文献信号

| 信号 | 判定 | 强度 |
|-|-|-|
| `co_citation` | 同一批文献同时引用了 A 和 B | 每个共同施引者 +2.0 |
| `bibliographic_coupling` | A、B 共享同一批参考文献 | 每篇共同参考文献 +2.0 |
| `same_author` | 首作者相同 | +1.5 |
| `author_overlap` | 作者集合有交集 | +1.0 |
| `topic_overlap` | 除种子词外还有 ≥3 个共同主题词 | 最多 +1.5 |

已是"直接引用"关系（`A cites B` 或反向）的配对标 `relation_to_seed=direct_citation` 并排在后面，
与真正的平行工作区分。每条关联都给出 `signals[].evidence`（共同施引者/共同参考文献的 id）。

## 5. 路径与引用网络

- 路径：先做有向 BFS（只沿 `cites` 向下），再对不可达但无向连通的节点补路径，标
  `kind=mixed_direction` 并说明"需要至少一次前向走法"。
- 每跳给 `traversal`（backward/forward）、`citation_direction`（"A cites B"）、
  `source` 与 `source_locator`。
- 网络结构：`foundational_nodes` = 图内入度最高（被图内节点引用最多），`bridge_nodes` = 被
  多个图内节点共同引用，`recent_hotspots` = 年份最新，`components` = 无向连通分量。

## 6. 可核验性、确定性与层数取舍（v6）

### 6.1 自由文本参考文献解析（`scripts/citlib/refs.py`）

Crossref 的 `unstructured`、出版商纯文本 reference、`/input` 里的 md/bib 行，都是自由文本。
解析是**规则启发式 + 保守抽取**：

1. 去编号（`[3]`/`1.`）、去 DOI 尾巴，按句末标点切段（保护 `Jr.`/`vol.`/`pp.` 等缩写）；
2. 首段像作者列表（`Surname Initials`、`et al`、中文姓名顿号）→ 作者，姓名归一为
   `family initial`（与结构化响应同一套键，便于后续合并）；
3. 作者段之后第一个"不像出处"的段 → 题名；`In:`/`Proceedings`/`Journal of` 等段落判为出处；
4. 题名之后的带上下文年份优先，否则取最后一个四位年份；出处取题名后第一段像刊名的文本；
5. 抽到的字段才写入，其余留空；`raw_reference` 保留原文，`parse_rule` 记录命中规则。

没有题名也没有 DOI 的引用目标会被标 `unresolved=true`（占位），**不再冒充真实文献**。

### 6.2 覆盖审计（`coverage_audit.json`）

材料自带的计数（`reference-count` / `is-referenced-by-count` / `hitCount` 等）会被逐项
对账：`declared` vs 实际抽到的 `parsed_edges`，差额 `missing` 与原因写进 `rows[]`，
并同步进 `uncertainty`/`material_gaps`。**只比较、不补齐**——缺口绝不靠模型记忆填。
`import_states[]` 原样登记 organizer 的增量导入状态（如 `incremental_partial_batch_2_of_3`），
便于评审判断"材料本来就缺"还是"Skill 漏抽"。

### 6.3 确定性（`scripts/determinism_check.py`）

v5 的路径枚举与引用网络曾依赖 `set` 迭代顺序，`PYTHONHASHSEED` 变化会让 `paths` 的节点集合、
`citation_network` 的桥接节点变化 → 评审重跑看到不同产物。v6 的修法：

| 位置 | 修法 |
|-|-|
| BFS 邻接表 | 建表后按 `(pid, source, locator)` 排序 |
| 无向补全阶段 | `for start in sorted(seen)`（原 `list(seen)`） |
| 路径输出 | 先按 `(kind, depth, target_id)` 稳定排序，再按 `--max-paths` 截断 |
| 连通分量 | 栈扩展用 `sorted(adj)`；分量按 `(-size, 首节点)` 排序；`nodes` 输出排序 |
| 桥接/热点节点 | 排序键补 id，消除同分并列的不确定性 |
| 时间戳/耗时 | `--deterministic` 时冻结（`generated_at` 固定、`runtime_seconds`/`elapsed_ms` 归零） |

验收：`determinism_check.py --runs 3` 在 `PYTHONHASHSEED=1/2/3` 下比较归一化内容；
`--raw` 比较文件 sha256（三个 hash 必须相同）。

### 6.4 层数取舍（`recall_probe.json`）

在 `deepcopy` 上分别以 1/2/3 层重跑扩展，记录节点数、可达边数、路径数、增量与耗时。
默认 2 层是实测取舍：第 3 层通常新增 0 条边（材料引用图在 1–2 层内已穷尽），
多一层只增加运行成本。探针不改动正式结果。

## 7. 明确不做的事

- 不根据模型记忆补文献、补 DOI、补作者、补引用计数。
- 不把"引用计数"当作"引用列表"；只计数不给列表时记为材料缺口。
- 不做关键词检索、不做全文解析、不抓未授权全文。
- API 失败不做重试轰炸：超时 15s、总调用 ≤12 次、失败即降级。
- 不从 `unstructured` 文本里"猜"DOI：只认正则能匹配的真实 DOI 形状。
- 覆盖审计发现缺口时不补文献、不补计数，只登记原因。
