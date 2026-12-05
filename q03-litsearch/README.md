# q03 · 学术文献检索 Skill

- 入口：`SKILL.md`；主脚本：`scripts/litsearch.py`（纯标准库）
- 输入：`/input/case.json`，兼容 `candidates[]` 与 `materials[{material_id,kind,snippet}]`；也扫描 `/input` 下 json/jsonl/csv/tsv/bib/ris/xml/md/txt/pdf
- 输出：`/app/output/result.json`（含 `case_id` 与 `output_contract` 全部字段）+ `screening.csv` / `duplicates.csv` / `search_strategy.json` / `search_report.md` / `sources.json` / `metrics.json`
- 自检：`result.json.checks` 的 S1–S10
- 运行：`python3 scripts/litsearch.py --case /input/case.json --input /input --out /app/output --work /app/work`
- 示例：`examples/`（合成，非官方案例）

详见 `SKILL.md` 与 `references/`。
