# 方法与可复算说明（METHOD）

本文件公开所有会影响结论的规则、权重与阈值，便于他人独立复算。

## 1. 概念抽取（ls_plan.plan_queries）

概念候选按优先级收集：

| 优先级 | 来源 |
|---|---|
| 100 | case 的 `concepts` / `key_concepts` / `inclusion_criteria` |
| 92 | `resources/lexicon.csv` 中能在问题里**原样**找到的多词条目 |
| 88 | 问题里的引号短语 |
| 76 | 缩写（`[A-Z][A-Z0-9]{1,5}`） |
| 65 | 词汇表单字命中 |
| 58 / 52 / 50 / 44 | 问题文本中「以泛词为分隔」的连续专业片段生成的 3 / 4 / 2 / 1 元短语 |
| +20 / +6 / +8 | 精确词汇表多词条目 / 子串命中 / 单字词表命中 |
| +6 | 片段内含缩写 |

过滤：泛词与停用词（见 `ls_plan.GENERIC_EN` / `STOP_ZH`）不单独成概念；
2 元短语需得分 ≥55 才入选（故无支撑的滑动窗口噪声会被丢弃）；
与已选概念 token Jaccard ≥0.5 或互为子集 → 视为冗余跳过。
默认 `--max-concepts 6`。

**分面合并**：概念 A 的词集是概念 B 的子集时合并成一组（术语并集，概念取更具体的 B），
避免同一片段被拆成多个 AND 条件。主检索式最多取 4 个分面（`facets`），其余进 `optional_concepts`
并只出现在 Round1 广召回。

## 2. 多轮查询

| Round | 策略 | 表达式 |
|---|---|---|
| 1 | broad | 概念词与同义词全部 OR（最大召回） |
| 2 | balanced | 分面之间 AND（精确率折中） |
| 3 | narrow | 主概念字段限定（title/abstract） |

`dialects` 给出各库可直接使用的参数：Crossref `query.bibliographic`、OpenAlex `search`、
EuropePMC 字段限定布尔式。

## 3. 元数据规范化

- DOI：去 `doi:`/`https://doi.org/` 前缀、小写、去尾随标点；`10.\d{4,9}/\S+` 校验；不合法标 `suspicious_doi`。
- 年份：正则取 `1500–2200` 的 4 位数；区间年份取末端值并记 `year_note`。
- 标题：NFKC → 折叠空白 → 去首尾标点 → 剥离误并入的期刊/预印本尾巴（`strip_venue_from_title`）。
- 作者：列表 / `;` / `and` / `&` 切分，去 `et al.`；缺失记 `missing_authors`。
- 完整度：`metadata_completeness = 1 - 0.20*缺标题 - 0.15*缺年份 - 0.15*缺DOI - 0.15*缺作者 - 0.15*缺期刊 - 0.10*缺摘要 - 0.10*DOI可疑`。

## 4. 去重（只标记，不删除）

| 规则 | 条件 | `duplicate_kind` |
|---|---|---|
| 1 | DOI 规范化后相同 | `same_doi` |
| 2 | 标题指纹（仅字母数字）相同且年份差 ≤1 | `same_title` |
| 3 | 标题 token Jaccard ≥0.90 且年份差 ≤1 | `near_title` |
| 4 | 短标题 token 包含率 ≥0.80（≥4 token）且年份差 ≤1 | `near_title_subset` |
| 5 | 同 DOI 但标题差异大 | 记入 `gaps=conflict`，不自动取舍 |

代表记录取「元数据完整度最高者（并列时有 DOI 者优先）」。其余记录保留，只写
`duplicate_of` / `duplicate_kind` / `duplicate_group`。

## 5. 相关性打分（rank_records）

`score = 概念匹配 + 短语奖励 + 时效 + 引用 + 元数据完整度 + 来源权威 - 重复惩罚`

| 组件 | 权重 |
|---|---|
| 标题命中概念 | 2.0 / 概念，按概念总数归一 |
| 摘要命中概念 | 1.2 / 概念 |
| 元数据命中概念 | 0.5 / 概念 |
| 问题原句出现在标题 | +1.0 |
| 时效（|2026-年| /25） | 0–0.8；超出年份范围 −0.5 |
| 引用数 `log1p(c)/log1p(500)` | 0–0.6 |
| 元数据完整度 | 0–0.6 |
| 来源权威（API 1.0 / case 材料 0.55 / 材料文件 0.5 / case 候选 0.6） | ×0.3 |
| 被标记为重复 | −0.15 |

`score_breakdown` 逐项写进每条记录，可复算。

## 6. 判定（screen_records）

- 有显式纳排条件：命中排除词 → `exclude`；命中纳入词（`require_all` 时需全部命中）→ `include`；
  部分命中 → `uncertain`；无命中 → `uncertain`。
- 无纳排条件：`score ≥1.2` 且命中概念数 ≥⌈概念总数/2⌉ → `include`；
  `score ≥0.5` 或命中 ≥1 个概念 → `uncertain`；否则 `exclude`。
- 元数据严重缺失（缺标题/DOI 可疑）只追加提示理由，不改变判定。
- `relevance` 映射：`direct`（命中≥60% 概念且 score≥0.8）/ `indirect` / `not_relevant`（exclude）/ `uncertain`。

## 7. 联网检索

- 端点：Crossref `api.crossref.org/works`、OpenAlex `api.openalex.org/works`、
  EuropePMC `ebi.ac.uk/europepmc/webservices/rest/search`。
- 默认 `--network auto`：离线候选 <5 条时才联网；`--network off` 完全离线；`always` 强制联网。
- 预算：`--max-api-calls`（默认 3，每来源 1 次）、`--timeout`（默认 8s）、1 次重试、指数退避。
- 缓存：`$WORK/cache/<sha1(url)>.json`，命中在 `sources.json` 标 `cached: true`。
- 失败一律写 `http_status` / `error` / `url`，并转成 `gaps`；**绝不用失败请求伪造结果**。

## 8. 自查清单（checks）

| 编号 | 判定 |
|---|---|
| S1 | 每条候选都有来源定位 |
| S2 | 不引入输入/API 之外的记录 |
| S3 | 元数据已规范化 |
| S4 | 去重只标记不删除 |
| S5 | 每条记录都有判定与理由 |
| S6 | 判定可解释（命中词或分数拆解） |
| S7 | 检索式覆盖全部概念 |
| S8 | output_contract 字段齐全 |
| S9 | 异常/空结果/网络失败如实记录 |
| S10 | 至少交付一条可核验候选（否则 status 必须为 failed） |
