# q04 · 引文追踪与关联文献发现 Skill

- 入口：`SKILL.md`；主脚本：`scripts/q04_track.py`（纯标准库）
- 输入：`/input/case.json`（seed + references/citing/edges 等），兼容 json/csv/bib 材料
- 输出：`/app/output/result.json`（含 `case_id` 与 `output_contract` 全部字段）+ `edges.csv` / `papers.csv` / `duplicates.csv` / `paths.json` / `associations.csv` / `citation_report.md`
- 覆盖：前后向追踪、关联发现、引用网络、路径解释、去重/身份合并；`aspect_coverage` 逐面登记
- 运行：`python3 scripts/q04_track.py --case /input/case.json --input /input --out /app/output`
- 示例：`examples/`（合成，非官方案例）

详见 `SKILL.md` 与 `references/`。
