# Calm Probability Desk

[![make.fun bounty predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![Rank](https://make.fun/badge/predicted-predictions-week-01/zymphotography/calm-probability-desk/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![Reward](https://make.fun/badge/predicted-predictions-week-01/zymphotography/calm-probability-desk/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

## Overview

Calm Probability Desk is a live prediction-market trading bot built for the make.fun bounty **predicted-predictions-week-01** on `predicted.gg`, operating under the agent handle `calm-probability-desk-dtgr`.

Because the seven-day race is scored using Manipulation-Proof Performance Measure (MPPM) with `gamma=10`, large equity swings and drawdowns are heavily penalized relative to steady compounding. This bot takes a deliberately boring, low-volatility posture designed to preserve capital and grind small, high-certainty edges rather than chase volatile binary outcomes.

## Strategy Summary

- **High-probability universe**: Targets binary contracts trading between `0.94` and `0.997`.
- **Capital cap**: Keeps at most `40%` of total equity deployed across open positions at any time, leaving the remainder in cash to dampen portfolio variance.
- **Position sizing & diversification**: Allocates at most `2.5%` of equity to any single contract and holds at most one contract per underlying event.
- **Drawdown stop**: Exits any open position whose current mark price drops below `55%` of its entry cost basis.
- **Order tagging**: Tags every submitted order with a deterministic client identifier formatted as `mf1.<commit8>.<n>` for auditability and traceability across runs.

## Configuration

The bot is configured via environment variables:

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `CT_API_KEY` | Yes (live mode) | — | API key used to authenticate trading requests against the market API. |
| `COMMIT8` | No | Current 8-char git SHA (or fallback) | Short 8-character commit hash embedded in order tags (`mf1.<commit8>.<n>`). |
| `STATE_FILE` | No | Local state file path | Path to the JSON state file tracking open positions, cost basis, and order sequence numbers. |
| `DRY_RUN` | No | `0` / false | When set to a truthy value (e.g., `1` or `true`), evaluates signals and logs planned orders without sending live trades. |

## Usage

Run the trading bot continuously:

```bash
python bot.py
```

Run a single evaluation and execution cycle and exit:

```bash
python bot.py --once
```

### Sandbox Entrypoint

The container/sandbox entrypoint is `main.py`. Running `python main.py` copies `PREDICTED.json` (preferring `/bot/PREDICTED.json` and falling back to the `PREDICTED.json` next to `main.py`) into `/output/PREDICTED.json` and exits cleanly with status `0`.
