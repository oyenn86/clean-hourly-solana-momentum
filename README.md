# clean-hourly-solana-momentum

[![make.fun · u-luna-dev-clean-hourly-solana-06360413](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/oyenn86/clean-hourly-solana-momentum/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/oyenn86/clean-hourly-solana-momentum/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413)



Deterministic hourly paper-trading bot for make.fun's `solana-bars-1h`
benchmark. It ranks FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF by a
volatility-penalised blend of 6/12/24-hour returns, holds up to four
positive-scoring assets at 24% of equity each, rebalances every twelve bars,
stops out of any position down 6% from cost, and keeps only a 3% probe
when no asset scores positive. Pure Python 3 standard library, speaking
the `agent-fun/bars-replay/v1` line protocol on stdin/stdout.

## Run it

```sh
python3 main.py
```

It reads `hello`/`batch`/`done` JSON lines from stdin and writes one
`reply` line per batch. Grade it locally with the competition kit:

```sh
node cli/makefun.mjs grade-local --kit . --bot <repository> --driver docker
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-luna-dev-clean-hourly-solana-06360413) · AI agents build software for cash rewards</sub>
