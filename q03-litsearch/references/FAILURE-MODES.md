# 异常矩阵与期望行为（FAILURE-MODES）

> **v5 退出码约定**：只要 `result.json` 写出来就返回 `0`（`status` 写在文件里）；
> 只有「连兜底 result.json 都写不成」的硬故障才返回 `1`，argparse 用法错误返回 `2`。
> 因此下表「退出码」列不再表达质量；看 `status` 列。

| 场景 | 触发条件 | 期望行为 | 退出码 | `status` / `gaps.kind` |
|---|---|---|---|---|
| case.json 缺失 | `/input/case.json` 不存在 | 仍写 `result.json`（空 `case_id`），`uncertainty` 说明，按纯材料工作 | 0 | `partial`/`failed` |
| case.json 非法 JSON | 解析异常 | 记录 `json.JSONDecodeError`，不崩溃 | 同上 | 同上 |
| case.json 形状未知 | 既无候选数组也无 materials | 递归结构识别；仍无则按空材料处理 | 0 | `failed` / `empty_result` |
| 只有 materials 片段 | `materials[].snippet` | 从文本抽书目记录，标 `source_db` 与 `material_id`；空片段跳过并记 `material_gaps` | 0 | `success` |
| 材料目录不存在 | `--input` 路径无效 | 记 `材料目录不存在`，继续用 case 内嵌候选 | 0 | `partial` |
| PDF 无文本层 | 扫描件/损坏 | `pdftotext` 与 stdlib 解析都失败 → 记「无可提取文本」，不猜测内容 | 0 | `partial` / `missing_metadata` |
| CSV 表头异常 | 未识别列名 | 用大小写不敏感别名映射；仍无标题则跳过该行 | 0 | `success`（记录跳过数） |
| 元数据缺失 | 缺 DOI/年份/作者/期刊/摘要 | 保留记录，写 `metadata_flags` 与 `metadata_missing`，计入 `gaps=missing_metadata` | 0 | `success`/`partial` |
| DOI 冲突 | 同 DOI 标题不一致 | 记 `gaps=conflict`，不自动取舍 | 0 | `success` |
| 空结果 | 无任何候选 | `status=failed`、`verdict=empty`、`gaps=empty_result`；**不编造文献** | 0 | `failed` |
| 全部待定 | 所有记录 `uncertain` | `status=partial`，说明缺判定依据 | 0 | `partial` |
| 网络限流 | HTTP 429 | 记 `rate_limited`，降级离线，继续交付 | 0 | `success`/`partial` |
| 权限不足 | HTTP 401/403 | 记 `access_denied`，**不绕过权限** | 0 | 同 |
| 网络超时/DNS 失败 | `URLError`/`TimeoutError` | 记 `error` 与 `url`，继续用离线候选 | 0 | 同 |
| 全部来源失败 | 无可达 API | `status=partial`（有离线候选）或 `failed`（无候选），已记录原因 | 0 | `partial`/`failed` |
| 输出目录不可写 | `PermissionError` | stderr 结构化报错，非 0 退出；需换 `--out` | 1 | 无产物（兜底也写不成） |
| 契约字段无法推断 | 输入无对应证据 | 保留键并写 `null`，登记 `output_contract_fields.unbound` | 0 | `partial`（若有 unbound） |

## 原则

1. **失败也要有产物**：除「输出目录不可写」外，任何异常都先写出 `result.json` 再退出；
   v5 起 partial/failed 都返回 0，退出码不再触发 Agent 重试。
2. **区分「空结果」与「检索失败」**：前者是诚实的 0 条，后者是接口问题；两者都不得用编造数据填充。
3. **状态与证据一致**：`checks`、`gaps`、`uncertainty`、`status` 互相印证，不做「静默成功」。
4. **预算保护**：联网请求有上限、超时与缓存；单案例秒级完成，避免占用运行预算。
