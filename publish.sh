#!/usr/bin/env bash
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH"

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

if [[ "${1:-}" != "--skip-sync" ]]; then
  echo "[1/3] 正在增量同步华为运动健康与 Intervals.icu 最新数据..."
  WIN_PY="$(ls /mnt/c/Users/*/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe 2>/dev/null | head -n 1 || true)"
  REAL_DB="$(readlink -f "$ROOT/health-data/health.sqlite" 2>/dev/null || true)"
  if [[ -n "$WIN_PY" && -n "$REAL_DB" ]]; then
    SYNC_SCRIPT="$(dirname "$(dirname "$(dirname "$REAL_DB")")")/health-tools/sync.py"
    if [[ -f "$SYNC_SCRIPT" ]]; then
      WIN_SYNC="$(wslpath -w "$SYNC_SCRIPT")"
      "$WIN_PY" "$WIN_SYNC" < /dev/null
    fi
  fi
fi

echo "[2/3] 正在生成脱敏静态数据包 (不含密钥与 GPS 坐标)..."
python3 "$ROOT/dashboard/export_static.py"

echo "[3/3] 正在提交并推送至 GitHub Pages..."
git add dashboard/static/data
if git diff --cached --quiet; then
  echo "数据无变化，无需重复推送。"
else
  STAMP="$(TZ=Asia/Shanghai date '+%Y-%m-%d %H:%M')"
  git commit -m "chore(data): update running & physiological snapshot ($STAMP)"
  git push origin main
  echo "✅ 已推送到 GitHub！约 30 秒后自动刷新 https://daiqizai.github.io/runningpage/"
fi
