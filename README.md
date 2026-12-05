# PKU 学术效率赛 5 期 · 文献检索与引文追踪 Skill

本仓库是 **2026 年 PKU 学术效率赛第五期（efficiency-5）** 两道检索类题目的公开作品：

| 目录 | 题目 | challenge_id | 内容 |
|---|---|---|---|
| [`q03-litsearch/`](q03-litsearch/) | 学术文献检索 | `challenge-a2909a72` | 可复核的文献检索 Skill：查询规划、关键词扩展、多库响应解析、去重、透明排序、来源与证据。 |
| [`q04-citation/`](q04-citation/) | 引文追踪与关联文献发现 | `challenge-60a8202d` | 方向感知的引文追踪 Skill：前后向扩展、版本/身份合并、关联发现、可解释路径、五方向覆盖。 |

## 使用

```bash
# 把目录装到 DSH 的 skills 下（评测器路径为 /skills/weekly-skill）
cp -r q03-litsearch /path/to/dsh-home/skills/weekly-skill
python3 /skills/weekly-skill/scripts/litsearch.py --case /input/case.json --input /input --out /app/output

cp -r q04-citation /path/to/dsh-home/skills/weekly-skill
python3 /skills/weekly-skill/scripts/q04_track.py --case /input/case.json --input /input --out /app/output
```

两个 Skill 都只用 Python 标准库，默认离线（只处理案例给定材料）；`--online` 时才访问
Crossref / OpenAlex / EuropePMC。不会编造文献、DOI、作者、年份或引用边。

## 说明

- 仓库只含 Skill 本体、合成示例与说明文档，不含任何官方案例、预制答案、账号或凭据。
- 示例中的 DOI（`10.0000/...`、`10.9000/...`）为合成占位，仅用于演示接口。
- 题目与评测由主办方提供；本仓库不代表官方评分结果。

## License

MIT（代码）；文档 CC BY 4.0。
