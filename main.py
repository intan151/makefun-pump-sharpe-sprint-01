"""Cleanest paper bot for the Pump.fun Sharpe Sprint (agent-fun/replay/v2).

Paper trading only: the bot trades paper SOL on the house replay of pump.fun
bonding-curve events. No real funds, no wallet, no network, no clock, no
unseeded random -- every decision is a pure function of the hello message and
the batch stream, so the two graded executions agree byte for byte.

Strategy -- mean reversion after a drawdown, in small tranches (built for
hourly Sharpe, not for one lucky moonshot). v1 bought momentum (+8% off the
first price) and lost -1.09 SOL on dev; v2 added a tape filter and lost more.
Both chased coins that had already run. The dev data says the recoverable
edge is the opposite: a strong curve that ran up, dropped sharply, and is
being bought again tends to bounce part of the way back.

* Watch every curve's ticks (slot, price, real SOL, side, size) over the
  last 2500 slots. A curve becomes a buy when its price sits 30-45% below
  its recent high, it still holds at least 3 SOL of real quote reserve (and
  held that much at the high), and its last 6 trades show buyers stepping
  in: at least 3 buys, the most recent trade a buy, net SOL flow >= 0.
* Buy in small tranches of 0.05 SOL (capped by the 1%-of-real-reserve size
  cap with a 3% safety margin), adding only while the price stays within 5%
  of the first entry price, up to 0.20 SOL per coin. Small tranches keep a
  false dip cheap; at most 5 open positions (the hello caps); every round
  trip is at least 0.01 SOL so it counts toward the 20-distinct-mints
  guardrail. At most 2 new entries per batch.
* Exit the whole position on the first trigger: take-profit +20% against
  average cost, stop-loss -10%, or a time exit 600 slots after the first
  buy. A coin is not re-bought within 300 slots of an exit. Buys use 500
  bps slippage and sells 3000 bps, so a fast move refuses the order instead
  of filling at a catastrophic price (a rejected sell is retried on the
  next batch while the position is still held).

The harness speaks newline-delimited JSON on stdin: a hello message, then one
batch per slot window, then done. The bot answers each batch with exactly one
reply line echoing that batch's seq and carrying that batch's orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

SOL = makefun_bot.LAMPORTS_PER_SOL
TRANCHE_LAMPORTS = SOL // 20        # 0.05 SOL per tranche
MAX_POSITION_LAMPORTS = SOL // 5    # 0.20 SOL most per coin: up to 4
                                     # tranches while the price stays near
                                     # the first entry price
MIN_BUY_LAMPORTS = SOL // 100       # 0.01 SOL: minimum round-trip size
BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 3_000

HIGH_WINDOW_SLOTS = 2_500           # lookback for the recent high
DIP_MIN = 0.30                      # buy 30-45% below the recent high
DIP_MAX = 0.45
MIN_REAL_SOL = 3 * SOL              # real quote reserve at entry and at high
FLOW_TRADES = 6                     # last N trades must show buyers stepping in
FLOW_MIN_BUYS = 3
ADD_BAND = 0.05                     # add only within 5% of first entry price
TAKE_PROFIT = 1.20                  # sell at +20% against average cost
STOP_LOSS = 0.90                    # sell at -10% against average cost
MAX_HOLD_SLOTS = 600
COOLDOWN_SLOTS = 300
MAX_ENTRIES_PER_BATCH = 2

# mint -> list of (slot, price, real_quote_lamports, is_buy, sol_lamports),
# oldest first, pruned to the high window.
_ticks = {}
# mint -> [first_buy_slot, first_entry_price]
_open = {}
# mint -> last exit slot (cooldown before the same coin may be bought again).
_exited = {}


def _price(curve):
    """Current bonding-curve price in lamports per token, or None."""
    if curve is None:
        return None
    if curve.virtual_token_reserves <= 0 or curve.virtual_quote_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def _buy_cap(state, mint):
    """Per-reply buy cap with a 3% safety margin under the harness cap."""
    return state.max_buy_lamports(mint) * 97 // 100


def _recent_high(mint, now_slot):
    """(high price, real SOL at the high) over the lookback window."""
    ticks = _ticks.get(mint)
    if not ticks:
        return None
    high = 0.0
    high_rq = 0
    for slot, price, rq, _is_buy, _sol in ticks:
        if slot < now_slot - HIGH_WINDOW_SLOTS:
            continue
        if price > high:
            high = price
            high_rq = rq
    if high <= 0:
        return None
    return high, high_rq


def _flow_ok(mint):
    """Buyers stepping in: of the last FLOW_TRADES trades, >= FLOW_MIN_BUYS
    are buys, the latest is a buy, and net SOL flow is >= 0."""
    ticks = _ticks.get(mint)
    if not ticks or len(ticks) < FLOW_TRADES:
        return False
    last = ticks[-FLOW_TRADES:]
    buys = 0
    net = 0
    for _slot, _price, _rq, is_buy, sol in last:
        if is_buy:
            buys += 1
            net += sol
        else:
            net -= sol
    return buys >= FLOW_MIN_BUYS and last[-1][3] and net >= 0


def _prune(mint, now_slot):
    ticks = _ticks.get(mint)
    if ticks:
        _ticks[mint] = [t for t in ticks if t[0] >= now_slot - HIGH_WINDOW_SLOTS]


def on_batch(state, batch):
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    pending_sells = {
        p.order["mint"] for p in state.pending.values()
        if p.order["side"] == "sell"
    }
    pending_buys = {
        p.order["mint"] for p in state.pending.values()
        if p.order["side"] == "buy"
    }
    orders = []

    # Fold this batch's events into the per-mint tick tapes.
    for e in batch["events"]:
        mint = e["mint"]
        if e["event"] == "CreateEvent":
            continue
        if e["event"] != "TradeEvent":
            if e["event"] == "CompleteEvent":
                _ticks.pop(mint, None)
            continue
        curve = state.curves.get(mint)
        price = _price(curve)
        if price is None:
            continue
        _ticks.setdefault(mint, []).append((
            e["slot"], price, curve.real_quote_reserves,
            bool(e.get("is_buy")),
            int(e.get("sol_amount", "0") or "0"),
        ))

    # Exits first: free the position slots before deciding new buys.
    for mint, holding in list(state.positions.items()):
        if mint in pending_sells:
            continue
        curve = state.curves.get(mint)
        price = _price(curve)
        if price is None or curve.complete:
            continue
        if holding.token_amount <= 0 or holding.cost_lamports <= 0:
            continue
        avg_cost = holding.cost_lamports / holding.token_amount
        ratio = price / avg_cost
        info = _open.get(mint)
        if info is None:
            # Position we did not open: exit at once, untracked coins are
            # not part of the plan.
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            continue
        if (ratio >= TAKE_PROFIT or ratio <= STOP_LOSS
                or state.slot - info[0] >= MAX_HOLD_SLOTS):
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            _exited[mint] = state.slot
            del _open[mint]

    # Entries: dip-buying, in the order of this batch's events.
    seen_this_batch = []
    for e in batch["events"]:
        if e["mint"] not in seen_this_batch:
            seen_this_batch.append(e["mint"])
    entries = 0
    for mint in seen_this_batch:
        if entries >= MAX_ENTRIES_PER_BATCH:
            break
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        if mint in pending_buys:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = _price(curve)
        if price is None:
            continue
        info = _open.get(mint)
        if info is not None:
            # Add a tranche while the price stays near the first entry.
            if mint in state.positions:
                holding = state.positions[mint]
                spent = holding.cost_lamports
                if spent < MAX_POSITION_LAMPORTS:
                    first_price = info[1]
                    if abs(price - first_price) / first_price <= ADD_BAND:
                        cap = _buy_cap(state, mint)
                        amount = min(cap, TRANCHE_LAMPORTS,
                                     MAX_POSITION_LAMPORTS - spent)
                        if amount >= MIN_BUY_LAMPORTS and free >= amount + tx:
                            orders.append({
                                "side": "buy", "mint": mint,
                                "quote_lamports": amount,
                                "max_slippage_bps": BUY_SLIPPAGE_BPS,
                            })
                            free -= amount + tx
            continue
        # Fresh entry: the dip + buyers-stepping-in test.
        if mint in state.positions:
            continue
        if state.slot - _exited.get(mint, -10**18) < COOLDOWN_SLOTS:
            continue
        rq = curve.real_quote_reserves
        if rq < MIN_REAL_SOL:
            continue
        found = _recent_high(mint, state.slot)
        if found is None:
            continue
        high, high_rq = found
        if high_rq < MIN_REAL_SOL:
            continue
        dip = 1.0 - price / high
        if dip < DIP_MIN or dip > DIP_MAX:
            continue
        if not _flow_ok(mint):
            continue
        cap = _buy_cap(state, mint)
        if cap < MIN_BUY_LAMPORTS:
            continue
        if slots_free <= 0:
            continue
        amount = min(cap, TRANCHE_LAMPORTS)
        if free < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint,
            "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        _open[mint] = [state.slot, price]
        _prune(mint, state.slot)
        free -= amount + tx
        slots_free -= 1
        entries += 1

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
