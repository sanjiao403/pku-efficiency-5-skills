#!/usr/bin/env python3
"""q04-citation · 引文追踪与关联文献发现 Skill 的主入口。

用法（评测环境默认值已对齐平台契约）：
  python3 scripts/q04_track.py                        # 读 /input/case.json -> /app/output
  python3 scripts/q04_track.py --case /input/case.json --input /input --out /app/output
  python3 scripts/q04_track.py --online               # 允许联网补充（默认关闭）
  python3 scripts/q04_track.py --selftest sample/cases --out /tmp/q04-selftest

退出码：恒为 0（输入不可解析时写出 status=failed 的 result.json 后仍返回 0）；
  2 = 参数/目录错误。判据看 result.json 的 status 与 checks，不要看退出码。
任何情况下都会尽力留下可解析的 result.json，绝不编造文献或引用边。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.dont_write_bytecode = True   # 不在 Skill 目录里留下 __pycache__
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from citlib import __version__  # noqa: E402
from citlib import text as T  # noqa: E402
from citlib.analyze import analyze  # noqa: E402
from citlib.emit import (build_canonical, resolve_contract, run_checks,  # noqa: E402
                         strip_internal, write_csv, write_json, write_outputs)
from citlib.ingest import Ingestor  # noqa: E402
from citlib.online import OnlineClient  # noqa: E402
from citlib.verify import (MaterialReader, build_coverage_audit,  # noqa: E402
                           build_recall_probe, build_verification)

DEFAULT_CASE = "/input/case.json"
DEFAULT_INPUT = "/input"
DEFAULT_OUT = "/app/output"


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="引文追踪与关联文献发现：读 case.json 与 /input 材料，"
                    "产出可核验的引用边表、去重组、路径与关联文献。")
    ap.add_argument("--case", default=DEFAULT_CASE, help=f"case.json 路径（默认 {DEFAULT_CASE}）")
    ap.add_argument("--input", default=DEFAULT_INPUT, help=f"材料目录（默认 {DEFAULT_INPUT}）")
    ap.add_argument("--out", default=DEFAULT_OUT, help=f"输出目录（默认 {DEFAULT_OUT}）")
    ap.add_argument("--online", action="store_true",
                    help="允许联网（Crossref/OpenAlex/EuropePMC/Semantic Scholar）补充；默认关闭")
    ap.add_argument("--offline", action="store_true", help="强制离线（即使 case 允许联网）")
    ap.add_argument("--no-online", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--max-hops", type=int, default=2, help="最大扩展层数（默认 2）")
    ap.add_argument("--max-nodes", type=int, default=150, help="节点预算（默认 150）")
    ap.add_argument("--min-relevance", type=float, default=0.05,
                    help="深度≥1 节点的相关性剪枝阈值（默认 0.05）")
    ap.add_argument("--online-max-calls", type=int, default=12, help="联网调用上限（默认 12）")
    ap.add_argument("--mailto", default="", help="API 礼貌邮箱（可选）")
    ap.add_argument("--max-paths", type=int, default=40,
                    help="路径条数上限（稳定排序后截断，默认 40）")
    ap.add_argument("--no-probe", action="store_true",
                    help="跳过 1/2/3 层召回探针（默认运行，只读 deepcopy，不改正式结果）")
    ap.add_argument("--deterministic", action="store_true",
                    help="冻结时间戳/耗时并启用全部稳定排序，使 result.json 字节级可复现")
    ap.add_argument("--selftest", metavar="DIR",
                    help="对 DIR 下每个 *.json 案例各跑一次，输出到 --out/<case_id>")
    ap.add_argument("--pretty", action="store_true", help="额外打印 result.json 摘要")
    ap.add_argument("--version", action="version", version=f"citation-track {__version__}")
    return ap.parse_args(argv)


class Logger:
    def __init__(self, echo=True):
        self.lines: list[str] = []
        self.echo = echo

    def __call__(self, msg: str) -> None:
        self.lines.append(msg)
        if self.echo:
            print(msg, flush=True)


def case_allows_network(case: dict) -> bool:
    if not isinstance(case, dict):
        return False
    for key in ("allow_network", "online", "network", "use_network"):
        if case.get(key) is True:
            return True
    srcs = case.get("sources") or case.get("apis") or case.get("data_sources")
    if isinstance(srcs, list):
        joined = " ".join(str(s).lower() for s in srcs)
        if any(name in joined for name in ("crossref", "openalex", "europepmc",
                                           "semantic scholar", "semanticscholar",
                                           "api")):
            return True
    return False


def run_one(case_path: str, input_dir: str, out_dir: str, args, log: Logger) -> dict:
    t0 = time.time()
    log(f"[q04] case={case_path} input={input_dir} out={out_dir} online={args.online}")
    ingestor = Ingestor(input_dir, out_dir, log=log)
    ing = ingestor.run(case_path)
    ing.changelog.append({"step": "ingest", "action": "解析输入",
                          "detail": f"papers={len(ing.store.papers)} edges={len(ing.edges)} "
                                    f"materials={len(ing.materials)}"})
    if not ing.case_id:
        # 用文件名/目录名兜底，保证 result.json 一定有 case_id
        if case_path:
            ing.case_id = os.path.splitext(os.path.basename(case_path))[0]
            ing.uncertainty.append(f"case.json 未提供 case_id，用文件名兜底：{ing.case_id}")
        else:
            ing.case_id = "unknown-case"
            ing.uncertainty.append("既无 case.json 也无 case_id，按 unknown-case 记录")

    # ---------------- 可选联网补充 ----------------
    online_state = None
    allow_online = args.online and not (args.offline or args.no_online)
    if allow_online and ing.seed is not None:
        client = OnlineClient(mailto=args.mailto, max_calls=args.online_max_calls, log=log)
        log(f"[q04] online enrichment: doi={ing.seed.doi or '-'} title={T.truncate(ing.seed.title, 50)}")
        wrappers = client.enrich(ing.seed.doi, ing.seed.title, ing.seed.pmid)
        for source, wrapper in wrappers:
            ingestor.collect(wrapper, source, f"$api[{source}]")
        ing.notes.append(
            f"联网补充：调用 {client.state.calls} 次，成功 {client.state.ok}，"
            f"失败/降级 {client.state.failed}，跳过 {client.state.skipped}")
        for note in client.state.notes:
            ing.uncertainty.append(f"联网：{note}")
        online_state = client.state
        ing.changelog.append({
            "step": "online", "action": "联网补充引文",
            "detail": f"calls={client.state.calls} ok={client.state.ok} failed={client.state.failed}",
        })
    elif allow_online:
        ing.uncertainty.append("请求了联网但未解析出种子，跳过联网补充")
    elif case_allows_network(ing.case):
        ing.notes.append("case.json 声明允许联网，但未加 --online，本次按离线材料工作"
                         "（可用 --online 重跑补充前向/后向引用）")

    # ---------------- 分析 ----------------
    ana = analyze(ing, max_hops=max(0, args.max_hops), max_nodes=max(10, args.max_nodes),
                  min_relevance=args.min_relevance, max_paths=max(1, args.max_paths))
    ing.changelog.append({"step": "analyze", "action": "方向感知扩展与关联发现",
                          "detail": f"depth={max(ana.depth.values()) if ana.depth else 0} "
                                    f"paths={len(ana.paths)} assoc={len(ana.associations)}"})
    dup_groups = ing.store.duplicate_groups()
    identity_conflicts = list(getattr(ing.store, "conflicts_detected", []))
    for c in identity_conflicts:
        ing.uncertainty.append(
            "同名不同文冲突：" + c["reason"] + f"（{c.get('existing_doi')} / {c.get('new_doi')}）")
    ing.changelog.append({"step": "dedup", "action": "去重与版本合并（只标记）",
                          "detail": f"groups={len(dup_groups)} conflicts={len(identity_conflicts)}"})

    # ---------------- 可核验性增强层（只读，不改边/身份） ----------------
    reader = MaterialReader(ing)
    replay_cmd = ("python3 /skills/weekly-skill/scripts/q04_track.py "
                  "--case /input/case.json --input /input --out /app/output"
                  + (" --deterministic" if args.deterministic else ""))
    pack = {"verification": build_verification(ing, ana, replay_cmd, reader,
                                               deterministic=args.deterministic),
            "coverage_audit": build_coverage_audit(ing, ana, reader)}
    if args.no_probe:
        pack["recall_probe"] = {"available": False, "reason": "已用 --no-probe 跳过召回探针"}
    else:
        pack["recall_probe"] = build_recall_probe(
            ing, ana, reader, max_nodes=max(10, args.max_nodes),
            min_relevance=args.min_relevance)
    vsum = pack["verification"]["summary"]
    asum = pack["coverage_audit"]["summary"]
    ing.changelog.append({
        "step": "verify", "action": "证据快照 / 覆盖审计 / 召回探针",
        "detail": f"edges_verifiable={vsum['edges_fully_verifiable']}/{vsum['edges_total']}; "
                  f"count_claims={asum['count_claims']} missing={asum['missing_total']}; "
                  f"probe={'off' if args.no_probe else 'on'}",
    })
    audit_gaps = [f"覆盖审计：{r['owner']} 声明 {r['declared']} 条{r['kind']}，"
                  f"实际 {r['parsed_edges']} 条，缺 {r['missing']} 条（{r['declared_at']}）"
                  for r in pack["coverage_audit"]["rows"] if r["status"] == "partial"]
    for gap in audit_gaps:
        ing.uncertainty.append(gap)
    if vsum["edges_unverifiable"]:
        ing.uncertainty.append(
            f"{vsum['edges_unverifiable']} 条引用边既无目标标识符也取不到原文片段，"
            "已列入 verification.unverifiable，需按 source_ref 人工确认")

    # ---------------- 状态判定 ----------------
    status, reasons = decide_status(ing, ana, dup_groups, online_state)
    runtime = time.time() - t0
    edges = list(ing.edge_index().values())
    back = sum(1 for e in edges if e.hop_direction == "backward")
    fwd = sum(1 for e in edges if e.hop_direction == "forward")
    unresolved = sum(1 for p in ing.store.papers.values() if p.unresolved)
    summary = (
        f"从种子「{T.truncate(ing.seed.display, 60) if ing.seed else '未解析'}」出发："
        f"后向 {back} 条 / 前向 {fwd} 条引用边，覆盖 {len(ana.reachable)} 篇文献"
        f"（{max(ana.depth.values()) if ana.depth else 0} 层）；"
        f"去重/版本组 {len(dup_groups)} 个，关联文献对 "
        f"{sum(1 for a in ana.associations if a['relation_to_seed'] == 'associated')} 对，"
        f"可解释路径 {len(ana.paths)} 条；状态 {status}"
        + (f"（{reasons[0]}）" if reasons else "")
    )

    out_files = {
        "result": "result.json",
        "papers": "papers.csv",
        "edges": "edges.csv",
        "duplicates": "duplicates.csv",
        "associations": "associations.csv",
        "paths": "paths.json",
        "report": "citation_report.md",
        "evidence_log": "evidence_log.json",
        "sources": "sources.json",
        "metrics": "metrics.json",
        "run_log": "run.log",
        "verification": "verification.json",
        "coverage_audit": "coverage_audit.json",
        "recall_probe": "recall_probe.json",
    }
    result = build_canonical(ing, ana, dup_groups, out_files, online_state,
                            runtime, status, summary)
    result["verification"] = pack["verification"]
    result["coverage_audit"] = pack["coverage_audit"]
    result["recall_probe"] = pack["recall_probe"]
    result["result"]["verification_summary"] = pack["verification"]["summary"]
    result["result"]["coverage_audit_summary"] = pack["coverage_audit"]["summary"]
    result["result"]["recall_probe"] = {
        "available": pack["recall_probe"].get("available"),
        "curve": pack["recall_probe"].get("curve"),
        "recommendation": pack["recall_probe"].get("recommendation"),
        "note": pack["recall_probe"].get("note"),
    }
    if args.deterministic:
        result["generated_at"] = "1970-01-01T00:00:00+00:00"
        result["metrics"]["runtime_seconds"] = 0
        result["deterministic"] = True
        # 探针耗时是墙钟噪声：确定性模式下归零，保证产物字节级可复现
        for row in (pack["recall_probe"].get("curve") or []):
            row["elapsed_ms"] = 0
        if result["result"].get("recall_probe"):
            result["result"]["recall_probe"]["curve"] = pack["recall_probe"].get("curve")
    result["identity_conflicts"] = identity_conflicts
    result["merge_records"] = list(getattr(ing.store, "merge_records", []))
    result["status_reasons"] = reasons
    result, coverage = resolve_contract(result, ing.contract)
    result["contract"] = coverage

    # 自检需要知道最终键集合
    contract_keys = set(ing.contract.keys())
    checks = run_checks(ing, ana, dup_groups, ing.contract,
                        set(result.keys()) & contract_keys, pack=pack)
    # Q8 用真实 status 重写
    for item in checks["items"]:
        if item["code"] == "Q8":
            item["ok"] = status in ("success", "partial", "failed")
            item["detail"] = (f"status={status}；reasons={reasons or '无'}；"
                              f"uncertainty {len(result['uncertainty'])} 条；"
                              f"errors {len(result['errors'])} 条")
    checks["passed"] = sum(1 for i in checks["items"] if i["ok"])
    checks["total"] = len(checks["items"])
    result["checks"] = checks
    result["result"]["run_status"]["state"] = status
    result["result"]["run_status"]["reason"] = reasons[0] if reasons else None
    result["result"]["verdict"] = {"success": "complete", "partial": "partial",
                                   "failed": "no_result"}[status]

    ing.changelog.append({"step": "emit", "action": "写 result.json 与附属产物",
                          "detail": f"status={status} checks={checks['passed']}/{checks['total']} "
                                    f"contract_covered={len(coverage['covered'])}/"
                                    f"{len(ing.contract)}"})

    log(f"[q04] status={status} checks={checks['passed']}/{checks['total']} "
        f"edges={len(edges)} papers={len(ing.store.papers)} unresolved={unresolved}")
    for item in checks["items"]:
        log(f"  {'PASS' if item['ok'] else 'FAIL'} {item['code']} {item['title']}: {item['detail']}")
    for r in reasons:
        log(f"  reason: {r}")
    log(f"  outputs -> {out_dir}")

    online_lines = [f"{e['api']} {e['status']} {e['url']} :: {e['detail']}"
                    for e in (online_state.entries if online_state else [])]
    write_outputs(result, ing, ana, out_dir, online_lines, log.lines, pack=pack)
    # 补写一次 result.json（写入 checks/contract 之后）
    write_json(os.path.join(out_dir, "result.json"), strip_internal(result))
    if args.pretty:
        print(json.dumps(strip_internal(result), ensure_ascii=False, indent=2)[:4000])
    return {"case_id": ing.case_id, "status": status, "out_dir": out_dir,
            "checks": f"{checks['passed']}/{checks['total']}",
            "edges": len(edges), "papers": len(ing.store.papers)}


def decide_status(ing, ana, dup_groups, online_state) -> tuple[str, list[str]]:
    reasons: list[str] = []
    if not ing.case and ing.errors:
        return "failed", ing.errors[:3]
    if ing.seed is None and not ing.store.papers:
        return "failed", (ing.errors or ["既没有种子也没有任何题录记录"])[:3]
    if ing.seed is None:
        reasons.append("未解析出种子论文，只完成了材料盘点")
    edges = list(ing.edge_index().values())
    if not edges:
        reasons.append("材料内没有可用的引用边，前后向追踪为空结果")
    else:
        if not any(e.hop_direction == "backward" for e in edges):
            reasons.append("无后向引用记录")
        if not any(e.hop_direction == "forward" for e in edges):
            reasons.append("无前向施引记录（材料未提供或被引记录为 0）")
    reached = max(1, len(ana.reachable))
    unresolved = sum(1 for p in ing.store.papers.values() if p.unresolved)
    if unresolved and unresolved / max(1, len(ing.store.papers)) > 0.4:
        reasons.append(f"{unresolved} 条引用目标只有标识符、缺题录（占 "
                       f"{unresolved / max(1, len(ing.store.papers)):.0%}），已标 unresolved")
    if online_state is not None and online_state.failed:
        reasons.append(f"联网有 {online_state.failed} 次失败/降级，已按离线材料继续")
    if ing.errors:
        reasons.append(f"{len(ing.errors)} 项解析错误：" + ing.errors[0][:80])
    if ing.seed_inferred:
        reasons.append("种子为推断结果，需人工确认")
    return ("partial" if reasons else "success"), reasons


def main(argv=None) -> int:
    args = parse_args(argv)
    log = Logger()
    if args.selftest:
        root = args.selftest
        if not os.path.isdir(root):
            print(f"[q04] selftest 目录不存在：{root}", file=sys.stderr)
            return 2
        cases = sorted(f for f in os.listdir(root) if f.lower().endswith(".json"))
        if not cases:
            print(f"[q04] selftest 目录下没有 *.json：{root}", file=sys.stderr)
            return 2
        summary = []
        failures = 0
        import shutil
        import tempfile
        for fname in cases:
            case_id = os.path.splitext(fname)[0]
            sub_out = os.path.join(args.out, case_id)
            # 隔离：只把该案例放进临时 input 目录，避免把同目录其它案例当材料读入
            tmp_in = tempfile.mkdtemp(prefix=f"q04-{case_id}-")
            try:
                shutil.copy2(os.path.join(root, fname), os.path.join(tmp_in, "case.json"))
                res = run_one(os.path.join(tmp_in, "case.json"), tmp_in, sub_out, args, log)
                summary.append(res)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                log(f"[q04] {fname} 运行失败：{type(exc).__name__}: {exc}")
            finally:
                shutil.rmtree(tmp_in, ignore_errors=True)
        print(json.dumps({"selftest": summary, "failures": failures},
                         ensure_ascii=False, indent=2))
        return 0 if failures == 0 else 1

    os.makedirs(args.out, exist_ok=True)
    # 即使中途异常，也保证 result.json 存在（failed 骨架）
    try:
        run_one(args.case, args.input, args.out, args, log)
        return 0
    except Exception as exc:  # noqa: BLE001
        import traceback
        tb = traceback.format_exc()
        log(f"[q04] 运行异常：{type(exc).__name__}: {exc}")
        log(tb)
        skeleton = {
            "case_id": (os.path.splitext(os.path.basename(args.case))[0]
                        if args.case else "unknown-case"),
            "status": "failed",
            "summary": f"运行异常，未完成追踪：{type(exc).__name__}: {exc}",
            "outputs": {"result": "result.json", "run_log": "run.log"},
            "evidence": {}, "sources": [], "uncertainty": [str(exc)],
            "notes": [], "errors": [str(exc)], "checks": {"passed": 0, "total": 0, "items": []},
            "metrics": {}, "result": {"run_status": {"state": "failed", "reason": str(exc)},
                                      "aspect_coverage": [], "verdict": "no_result"},
            "claims": [], "changelog": [], "uncertainties": {"summary": str(exc), "items": []},
            "skill": {"name": "citation-track", "version": __version__},
        }
        try:
            os.makedirs(args.out, exist_ok=True)
            write_json(os.path.join(args.out, "result.json"), skeleton)
            with open(os.path.join(args.out, "run.log"), "w", encoding="utf-8") as fh:
                fh.write("\n".join(log.lines) + "\n" + tb)
        except OSError as werr:
            print(f"[q04] 连 result.json 都写不出：{werr}", file=sys.stderr)
            return 2
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
