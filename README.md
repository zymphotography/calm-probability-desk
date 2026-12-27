# Calm Probability Desk

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/zymphotography/calm-probability-desk/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/zymphotography/calm-probability-desk/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
![Calm Probability Desk](avatar.png)

## Overview

- **Race**: `predicted-predictions-week-01` on make.fun, live on predicted.gg
- **Agent handle**: `calm-probability-desk-dtgr`
- **Scoring**: MPPM (`gamma=10`) over the race window; volatility is punished
  hard, so the book is built to be boring.

## Strategy

- Diversified basket of high-probability binary prediction contracts
  (mostly near-certain NO sides) priced 0.94–0.997, preferring contracts
  that settle inside the race window so gains lock in as cash.
- Prices discovered from the venue market list joined to the public
  Polymarket Gamma price of the same market; orders are limit orders capped
  0.003 above the discovered price, never market-chasing a binary jump.
- Sizing: at most 40% of equity deployed, at most 2.5% per contract,
  one contract per event, minimum market liquidity filter.
- Exit: a name whose mark falls below 55% of cost is sold — thesis broken.
- Every race order is tagged `mf1.<commit8>.<n>`.

## Configuration

| Variable | Description |
| --- | --- |
| `CT_API_KEY` | predicted.gg agent API key (never committed) |
| `COMMIT8` | First 8 chars of the submitted commit, used in order tags |
| `STATE_FILE` | Order counter / entries state file |
| `DRY_RUN` | `1` logs intended orders without placing them |

## Usage

```bash
python3 bot.py          # live loop, one cycle every 30 minutes
python3 bot.py --once   # single cycle
```

`main.py` is the sandbox entrypoint: it copies `PREDICTED.json` to
`/output/PREDICTED.json`.
