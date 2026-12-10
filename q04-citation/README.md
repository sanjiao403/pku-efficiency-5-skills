# citation-track v1.1.0（q04 · 引文追踪与关联文献发现）

平台把本目录装到 `/skills/weekly-skill`，用官方 DSH 在每个固定案例上执行：
读 `/input/case.json` + `/input/task.md`，把结果写到 `/app/output`。

## 一条命令

```bash
python3 /skills/weekly-skill/scripts/q04_track.py \
  --case /input/case.json --input /input --out /app/output
python3 /skills/weekly-skill/scripts/verify_result.py \
  --out /app/output --case /input/case.json        # 13 项独立复核
```

## 目录

```
SKILL.md                     唯一入口说明（frontmatter / 最短路径 / 判断树 / 契约 / 异常表）
scripts/q04_track.py         主入口（纯标准库，退出码恒 0，判据看 result.json）
scripts/verify_result.py     独立复核器（只读产物，PASS/FAIL + 逐项 detail）
scripts/determinism_check.py 跨 PYTHONHASHSEED 重复运行一致性检查
scripts/citlib/              text/identity/refs/ingest/analyze/verify/emit/online
references/output-contract.md 字段、CSV 列与复核入口
references/method-notes.md    方向判定、去重键、路径/停止判据、确定性、覆盖审计
examples/                     合成示例（含一个真实 Crossref/EuropePMC 响应形状的例子）
templates/                    result.json 手工兜底骨架
```

## 产物（/app/output）

`result.json`（必需，含契约全部字段 + case_id + status + checks Q1–Q11）、
`papers.csv`、`edges.csv`、`duplicates.csv`、`associations.csv`、`paths.json`、
`citation_report.md`、`evidence_log.json`、`sources.json`、`metrics.json`、`run.log`，
以及 `verification.json`（标识符+原文片段+材料 sha256）、`coverage_audit.json`（声明计数对账）、
`recall_probe.json`（1/2/3 层召回曲线）。

## 版本与依赖

- v1.1.0：在 v1.0.0（平台实测 74.67）上只做**加法**——确定性排序、自由文本参考文献解析、
  可核验三件套、独立复核器；不改既有字段语义、不改去重/方向判定。
- Python 3.10+（用到 `X | Y` 类型注解），仅标准库；无第三方依赖；默认离线，`--online` 才联网。
- 资源：21 个 UTF-8 文本文件 / 约 333KB / 无 symlink（上限 50 文件、500KB 单文件、2MB 总量）。

详细方法见 `references/method-notes.md`，字段说明见 `references/output-contract.md`。
