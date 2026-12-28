#!/bin/bash
# Wrapper the scheduler runs every ~15 min, around the clock.
# Researches 24/7; trades only when the market is open (and TRADING_ENABLED).

PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT" || exit 1
mkdir -p logs

/usr/bin/python3 scripts/run_agent.py >> "logs/agent_$(date +%Y%m%d).log" 2>&1
