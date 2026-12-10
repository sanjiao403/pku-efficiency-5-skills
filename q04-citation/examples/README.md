# 最小调用示例

> **本目录全部为 Skill 作者自造的合成示例，不是平台案例，也不是正式测试结果。**
> `example-result.json` / `example-crossref-result.json` 由下方命令真实生成，仅用于说明接口与产物形状。

## 1. 标准形状（结构化 records）

```bash
mkdir -p /tmp/q04-example/input
cp /skills/weekly-skill/examples/example-case.json /tmp/q04-example/input/case.json
python3 /skills/weekly-skill/scripts/q04_track.py \
  --case /tmp/q04-example/input/case.json --input /tmp/q04-example/input \
  --out /tmp/q04-example/output
python3 /skills/weekly-skill/scripts/verify_result.py \
  --out /tmp/q04-example/output --case /tmp/q04-example/input/case.json
```

预期：`example-citation-demo success`，`verify_result.py` 输出 `verdict=PASS 13/13`。
`example-result.json` 即上述命令的真实输出。

## 2. 真实库响应形状（Crossref `unstructured` + EuropePMC + 增量导入状态）

```bash
mkdir -p /tmp/q04-crossref/input
cp /skills/weekly-skill/examples/example-crossref-case.json /tmp/q04-crossref/input/case.json
python3 /skills/weekly-skill/scripts/q04_track.py \
  --case /tmp/q04-crossref/input/case.json --input /tmp/q04-crossref/input \
  --out /tmp/q04-crossref/output
python3 - <<'PY'
import json
r = json.load(open('/tmp/q04-crossref/output/result.json'))
print(r['status'], r['checks']['passed'], '/', r['checks']['total'])
print(json.load(open('/tmp/q04-crossref/output/coverage_audit.json'))['summary'])
print(json.load(open('/tmp/q04-crossref/output/verification.json'))['summary'])
PY
```

预期要点（可在输出里逐条核对）：

| 现象 | 在哪个产物里看 |
|-|-|
| 两条 `unstructured` 参考文献被解析出题名（一条还解析出 DOI） | `papers.csv` 的 `title`/`doi`/`raw_reference`/`parse_rule` |
| 每条边都有原文片段与来源定位 | `edges.csv` 的 `evidence_quote`/`source_locator`，或 `verification.json` |
| `reference-count=4` 但材料只给 3 条、`hitCount=3` 但只给 2 条 → 缺口 3 条带原因 | `coverage_audit.json` 的 `rows[].{declared,parsed_edges,missing,reason}` |
| organizer 的 `import_state=incremental_partial_batch_2_of_3` 被原样登记 | `coverage_audit.json` 的 `import_states[]` |
| 1/2/3 层扩展的增量曲线 | `recall_probe.json` 的 `curve[]` |

`example-crossref-result.json` 是上述命令的真实输出（`status=success`, `checks 11/11`）。

## 3. 确定性自检

```bash
python3 /skills/weekly-skill/scripts/determinism_check.py \
  --case /tmp/q04-example/input/case.json --input /tmp/q04-example/input --runs 3 --raw
```

预期 `verdict=PASS`：三个 `PYTHONHASHSEED` 下 `result.json` 等产物 sha256 完全相同。
