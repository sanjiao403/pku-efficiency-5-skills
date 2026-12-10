---
name: academic-literature-search
description: 学术文献检索（academic literature search）：把研究问题变成可复算的检索式，召回候选文献、逐条筛选排序并保留来源与证据，输出可复核的 result.json。当任务涉及学术文献检索、检索式/查询规划、关键词与同义词扩展、文献筛选与纳排、候选文献排序、去重、来源追溯、证据记录、遗漏与不确定性说明、PRISMA 式覆盖检查时使用。兼容两种输入：已给候选文献（candidates）或已给多库响应片段（materials）；也支持在允许联网时用 Crossref/OpenAlex/EuropePMC 做真实检索。只处理案例材料或真实 API 返回的记录，绝不编造文献、DOI、作者、年份或分数。
whenToUse: 需要围绕一个科研问题产出可追溯的候选文献集、检索式、筛选依据、证据与缺口说明时（read /input/case.json → 运行 scripts/litsearch.py → 复核 result.json）。
---

# 学术文献检索 Skill（academic-literature-search）

把「一个科研问题 + 案例材料」变成「一份**可复核**的文献检索结果」：
研究问题 → 概念拆解 → 同义词/缩写/跨语言扩展 → 多轮布尔式 → 候选召回（离线材料或真实 API）
→ 元数据校验 → 去重（只标记不删除）→ 可解释相关性排序 → 逐条筛选判定 → 结构化输出 + 证据 + 不确定性。

> 铁律：**只用案例材料或真实 API 返回的记录**。缺失的字段留空并登记，不猜、不补、不编造。

---

## 0. 最短路径（照抄执行，不要手改路径）

只跑**一个** `set -e` 代码块。脚本自己写出全部产物；正常情况下**不需要**任何额外工具调用。

```bash
set -eu
# 1) 定位 Skill 根目录：契约路径优先；失败时用脚本自身位置兜底
SKILL_DIR=/skills/weekly-skill
if [ ! -f "$SKILL_DIR/scripts/litsearch.py" ]; then
  ALT="$(find /skills /app /opt /workspace -maxdepth 6 -name litsearch.py -path '*/scripts/*' 2>/dev/null | head -n 1 || true)"
  if [ -n "$ALT" ]; then SKILL_DIR="$(cd "$(dirname "$ALT")/.." && pwd)"; fi
fi
# 2) 一条命令跑完；--out 必须是绝对路径 /app/output
python3 "$SKILL_DIR/scripts/litsearch.py" \
  --case /input/case.json --input /input --out /app/output --work /app/work
# 3) 自证：必须原样打印下面三行，然后结束
python3 - <<'PY'
import json
d = json.load(open('/app/output/result.json', encoding='utf-8'))
print('STATUS:', d.get('status'))
print('CHECKS:', (d.get('checks') or {}).get('passed'), '/', (d.get('checks') or {}).get('total'))
print('CASE_ID:', d.get('case_id'), '| UNBOUND:', (d.get('output_contract_fields') or {}).get('unbound'))
PY
```

**退出码语义（v5 起）**：只要 `result.json` 写出来就返回 `0`；`status` 可能是
`success` / `partial` / `failed`，质量状态只看文件里的 `status`，**不要用退出码判断成败**。
看到 `partial`/`failed` 时：不要重跑、不要重试、不要再写第二份 `result.json` 覆盖它，
在最终答复里如实说明缺口即可（重跑会烧掉 64 请求预算，且不会提高 judge 分）。

备用入口（同一条路径，用脚本自身位置定位，见 `scripts/run.sh`）：

```bash
bash /skills/weekly-skill/scripts/run.sh
```

脚本在 `/app/output` 写出：`result.json`、`screening.csv`、`duplicates.csv`、
`search_strategy.json`、`search_report.md`、`sources.json`、`metrics.json`。
`result.json` 一定包含 `case_id` 与 `case.json` 里 `output_contract` 声明的**全部字段**
（JSON Schema 形状也支持；契约要求但输入无证据的字段写 `null` 并登记 `unbound`，不编造）。

---

## 1. 判断树（按 case.json 实际形状选参数）

| 观察到的输入 | 采取的动作 |
|---|---|
| case.json 有 `candidates` / `records` / `papers` 等候选数组 | 默认即可；脚本按结构识别，不依赖字段名 |
| case.json 有 `materials: [{material_id, kind, snippet}]` | 默认即可；脚本从片段里抽书目记录并标注来源库（Crossref/EuropePMC/OpenAlex…） |
| `/input` 下有 json/jsonl/csv/tsv/bib/ris/xml/md/txt/**pdf** | 默认即可；脚本逐个扫描并保留 `source_locator`（文件#行号/条目号） |
| 候选 ≥5 条 | 默认 `--network auto` **不联网**（省预算）；这符合「只在给定材料内工作」的约束 |
| 候选 <5 条且允许联网 | `auto` 会自动联网一次；如需强制联网用 `--network always` |
| case 声明离线（`allow_network:false` / `offline:true`） | 脚本自动 `--network off`，不要覆盖 |
| 想更宽召回 | `--max-concepts 8 --per-source 25`；想更省时间 `--max-api-calls 2` |
| 只想看前 K 条 | `--top-k 10`（`screening.csv` 仍全量，不截断证据） |
| `result.json` 里 `checks` 有 FAIL | 先如实交付；只有明显的输入路径错误才允许重跑一次，修不了就在 `uncertainty` 里说明，不要伪造 |
| `status=failed` 且 `uncertainty` 说明无候选 | **这是诚实结果**：不要为了好看编造文献；在最终答复里说明缺口 |

只有在脚本**无法**从材料中读出某条真实信息（例如案例文本里语言描述的额外限制）时，
才由 Agent 自己补充到 `result.json` 的 `notes` / `uncertainty`，并保留原始证据位置。

---

## 2. 输出契约（output_contract）

平台可能在 `case.json` 里声明不同的字段家族，脚本会**逐字段落位**：

- 家族 A：`case_id / status / result / claims / uncertainties / changelog`
- 家族 B：`case_id / status / question / queries / candidates / ranked_results / evidence / coverage / metrics`

`result.json` 顶层同时包含（超集）：

| 字段 | 含义 |
|---|---|
| `case_id` / `status` | 输入标识 / `success` \| `partial` \| `failed` |
| `summary` / `verdict` / `run_status` | 一句话结论 / `complete\|partial\|empty\|cannot_verify` / `{state, reason}` |
| `question` / `criteria` / `scope` | 研究问题 / 纳入排除条件 / 年份与来源范围 |
| `queries` / `queries_executed` / `search_strategy` | 多轮查询计划 / 实际执行记录（含 HTTP 状态）/ 概念-同义词-布尔式 |
| `keyword_expansion` | 每个扩展词的 `kind`（abbreviation/variant/synonym/translation）与 `source_basis` |
| `candidates` / `records` / `papers` | 全量候选（含 rank/score/decision/reasons/source_locator） |
| `ranked_results` / `included` / `excluded` / `uncertain` | 排序结果与三类判定 |
| `dedup` / `duplicates` | 重复组（`kept`/`merged`/`basis`）；**只标记，不删除** |
| `evidence` / `claims` | 逐条证据（命中词、短引、分数组件、来源定位） |
| `coverage` / `metrics` | 计数闭合的覆盖与指标 |
| `gaps` | `empty_result\|conflict\|missing_metadata\|access_denied\|rate_limited\|suspected_miss` |
| `sources` | 全部来源：文件定位、API URL、HTTP 状态、抓取时间、是否缓存 |
| `uncertainty` / `uncertainties` | 逐条不确定性与分类视图 |
| `checks` | 机器可判定的自查清单（S1–S10） |
| `output_contract_fields` | 原始契约字段清单与落位方式（native/alias/null-no-source） |
| `steps` / `changelog` | 可复现步骤与变更记录 |

**契约字段无法从输入推断时**：键仍然存在，值为 `null`，并在 `output_contract_fields.unbound`
与 `uncertainty` 中说明「无对应证据，未编造」。

---

## 3. 关键方法（为什么可复核）

1. **查询规划**：概念来自 ① case 的 concepts/inclusion_criteria；② 问题文本按泛词切分出的
   连续专业片段（2–4 元短语）；③ 通用术语表 `resources/lexicon.csv`（缩写、同义说法、中英对照）。
   每个术语都带 `sources` 标注来源，不凭空生成。
2. **多轮**：Round1 广召回（概念内 OR）→ Round2 平衡（分面 AND）→ Round3 收敛（字段限定）。
   重叠概念会合并分面，避免「NLRP3」与「NLRP3 inflammasome activation」被当成两个 AND 条件而伤召回。
3. **去重只标记**：DOI 规范化 → 标题指纹 → 标题 Jaccard≥0.90 → 包含率≥0.80（多库常见的
   带期刊尾巴/副标题版本）。重复记录**全部保留**，只加 `duplicate_of`；同 DOI 标题冲突进 `gaps=conflict`。
4. **可解释排序**：`screen_records` 给出 include/exclude/uncertain 与具体理由（命中的纳入/排除词、
   分数拆解、元数据问题、重复标记）；有显式纳排条件时以条件优先，无条件下用公开阈值。
5. **元数据校验**：DOI 去前缀/小写、年份解析、标题 NFKC 折叠、期刊尾巴剥离；只做规范化与标记，
   不改写为不确定的值。
6. **异常如实**：空结果 → `status=failed` + `gaps=empty_result`；429 → `rate_limited`；
   401/403 → `access_denied`；超时/网络失败 → 记录 `error` 与 URL，继续用离线候选产出 `partial`。

---

## 4. 失败处理

| 情况 | 脚本行为 | 你该做什么 |
|---|---|---|
| `/input/case.json` 不存在或坏 JSON | 仍写 `result.json`，`case_id` 为空并在 `uncertainty` 说明 | 检查路径；若任务给了别的入口，用 `--case` 指过去 |
| case.json 形状不认识 | 递归按结构找候选列表/materials，找不到就按空材料处理 | 读原始文件确认，必要时用 `--input` 指材料目录 |
| 原材料只有 PDF | `pdftotext` 优先，缺失时用标准库 zlib 解析内容流；失败则记录「无可提取文本」 | 不要凭猜测补正文 |
| 联网限流/超时 | 记录状态码与错误，降级为离线，`status` 可能为 `partial` | 可降低频率重试；不要绕过权限 |
| 输出目录不可写 | 向 stderr 报错，非 0 退出 | 换 `--out`（如 `/app/work/out`），仍要把 `result.json` 交到 `/app/output` |
| 全部候选待定 / `status=partial` | `result.json` 已写出，`gaps` 记录原因 | **直接如实交付，不要重跑**（退出码仍是 0；重跑烧预算） |

**自检/环境检查**：`python3 "$SKILL_DIR/scripts/litsearch.py" --selfcheck`
（检查 Python 版本、标准库、术语表与三个开放 API 的可达性，不写任何数据。）

---

## 5. 限制（写清楚，别越界）

- **不声称召回率/覆盖率**：离线工作只覆盖案例给定快照；联网只覆盖所查数据库当时的返回。
- **不抓未授权全文**：只调用免密钥的开放元数据 API（Crossref / OpenAlex / EuropePMC），不绕权限。
- **不做单篇精读、全文解析、写作润色、资料库整理**（本题范围之外）。
- **相关性打分是词面+元数据的可解释近似**，不是同行评审结论，不评价研究质量或偏倚。
- **不验证输入记录本身的真实性**；输入元数据自相矛盾时记入 `uncertainty`，不擅自更正。
- 词面匹配可能漏掉同义改写；跨语言任务可扩充 `resources/lexicon.csv` 后重跑。

---

## 6. 资源与复用

| 路径 | 用途 |
|---|---|
| `scripts/litsearch.py` | 唯一入口（CLI，纯标准库，`--help` 列出全部参数） |
| `scripts/ls_core.py` | 文本/标识符/PDF/材料解析、case 形状自适应、契约投影 |
| `scripts/ls_plan.py` | 概念抽取、术语扩展、多轮布尔式、覆盖检查 |
| `scripts/ls_retrieve.py` | 候选召回：case 内嵌 / materials 片段 / 材料文件 / 三个真实 API |
| `scripts/ls_analyze.py` | 元数据校验、去重标记、可解释排序、判定、自查 |
| `scripts/ls_report.py` / `ls_compat.py` | 结构化输出与 output_contract 兼容层 |
| `resources/lexicon.csv` | 通用术语/缩写/中英对照表，**可直接按领域扩充** |
| `references/OUTPUT-CONTRACT.md` | 字段字典与兼容说明 |
| `references/METHOD.md` | 方法、权重、阈值、可复算说明 |
| `references/FAILURE-MODES.md` | 异常矩阵与期望行为 |
| `examples/` | 最小调用示例（合成，非官方结果） |

运行环境：CPython ≥ 3.9，仅标准库；无需安装、无第三方包、无网络也能工作（联网为可选增益）。
