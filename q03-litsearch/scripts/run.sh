#!/usr/bin/env bash
# run.sh —— 自定位包装器（v5）。用 ${BASH_SOURCE[0]} 找到 Skill 根目录，
# 不依赖调用者的 cwd，也不依赖 /skills/weekly-skill 这个固定挂载点。
set -eu
SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
exec python3 "$SKILL_DIR/scripts/litsearch.py" \
  --case "${CASE:-/input/case.json}" \
  --input "${INPUT:-/input}" \
  --out "${OUT:-/app/output}" \
  --work "${WORK:-/app/work}" \
  "$@"
