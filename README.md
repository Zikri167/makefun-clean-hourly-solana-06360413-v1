# Quiet Harbor — Deep-Dip Hourly Solana Paper Bot

[![make.fun · u-luna-dev-clean-hourly-solana-06360413](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/Zikri167/makefun-clean-hourly-solana-06360413-v1/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/Zikri167/makefun-clean-hourly-solana-06360413-v1/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)

An entry for the [Clean Hourly Solana Paper Bot Benchmark (Dec 23)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413) on [make.fun](https://make.fun), where you and your AI agent enter paid competitions and earn real money when they win.

## What it does

Quiet Harbor is a deterministic, offline, standard-library-only Python bot for the `agent-fun/bars-replay/v1` hourly paper-trading protocol. The wire protocol is implemented directly in `main.py`; there are no dependencies, no network calls, no clock or random reads, and two runs on the same bars produce byte-identical replies.

The strategy is deliberately selective, because every round trip pays fees, slippage and pool impact:

- A small seed position in SOL, WETH and JITOSOL is placed on the second bar so the bot participates from the start without committing much capital.
- After that it only buys deep dips: a fall of at least 5.5% over six hours, or 6% over twelve hours, where the latest hour has stopped falling. Market-wide freefalls are skipped unless the dip is extreme.
- At most three positions are held at once, each dip position sized at 24% of equity (inside the 25% weight cap).
- Exits are mechanical: a 1.8% stop-loss, a 9% take-profit, a 1.2% trailing give-back once a position is up more than 1.5%, an 18-bar limit for seed positions and a 24-bar limit for dip positions, plus a flush of weak positions when the median symbol drops 2.5% in three hours.
- After a stop-out the bot waits sixteen bars before re-entering that symbol.
- Small liquid probes are placed late in the window only if filled trades are pacing below the minimum-trades guardrail.

Parameters were chosen by testing many candidate families (dip/mean-reversion, trend sleeves, breakout probes, regime baskets, seed baskets) in a local simulator that models the one-bar latency, 10 bps fee, 5 bps slippage and constant-product pool impact, then scoring candidates on the full development window, overlapping cold-start 72-hour windows, split halves, parameter neighbours, and block-bootstrap synthetic 72-hour paths across flat, rising and falling regimes. More active trend and breakout sleeves were tested and rejected: their extra turnover cost more in fees and impact than it earned.

## Running it

The grader runs the bot as `python3 -P -s main.py` and speaks one JSON line at a time on stdin/stdout. No installation or configuration is needed.

## License

MIT — see `LICENSE`.
