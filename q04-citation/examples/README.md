# 最小调用示例

> **本目录全部为 Skill 作者自造的合成示例，不是平台案例，也不是正式测试结果。**
> 输出文件 `example-result.json` 由下方命令真实生成，仅用于说明接口与产物形状。

```bash
# 在任意工作目录下（脚本路径按 Skill 安装位置 /skills/weekly-skill 解析）
mkdir -p /tmp/q04-example/input
cp /skills/weekly-skill/examples/example-case.json /tmp/q04-example/input/case.json
python3 /skills/weekly-skill/scripts/q04_track.py \
  --case /tmp/q04-example/input/case.json --input /tmp/q04-example/input \
  --out /tmp/q04-example/output
python3 -c "import json;d=json.load(open('/tmp/q04-example/output/result.json'));print(d['case_id'],d['status'])"
```

预期：`example-citation-demo success`（或 `partial`，取决于是否缺前向记录），并在输出目录
得到 `result.json / papers.csv / edges.csv / duplicates.csv / associations.csv / paths.json /
citation_report.md / evidence_log.json / sources.json / metrics.json / run.log`。

`example-result.json` 即上述命令在本仓库中的真实输出（`status=success`）。
