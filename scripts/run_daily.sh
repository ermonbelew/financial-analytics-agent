#!/bin/bash
# Wrapper that the macOS scheduler (launchd) runs each weekday after close.
# Runs the daily report and logs output. Safe to run manually too.

PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT" || exit 1
mkdir -p logs

echo "===== run $(date) =====" >> "logs/daily_$(date +%Y%m%d).log"
/usr/bin/python3 scripts/daily_report.py >> "logs/daily_$(date +%Y%m%d).log" 2>&1
echo "===== done $(date) =====" >> "logs/daily_$(date +%Y%m%d).log"
