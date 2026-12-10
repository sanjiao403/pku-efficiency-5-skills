# 最小调用示例（合成示例，非官方案例结果）

> 本示例仅说明接口与完整流程；输出需自行运行生成，**不要**把下面的示意当作真实检索结论。

```bash
SKILL_DIR=/skills/weekly-skill   # 评测器安装位置；本地自测改成 skill/ 的实际路径
python3 "$SKILL_DIR/scripts/litsearch.py" \
  --case "$SKILL_DIR/examples/example-case.json" \
  --input "$SKILL_DIR/examples" \
  --out /tmp/litsearch-example-out \
  --work /tmp/litsearch-example-work \
  --network off
```

退出码（v5）：只要 `result.json` 写出来就返回 `0`（`status` 为 `success`/`partial`/`failed`，看文件）；
只有连兜底结果都写不成的硬故障才返回 `1`，argparse 用法错误返回 `2`。
产物在 `--out` 目录，主文件 `result.json`。

示意输出（截断，**示例**）：

```json
{
  "case_id": "example-001",
  "status": "partial",
  "question": "Does sleep deprivation impair memory consolidation?",
  "queries": [{"query_id": "Q1", "round": 1, "query": "\"sleep deprivation\" OR \"memory consolidation\""}],
  "candidates": [
    {"rank": 1, "title": "Sleep deprivation impairs memory consolidation in adults",
     "decision": "include", "score": 3.1, "source_locator": "case.json#records[0]",
     "reasons": ["命中纳入词：sleep, memory"]}
  ],
  "coverage": {"total_raw": 3, "total_unique": 3, "traceability_ratio": 1.0},
  "checks": {"passed": 10, "total": 10}
}
```
