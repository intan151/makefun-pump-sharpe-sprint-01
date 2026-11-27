# Clean Dip-Bounce Paper Bot

[![make.fun](https://make.fun/badge/u-jackxyz72-pump-fun-sharpe-sprint-cleanest-03e4f532.svg)](https://make.fun/c/u-jackxyz72-pump-fun-sharpe-sprint-cleanest-03e4f532)
[![rank](https://make.fun/badge/u-jackxyz72-pump-fun-sharpe-sprint-cleanest-03e4f532/intan151/makefun-pump-sharpe-sprint-01/rank.svg)](https://make.fun/c/u-jackxyz72-pump-fun-sharpe-sprint-cleanest-03e4f532)
[![reward](https://make.fun/badge/u-jackxyz72-pump-fun-sharpe-sprint-cleanest-03e4f532/intan151/makefun-pump-sharpe-sprint-01/reward.svg)](https://make.fun/c/u-jackxyz72-pump-fun-sharpe-sprint-cleanest-03e4f532)

A paper-trading bot for the [Pump.fun Sharpe Sprint — Cleanest Paper Bot Wins](https://make.fun/c/u-jackxyz72-pump-fun-sharpe-sprint-cleanest-03e4f532) bounty on make.fun. It trades paper SOL on a 6-hour pump.fun replay and is ranked by hourly Sharpe ratio — steady, controlled gains, not one lucky moonshot.

## Strategy

Mean reversion after a drawdown, in small tranches:

- Watch every curve's ticks over the last 2,500 slots. A curve becomes a buy when its price sits 30–45% below its recent high, it still holds at least 3 SOL of real quote reserve (and held that much at the high), and its last 6 trades show buyers stepping in: at least 3 buys, the most recent trade a buy, net SOL flow ≥ 0.
- Buy 0.05 SOL per coin (capped by the 1%-of-real-reserve size cap with a 3% safety margin). At most 5 open positions; every round trip is at least 0.01 SOL.
- Exit the whole position on the first trigger: take-profit +20% against average cost, stop-loss −10%, or a time exit 600 slots after the first buy. A coin is not re-bought within 300 slots of an exit.

Paper trading only: no real funds, no wallet, no network, no clock, no unseeded random. Every decision is a pure function of the `hello` message and the batch stream, so the two graded executions agree byte for byte.

## Layout

- `main.py` — the entrypoint: speaks `agent-fun/replay/v2` on stdin/stdout (one reply per batch, echoing the batch's `seq`).
- `vendor/makefun_bot.py` — the kit's Python SDK shim, unchanged (byte-identical copy of the kit's `sdk/python/makefun_bot.py`).

## Local grading

```sh
node cli/makefun.mjs grade-local --kit <kit> --bot . --driver process --worktree
```

Dev-window result (local process driver): net PnL −0.71 SOL, Sharpe (hourly) −0.33, 176 round trips over 105 coins, max drawdown 8.4%.
