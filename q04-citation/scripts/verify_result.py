#!/usr/bin/env python3
"""独立复核器：只读 /app/output 的产物与 /input 的原始输入，重新核一遍关键口径。

用途：评审、他人或 Agent 可以在不信任 Skill 自述的前提下，用一条命令确认
  - result.json 可解析、case_id 与契约字段齐全；
  - edges.csv / papers.csv 每条都有来源定位、ID 引用可对上；
  - metrics 与实际行数一致（条数不会自说自话）；
  - verification.json 里每条边有标识符或原文片段；
  - coverage_audit.json 的缺口都有原因说明；
  - checks 的 passed/total 与 items 一致。

退出码：默认恒 0（判据看报告的 verdict）；--strict 时 FAIL 返回 1。
用法：
  python3 scripts/verify_result.py --out /app/output --case /input/case.json
  python3 scripts/verify_result.py --out /tmp/run --case case.json --json report.json
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys

# 只读复核器：不在 Skill 目录里留下 __pycache__
sys.dont_write_bytecode = True

DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")


def _load(path: str):
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return json.load(fh)


def _rows(path: str) -> list[dict]:
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
        return list(csv.DictReader(fh))


def _contract_fields(case_path: str) -> list[str]:
    if not case_path or not os.path.isfile(case_path):
        return []
    try:
        case = _load(case_path)
    except (OSError, ValueError):
        return []
    raw = None
    if isinstance(case, dict):
        for key in ("output_contract", "outputContract", "output_requirements"):
            if key in case:
                raw = case[key]
                break
    if raw is None:
        return []
    if isinstance(raw, str):
        return [t.strip() for t in re.split(r"[,;\n]", raw) if t.strip()]
    if isinstance(raw, list):
        return [x if isinstance(x, str) else str(x.get("name") or x.get("field") or "")
                for x in raw if x]
    if isinstance(raw, dict):
        for key in ("required_fields", "required", "fields", "properties"):
            if key in raw and isinstance(raw[key], (list, dict)):
                return list(raw[key])
        return [k for k in raw if not k.startswith("_")]
    return []


def check(out_dir: str, case_path: str) -> dict:
    items: list[dict] = []

    def add(code: str, ok: bool, detail: str) -> None:
        items.append({"code": code, "ok": bool(ok), "detail": detail})

    result_path = os.path.join(out_dir, "result.json")
    if not os.path.isfile(result_path):
        add("R1", False, f"缺少 {result_path}")
        return _report(items, out_dir, case_path)
    try:
        result = _load(result_path)
    except (OSError, ValueError) as exc:
        add("R1", False, f"result.json 不可解析：{exc}")
        return _report(items, out_dir, case_path)
    add("R1", isinstance(result, dict), "result.json 可解析为 JSON 对象")

    case_id = str(result.get("case_id") or "")
    want_id = ""
    if case_path and os.path.isfile(case_path):
        try:
            case = _load(case_path)
            if isinstance(case, dict):
                want_id = str(case.get("case_id") or case.get("caseId") or "")
        except (OSError, ValueError):
            pass
    if want_id:
        add("R2", case_id == want_id, f"case_id 回填一致：{case_id!r} vs 输入 {want_id!r}")
    else:
        add("R2", bool(case_id), f"case_id 非空：{case_id!r}（输入未提供可比对的 case_id）")

    contract = _contract_fields(case_path)
    missing = [f for f in contract if f not in result]
    add("R3", not missing, f"契约字段 {len(contract)} 个，缺 {len(missing)} 个"
                           + (f"：{missing}" if missing else ""))

    status = result.get("status")
    add("R4", status in ("success", "partial", "failed"),
        f"status 取值合法：{status!r}")

    edges = _rows(os.path.join(out_dir, "edges.csv"))
    papers = _rows(os.path.join(out_dir, "papers.csv"))
    metrics = result.get("metrics") or {}

    bad_src = [r for r in edges if not (r.get("source") and r.get("source_locator"))]
    add("R5", not bad_src, f"edges.csv {len(edges)} 行，缺 source/source_locator 的 {len(bad_src)} 行")

    bad_doi = []
    for r in edges:
        for key in ("from_doi", "to_doi"):
            val = (r.get(key) or "").strip()
            if val and not DOI_RE.match(val):
                bad_doi.append(f"{key}={val}")
    for r in papers:
        val = (r.get("doi") or "").strip()
        if val and not DOI_RE.match(val):
            bad_doi.append(f"doi={val}")
    add("R6", not bad_doi, f"DOI 形状检查：{len(bad_doi)} 处不合规"
                           + (f"（例：{bad_doi[:3]}）" if bad_doi else ""))

    unresolved = [r for r in papers
                  if str(r.get("unresolved", "0")) in ("1", "true", "True")
                  or not (r.get("title") or r.get("doi"))]
    add("R7", True, f"papers.csv {len(papers)} 行，其中 {len(unresolved)} 行为"
                    "只有标识符/缺题录的占位（应同时出现在 uncertainty/material_gaps）")

    m_edges = metrics.get("edges_total")
    m_papers = metrics.get("papers_total")
    add("R8", m_edges == len(edges) and m_papers == len(papers),
        f"metrics 与 CSV 一致：edges {m_edges} vs {len(edges)}，papers {m_papers} vs {len(papers)}")

    ver_path = os.path.join(out_dir, "verification.json")
    if os.path.isfile(ver_path):
        ver = _load(ver_path)
        vrows = ver.get("edges") or []
        unver = [r for r in vrows if not r.get("verifiable")]
        cov = len(vrows) == len(edges)
        add("R9", cov and not unver,
            f"verification.json {len(vrows)} 条边（与 edges.csv 一致={cov}），"
            f"其中 {len(unver)} 条无标识符也无原文片段")
        add("R10", bool((ver.get("inputs") or {}).get("case_sha256")) or not edges,
            "verification.inputs 记录了输入快照 sha256（可确认复核的是同一份材料）")
    else:
        add("R9", not edges, "未提供 verification.json（无引用边时可接受）")
        add("R10", True, "未提供 verification.json")

    audit_path = os.path.join(out_dir, "coverage_audit.json")
    if os.path.isfile(audit_path):
        audit = _load(audit_path)
        rows = audit.get("rows") or []
        no_reason = [r for r in rows if r.get("status") == "partial" and not r.get("reason")]
        add("R11", not no_reason,
            f"覆盖审计 {len(rows)} 项声明；{len(no_reason)} 项缺口无原因说明")
    else:
        add("R11", True, "未提供 coverage_audit.json（材料未声明计数时可接受）")

    checks = result.get("checks") or {}
    c_items = checks.get("items") or []
    passed = sum(1 for i in c_items if i.get("ok"))
    add("R12", checks.get("total") == len(c_items) and checks.get("passed") == passed,
        f"checks 自洽：声明 {checks.get('passed')}/{checks.get('total')}，"
        f"实际 {passed}/{len(c_items)}")

    add("R13", bool(result.get("uncertainties") or result.get("uncertainty")),
        "写了不确定性字段（无缺口时可接受为空结构，但字段必须在）")

    return _report(items, out_dir, case_path)


def _report(items: list[dict], out_dir: str, case_path: str) -> dict:
    passed = sum(1 for i in items if i["ok"])
    return {
        "artifact": "verify_result/v1.1.0",
        "out_dir": out_dir,
        "case": case_path,
        "verdict": "PASS" if passed == len(items) else "FAIL",
        "passed": passed,
        "total": len(items),
        "items": items,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="独立复核 q04 输出产物（只读）")
    ap.add_argument("--out", default="/app/output", help="产物目录（默认 /app/output）")
    ap.add_argument("--case", default="/input/case.json", help="原始 case.json（可选）")
    ap.add_argument("--json", default="", help="把报告另存为 JSON")
    ap.add_argument("--strict", action="store_true", help="FAIL 时返回退出码 1（默认恒 0）")
    ap.add_argument("--quiet", action="store_true", help="不打印逐项明细")
    args = ap.parse_args(argv)
    report = check(args.out, args.case)
    if not args.quiet:
        for item in report["items"]:
            print(f"[{'PASS' if item['ok'] else 'FAIL'}] {item['code']} {item['detail']}")
    print(f"verdict={report['verdict']} {report['passed']}/{report['total']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    if args.strict and report["verdict"] != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
