#!/usr/bin/env python3
"""确定性检查：不同 PYTHONHASHSEED 下重复运行，比较「内容」是否一致。

背景：v5 的路径枚举与引用网络构建依赖 set 迭代顺序，PYTHONHASHSEED 变化会让
`result.paths` 的节点集合、`result.citation_network` 的桥接节点发生变化——
评审重跑看到的产物与提交时不同，"可复核性"因此受损。v6 已改成全程稳定排序。

用法：
  # 默认：比较去掉时间戳/耗时后的内容（等价于"逻辑结果是否相同"）
  python3 scripts/determinism_check.py --case /input/case.json --input /input --runs 3

  # 严格字节级：加 --deterministic 让 Skill 冻结时间戳，直接比文件 sha256
  python3 scripts/determinism_check.py --case /input/case.json --input /input --raw

退出码：默认恒 0（看 verdict）；--strict 时 FAIL 返回 1。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

VOLATILE_KEYS = {"generated_at", "runtime_seconds", "elapsed_ms", "deterministic",
                 "wall_time", "duration_ms"}
ARTIFACTS = ("result.json", "verification.json", "coverage_audit.json", "recall_probe.json")


def _normalize(obj):
    if isinstance(obj, dict):
        return {k: _normalize(v) for k, v in obj.items() if k not in VOLATILE_KEYS}
    if isinstance(obj, list):
        return [_normalize(v) for v in obj]
    return obj


def _digest(path: str, normalize: bool) -> str:
    if not os.path.isfile(path):
        return "missing"
    if normalize:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            try:
                data = _normalize(json.load(fh))
            except ValueError:
                return "unparsable"
        blob = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    else:
        with open(path, "rb") as fh:
            blob = fh.read()
    return hashlib.sha256(blob).hexdigest()[:16]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="q04 输出确定性检查")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--input", default="/input")
    ap.add_argument("--entry", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                   "q04_track.py"))
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--raw", action="store_true",
                    help="字节级比较（自动给入口加 --deterministic）")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("--keep", action="store_true", help="保留临时输出目录")
    args = ap.parse_args(argv)

    runs: list[dict] = []
    workdirs: list[str] = []
    try:
        for i in range(1, max(2, args.runs) + 1):
            out = tempfile.mkdtemp(prefix=f"q04-det{i}-")
            workdirs.append(out)
            cmd = [sys.executable, args.entry, "--case", args.case,
                   "--input", args.input, "--out", out]
            if args.raw:
                cmd.append("--deterministic")
            env = dict(os.environ, PYTHONHASHSEED=str(i))
            proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
            digests = {name: _digest(os.path.join(out, name), normalize=not args.raw)
                       for name in ARTIFACTS}
            runs.append({"run": i, "pythonhashseed": i, "exit": proc.returncode,
                         "digests": digests,
                         "stderr_tail": (proc.stderr or "")[-400:]})
    finally:
        if not args.keep:
            for d in workdirs:
                shutil.rmtree(d, ignore_errors=True)

    keys = list(ARTIFACTS)
    stable = {}
    for name in keys:
        vals = {r["digests"][name] for r in runs if r["digests"][name] != "missing"}
        stable[name] = len(vals) <= 1
    verdict = "PASS" if all(stable.values()) else "FAIL"
    report = {
        "artifact": "determinism_check/v1.1.0",
        "mode": "raw-sha256" if args.raw else "normalized-content",
        "runs": runs,
        "stable": stable,
        "verdict": verdict,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.strict and verdict != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
