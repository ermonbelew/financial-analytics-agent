#!/bin/bash
# Wrapper the scheduler runs Friday afternoons for the weekly summary.
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT" || exit 1
mkdir -p logs
/usr/bin/python3 scripts/weekly_summary.py >> "logs/weekly_$(date +%Y%m%d).log" 2>&1
