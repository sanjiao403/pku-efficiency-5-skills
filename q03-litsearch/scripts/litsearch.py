#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""litsearch.py —— 学术文献检索 Skill 的主入口（纯 Python 标准库）。

一条命令完成：
  读 case.json（形状自适应） -> 抽取候选（离线材料 / 真实 API） -> 查询规划
  -> 元数据校验 -> 去重（只标记） -> 可解释排序 -> 判定筛选 -> 结构化输出

用法（最短路径）：
  python3 scripts/litsearch.py --case /input/case.json --input /input --out /app/output

退出码（对 Agent 友好：只要 result.json 写出来就算跑完，不再用退出码表达质量）：
  0 = 已写出 result.json（status 可能是 success / partial / failed，一律看 result.json）
  1 = 连兜底 result.json 都没写成（环境不可写等硬故障）
  2 = 用法错误（argparse，未写出结果）

说明：v5 起 partial 不再返回 3。退出码 3 会被 Agent 误判成“跑失败”而重跑，
烧掉 64 请求预算；质量状态只写在 result.json 的 status 字段，judge 读文件不读退出码。
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ls_analyze  # noqa: E402
import ls_core  # noqa: E402
import ls_plan  # noqa: E402
import ls_report  # noqa: E402
import ls_retrieve  # noqa: E402

VERSION = ls_core.VERSION
DEFAULT_CASE = "/input/case.json"
DEFAULT_INPUT = "/input"
DEFAULT_OUT = "/app/output"
DEFAULT_WORK = "/app/work"


class Logger:
    def __init__(self, path=None, quiet=False):
        self.lines = []
        self.path = path
        self.quiet = quiet

    def __call__(self, msg=""):
        s = str(msg)
        self.lines.append(s)
        if not self.quiet:
            print(s, flush=True)

    def flush(self):
        if self.path:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write("\n".join(self.lines) + "\n")
            except OSError:
                pass


def find_skill_dir():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.dirname(here)


def selfcheck(log):
    """检查运行环境：python 版本、标准库、网络可达性（不写任何用户数据）。"""
    log("[selfcheck] litsearch.py v%s" % VERSION)
    log("  python: %s" % sys.version.split()[0])
    ok = True
    for mod in ("json", "csv", "urllib.request", "zlib", "xml.etree.ElementTree", "difflib"):
        try:
            __import__(mod)
            log("  import %s: OK" % mod)
        except Exception as e:
            ok = False
            log("  import %s: FAIL %s" % (mod, e))
    sd = find_skill_dir()
    log("  skill dir: %s" % sd)
    for rel in ("SKILL.md", "scripts/litsearch.py", "resources/lexicon.csv"):
        p = os.path.join(sd, rel)
        log("  %s: %s" % (rel, "OK" if os.path.exists(p) else "MISSING"))
    # 网络探测（只发 HEAD 到明确允许的开放 API）
    import urllib.request

    for name, url in (
        ("crossref", "https://api.crossref.org/works?rows=1&query=test"),
        ("openalex", "https://api.openalex.org/works?per-page=1&search=test"),
        ("europepmc", "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=test&format=json&pageSize=1"),
    ):
        t0 = time.time()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": ls_retrieve.USER_AGENT})
            with urllib.request.urlopen(req, timeout=6) as r:
                r.read(64)
            log("  net %s: OK (%.2fs)" % (name, time.time() - t0))
        except Exception as e:
            log("  net %s: FAIL %s: %s" % (name, type(e).__name__, str(e)[:120]))
    log("[selfcheck] stdlib best-effort; 联网检索失败会自动降级为离线模式并如实记录")
    return ok


def load_case(case_path, log):
    if not case_path or not os.path.exists(case_path):
        log("[warn] case.json 不存在：%s" % case_path)
        return None, f"case.json 不存在（{case_path}）"
    try:
        raw = ls_core.load_json(case_path)
    except (OSError, json.JSONDecodeError) as e:
        log("[warn] case.json 解析失败：%s" % e)
        return None, f"case.json 解析失败（{type(e).__name__}: {e}）"
    return raw, ""


def decide_status(records, binding, retrieval, case, case_error):
    """决定 status。规则透明、可复核。"""
    if not records:
        return "failed", "未获得任何可核验候选（不编造文献）"
    partial_reasons = []
    if case_error:
        partial_reasons.append(case_error)
    if not case.get("case_id"):
        partial_reasons.append("case_id 缺失")
    if binding.get("unbound"):
        partial_reasons.append("output_contract 字段未绑定：" + ", ".join(binding["unbound"]))
    on = retrieval.get("online", {})
    if on.get("attempted") and on.get("failed_providers") and not on.get("ok_providers"):
        partial_reasons.append("全部联网来源失败，仅使用离线候选")
    if retrieval.get("totals", {}).get("after_exact_dedup", 0) < 1:
        partial_reasons.append("去重后无候选")
    if all(r.get("decision") == "uncertain" for r in records) and records:
        partial_reasons.append("全部候选为待定，缺少判定依据")
    if partial_reasons:
        return "partial", "；".join(partial_reasons)
    return "success", ""


def build_uncertainty(case, plan, records, dup_report, retrieval, binding, case_error, status):
    u = []
    if case_error:
        u.append("输入问题：" + case_error)
    for n in case.get("notes", [])[:8]:
        u.append("case 解析：" + n)
    if not case.get("case_id"):
        u.append("case.json 未提供 case_id；result.json 的 case_id 为空，需上游补齐")
    for x in plan.get("uncovered", [])[:5]:
        u.append("检索式覆盖：" + json.dumps(x, ensure_ascii=False))
    miss = [r for r in records if r.get("metadata_flags")]
    if miss:
        u.append(f"{len(miss)} 条候选存在元数据缺失/待核验标记（见 screening.csv 的 metadata_flags）")
    if not records:
        u.append("未获得任何候选：既没有 case 内嵌记录、材料中也未抽到可用文献，且（如尝试）联网检索未返回可用结果")
    for d in dup_report.get("conflicts", []):
        u.append("来源冲突：" + json.dumps(d, ensure_ascii=False)[:300])
    if dup_report.get("n_groups"):
        u.append(f"{dup_report['n_groups']} 组重复仅被标记，未删除；如需唯一集合请按 duplicate_of 过滤")
    on = retrieval.get("online", {})
    if on.get("attempted"):
        for e in on.get("log", []):
            if not e.get("ok"):
                u.append(f"联网来源失败：{e.get('provider')} {e.get('http_status') or ''} {e.get('error')}")
        if on.get("cached"):
            u.append("部分结果为本地缓存响应（cache），已在 sources.json 标注")
    else:
        u.append("未执行联网检索：" + str(on.get("reason")))
    for f in binding.get("unbound", []):
        u.append(f"output_contract 字段 `{f}` 在本案例输入中无对应证据，已置 null 且未编造")
    if status == "failed":
        u.append("status=failed：没有可核验的文献结果；这不是“检索结果为空”的结论，而是输入/网络不足")
    # 去重
    seen, out = set(), []
    for x in u:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _main(argv=None):
    ap = argparse.ArgumentParser(
        prog="litsearch.py",
        description="学术文献检索 Skill 主入口：case.json -> 可复核候选集/筛选依据/证据/来源/状态",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python3 litsearch.py --case /input/case.json --input /input --out /app/output\n"
            "  python3 litsearch.py --case sample/case-a/case.json --input sample/case-a --out out-a --network off\n"
            "  python3 litsearch.py --selfcheck\n"
        ),
    )
    ap.add_argument("--case", default=DEFAULT_CASE, help="case.json 路径（默认 /input/case.json）")
    ap.add_argument("--input", default=DEFAULT_INPUT, help="材料目录（默认 /input，自动扫描 json/csv/md/txt/pdf/bib/ris/xml）")
    ap.add_argument("--out", default=DEFAULT_OUT, help="输出目录（默认 /app/output）")
    ap.add_argument("--work", default=DEFAULT_WORK, help="工作/缓存目录（默认 /app/work）")
    ap.add_argument("--network", choices=["auto", "off", "always"], default=None,
                    help="联网策略：auto（离线优先，候选<5 才联网）/ off / always（默认跟随 case 声明，否则 auto）")
    ap.add_argument("--per-source", type=int, default=20, help="每个 API 每次请求的返回条数（默认 20）")
    ap.add_argument("--max-api-calls", type=int, default=3, help="联网请求总上限（默认 3：每个来源最多 1 次，控制预算）")
    ap.add_argument("--timeout", type=float, default=8.0, help="单次 HTTP 超时秒数（默认 8）")
    ap.add_argument("--max-concepts", type=int, default=6, help="最多保留的概念数（默认 6）")
    ap.add_argument("--top-k", type=int, default=0, help="如需只保留前 K 条候选进入 result.candidates（0=全部；screening.csv 始终全量）")
    ap.add_argument("--selfcheck", action="store_true", help="只检查运行环境与网络可达性，不运行检索")
    ap.add_argument("--quiet", action="store_true", help="减少 stdout 输出")
    args = ap.parse_args(argv)

    if args.selfcheck:
        log = Logger(None, args.quiet)
        ok = selfcheck(log)
        return 0 if ok else 1

    t_start = time.time()
    log = Logger(os.path.join(args.work, "litsearch.log"), args.quiet)
    log("=" * 72)
    log(f"[litsearch] v{VERSION} start {ls_core.now_iso()}")
    log(f"  skill_dir = {find_skill_dir()}")
    log(f"  case={args.case} input={args.input} out={args.out} work={args.work}")

    # 1. 读 case
    raw_case, case_error = load_case(args.case, log)
    case = ls_core.normalize_case(raw_case if raw_case is not None else {}, source=args.case)
    if raw_case is None:
        case["notes"] = list(case.get("notes", [])) + [case_error]
    log(f"[1/7] case 解析完成：query={case.get('query')!r} concepts={len(case.get('concepts') or [])} "
        f"case_records={len(case.get('records') or [])} contract={'yes' if case.get('output_contract') is not None else 'no'}")

    # 2. 查询规划
    lex_path = os.path.join(find_skill_dir(), "resources", "lexicon.csv")
    plan = ls_plan.plan_queries(case, lexicon_path=lex_path, max_concepts=args.max_concepts)
    log(f"[2/7] 查询规划：概念 {plan['concepts']}")
    log(f"      布尔式：{plan.get('expression') or '(无)'}")

    # 3. 检索/抽取
    network = args.network if args.network else case.get("network_policy", "auto")
    if network == "off" or case.get("network_policy") == "off":
        network = "off"
    cache_dir = os.path.join(args.work, "cache") if args.work else None
    log(f"[3/7] 召回候选（network={network}，离线优先）...")
    records, retrieval = ls_retrieve.collect_all(
        case, args.input, plan, network=network, cache_dir=cache_dir,
        per_source=args.per_source, max_calls=args.max_api_calls, timeout=args.timeout,
    )
    log(f"      case={retrieval['totals']['case_candidates']} material={retrieval['totals']['material_records']} "
        f"online={retrieval['totals']['online_records']} -> 去重后 {retrieval['totals']['after_exact_dedup']}")
    on = retrieval.get("online", {})
    if on.get("attempted"):
        for e in on.get("log", []):
            log(f"      [api] {e.get('provider')} ok={e.get('ok')} http={e.get('http_status')} n={e.get('n_results')} "
                f"err={e.get('error')}")
    else:
        log(f"      [api] 未联网：{on.get('reason')}")

    # 4. 元数据校验
    issues = ls_analyze.validate_metadata(records)
    log(f"[4/7] 元数据校验：{len(issues)} 条有缺失/待核验标记")

    # 5. 去重（只标记）
    dup_report, _groups = ls_analyze.detect_duplicates(records)
    log(f"[5/7] 去重：{dup_report['n_groups']} 组 / {dup_report['n_duplicate_records']} 条被标记（未删除）")

    # 6. 排序 + 筛选
    ls_analyze.rank_records(records, plan, case.get("constraints"))
    ls_analyze.screen_records(records, plan, case.get("criteria"), case.get("constraints"))
    metrics = ls_analyze.compute_metrics(records, dup_report)
    log(f"[6/7] 排序与筛选：纳入 {metrics['included']} / 排除 {metrics['excluded']} / 待定 {metrics['uncertain']}")
    # 覆盖检查（候选是否真的覆盖了每个概念）
    plan["coverage_against_given_records"] = {
        "missing_concepts": ls_plan.plan_coverage_against_records(plan, records),
        "note": "概念在给定候选/API 结果里完全没有命中时列出；可用于发现检索式的盲区",
    }

    # 7. 输出（先算契约绑定，再定 status，再写 checks，最终写文件）
    log("[7/7] 生成结构化输出...")
    run_info = {
        "tool": "litsearch.py",
        "version": VERSION,
        "generated_at": ls_core.now_iso(),
        "args": {k: v for k, v in vars(args).items()},
        "network_used": network,
        "wall_time_s": None,
        "python": sys.version.split()[0],
    }
    prelim = ls_report.build_result(
        case, plan, records, dup_report, retrieval, [], metrics, {}, run_info,
        "pending", "", [], case.get("notes", []),
    )
    _, binding = ls_core.project_to_contract(copy.deepcopy(prelim), case.get("output_contract"))
    status, status_reason = decide_status(records, binding, retrieval, case, case_error)
    uncertainty = build_uncertainty(case, plan, records, dup_report, retrieval, binding, case_error, status)
    checks = ls_analyze.build_checks(records, plan, dup_report, binding, retrieval, status)
    summary = (
        f"候选 {metrics['records']} 条：纳入 {metrics['included']} / 排除 {metrics['excluded']} / 待定 {metrics['uncertain']}；"
        f"重复组 {metrics['duplicate_groups']}（仅标记）；"
        + (f"状态 {status}（{status_reason}）" if status_reason else f"状态 {status}")
    )
    run_info["wall_time_s"] = round(time.time() - t_start, 3)
    result = ls_report.build_result(
        case, plan, records, dup_report, retrieval, checks, metrics, binding, run_info,
        status, summary, uncertainty, case.get("notes", []),
    )
    # 契约投影（保证 output_contract 要求的所有字段都在顶层）
    result, binding = ls_core.project_to_contract(result, case.get("output_contract"))

    os.makedirs(args.out, exist_ok=True)
    if args.top_k and args.top_k > 0:
        result["candidates_top_k"] = result["candidates"][: args.top_k]
        result["top_k"] = args.top_k
    ls_report.write_all(
        args.out, case, plan, records, dup_report, retrieval, checks, metrics, binding,
        run_info, status, summary, uncertainty, case.get("notes", []), logger=log,
    )
    # result.json 收尾：写入最终投影后的对象（write_all 已写一版，这里覆盖以保证绑定一致）
    ls_core.dump_json(result, os.path.join(args.out, "result.json"))

    log(f"[done] status={status} checks={result['checks']['passed']}/{result['checks']['total']} "
        f"wall={run_info['wall_time_s']}s out={args.out}")
    for c in checks:
        log(f"  {'PASS' if c['ok'] else 'FAIL'} {c['code']} {c['title']}: {c['detail']}")
    log.flush()

    # 自证两行（SKILL.md 第 0 节要求 Agent 原样回报这两行；judge 也读 result.json 本体）
    print("STATUS: %s" % status)
    print("CHECKS: %s/%s" % (result["checks"]["passed"], result["checks"]["total"]))
    if not args.quiet:
        print(json.dumps(
            {"case_id": result.get("case_id"), "status": status, "metrics": metrics,
             "checks": {"passed": result["checks"]["passed"], "total": result["checks"]["total"]},
             "out": os.path.abspath(args.out)},
            ensure_ascii=False, indent=2))
    # 关键：success/partial/failed 都返回 0；只有连 result.json 都没写成才非 0。
    return 0


def _out_dir_from_argv(argv):
    args = list(sys.argv[1:] if argv is None else argv)
    for i, a in enumerate(args):
        if a == "--out" and i + 1 < len(args):
            return args[i + 1]
        if isinstance(a, str) and a.startswith("--out="):
            return a.split("=", 1)[1]
    return DEFAULT_OUT


def _write_fallback_result(out_dir, err_text):
    """任何未捕获异常都兜底写一份 result.json，保证 Agent 有可交付产物。"""
    os.makedirs(out_dir, exist_ok=True)
    minimal = {
        "case_id": None,
        "status": "failed",
        "summary": "运行期未捕获异常；已写出兜底 result.json，未编造任何文献。",
        "candidates": [],
        "included": [],
        "excluded": [],
        "uncertain": [],
        "evidence": [],
        "sources": [],
        "uncertainty": ["脚本异常中止：" + err_text.strip().splitlines()[-1][:300]],
        "checks": {"passed": 0, "total": 10, "items": []},
        "metrics": {"records": 0, "included": 0, "excluded": 0, "uncertain": 0},
        "output_contract_fields": {"declared": [], "bound": {}, "unbound": [],
                                   "note": "脚本异常中止，未完成契约绑定"},
        "changelog": [{"version": VERSION, "change": "fallback result after uncaught exception"}],
    }
    path = os.path.join(out_dir, "result.json")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(minimal, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return path


def main(argv=None):
    try:
        return _main(argv)
    except SystemExit:
        raise
    except BaseException:
        tb = traceback.format_exc()
        sys.stderr.write(tb)
        out_dir = _out_dir_from_argv(argv)
        try:
            _write_fallback_result(out_dir, tb)
            print("STATUS: failed")
            print("CHECKS: 0/10")
            return 0
        except Exception as e:  # 连兜底都写不了：硬故障
            sys.stderr.write("fallback result.json write failed: %s\n" % e)
            return 1


if __name__ == "__main__":
    sys.exit(main())
