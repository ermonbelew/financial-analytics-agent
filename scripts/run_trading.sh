#!/bin/bash
# Wrapper the scheduler runs each market hour to do a research-and-trade pass.
# Safe to run manually too. Honors the TRADING_ENABLED / OPTIONS_ENABLED flags
# and the STOP_TRADING kill switch.

PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT" || exit 1
mkdir -p logs

echo "===== trade run $(date) =====" >> "logs/trading_$(date +%Y%m%d).log"
/usr/bin/python3 scripts/run_trading.py >> "logs/trading_$(date +%Y%m%d).log" 2>&1
echo "===== done $(date) =====" >> "logs/trading_$(date +%Y%m%d).log"
