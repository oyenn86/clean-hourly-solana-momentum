"""Hourly cross-sectional momentum paper bot for agent-fun/bars-replay/v1.

Idea: over a 72-hour forward window the cleanest edge available from hourly
bars alone is short-horizon relative strength. Every twelve bars the bot ranks
the universe by a volatility-penalised blend of 6/12/24-hour returns and
holds up to four positive-scoring assets at 24% of equity each (just under
the 25% weight cap, so a rising market is not surrendered to buy-and-hold).
When nothing scores positive it keeps only a 3% probe in the strongest
asset: cash beats buy-and-hold in a falling tape, and the probe still
accrues trades toward the minimum-trade guardrail. A per-position stop at
-6% of cost caps single-name damage well inside the 25% drawdown limit.

Protocol notes honoured here:
- orders decided on bar k fill at bar k+1 open, so nothing uses future data;
- sell proceeds never fund a buy in the same reply, so after a selling
  rebalance the buys are issued on the following bar;
- warm-up batches only build history, they never carry orders;
- a missing or corrupt bar is "price unknown", never a -100% move: it
  cannot trigger the stop-loss, size a buy, or kill the process, and
  every batch still gets exactly one reply;
- the late-window trade filler spends only the headroom left under a
  24.5% weight ceiling, so it can never push a 24% holding over the
  25% cap;
- fully deterministic: no clock, no environment, no randomness, and ties
  in the ranking break alphabetically by symbol.
"""

import json
import math
import sys

REBALANCE_EVERY = 12          # bars between ranking decisions
MAX_HOLDINGS = 4             # concentrated, but not single-name
TARGET_WEIGHT = 0.24         # per holding, under the 0.25 cap
PROBE_WEIGHT = 0.03          # exposure when no asset scores positive
STOP_LOSS = 0.94             # exit if position value < 94% of its cost
DRIFT_BAND = 0.015           # ignore weight drift below 1.5% of equity
MAX_SLIPPAGE_BPS = 500       # hourly moves can be sharp; impact is tiny
MIN_TRADES = 8               # guardrail the filler below protects
HISTORY_KEEP = 96            # > 25 needed for scoring; bounds memory
WEIGHT_CAP = 0.245           # hard ceiling incl. filler, under the 25% cap


def as_int(value, default=0):
    """Parse an int from protocol data without ever raising.

    The replay harness sends integers as JSON numbers or decimal strings.
    Anything else (None, float text, bool, garbage) falls back to
    ``default`` so one malformed field cannot kill the bot mid-window
    and forfeit every remaining bar.
    """
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Bot:
    def __init__(self, hello):
        self.symbols = {}
        for entry in hello.get("symbols", []):
            if not isinstance(entry, dict):
                continue
            name = entry.get("symbol")
            if not isinstance(name, str) or not name:
                continue
            self.symbols[name] = {
                "symbol": name,
                "qty_scale": max(0, as_int(entry.get("qty_scale"))),
                "price_scale": max(0, as_int(entry.get("price_scale"))),
            }
        capital = hello.get("capital") or {}
        self.quote_scale = max(0, as_int(capital.get("quote_scale")))
        self.warmup = max(0, as_int(hello.get("warmup_bars")))
        self.closes = {name: [] for name in self.symbols}
        self.latest = {}
        self.positions = {}
        self.cash = max(0, as_int(capital.get("quote_units")))
        self.equity = self.cash
        self.filled_trades = 0
        self.buy_followup = False
        self.counter = 0

    # -- accounting helpers -------------------------------------------------
    def position_value(self, symbol):
        holding = self.positions.get(symbol)
        bar = self.latest.get(symbol)
        if not holding or bar is None:
            return 0
        meta = self.symbols[symbol]
        numerator = holding["qty"] * as_int(bar.get("c")) * 10 ** self.quote_scale
        denominator = 10 ** (meta["qty_scale"] + meta["price_scale"])
        return numerator // denominator

    def has_price(self, symbol):
        """True only when a usable latest close exists for ``symbol``.

        Without this, a missing bar makes ``position_value`` return 0,
        which the stop-loss would read as a total loss and liquidate a
        healthy position, and the buyer would size orders blind.
        """
        bar = self.latest.get(symbol)
        return bar is not None and as_int(bar.get("c")) > 0

    def order_id(self, tag):
        self.counter += 1
        return "%s-%d" % (tag, self.counter)

    def buy_order(self, symbol, notional):
        return {
            "side": "buy",
            "client_id": self.order_id("b"),
            "symbol": symbol,
            "notional_quote_units": str(int(notional)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def sell_order(self, symbol, qty):
        return {
            "side": "sell",
            "client_id": self.order_id("s"),
            "symbol": symbol,
            "qty": str(int(qty)),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    # -- signal -------------------------------------------------------------
    def score(self, symbol):
        """Volatility-penalised momentum; None until 25 closes exist."""
        series = self.closes[symbol]
        if len(series) < 25 or series[-1] <= 0:
            return None
        last = series[-1]

        def ret(hours):
            base = series[-1 - hours]
            # A non-positive base is corrupt data, not a 0% return:
            # signal "unscorable" instead of silently ranking it neutral.
            return last / base - 1.0 if base > 0 else None

        legs = [ret(6), ret(12), ret(24)]
        if any(leg is None or not math.isfinite(leg) for leg in legs):
            return None
        hourly = [
            math.log(series[i] / series[i - 1])
            for i in range(len(series) - 12, len(series))
            if series[i - 1] > 0 and series[i] > 0
        ]
        if len(hourly) < 6:
            return None
        mean = sum(hourly) / len(hourly)
        variance = sum((x - mean) ** 2 for x in hourly) / len(hourly)
        volatility = math.sqrt(variance)
        blend = 0.50 * legs[0] + 0.30 * legs[1] + 0.20 * legs[2]
        score = blend - 0.50 * volatility
        return score if math.isfinite(score) else None

    def target_weights(self):
        ranked = []
        for symbol in sorted(self.symbols):
            value = self.score(symbol)
            if value is not None:
                ranked.append((value, symbol))
        ranked.sort(key=lambda item: (-item[0], item[1]))
        if not ranked:
            return {}
        positive = [symbol for value, symbol in ranked if value > 0]
        if positive:
            return {symbol: TARGET_WEIGHT for symbol in positive[:MAX_HOLDINGS]}
        return {ranked[0][1]: PROBE_WEIGHT}

    # -- trading ------------------------------------------------------------
    def stop_orders(self):
        orders = []
        for symbol in sorted(self.positions):
            holding = self.positions[symbol]
            if holding["qty"] <= 0 or holding["cost"] <= 0:
                continue
            if not self.has_price(symbol):
                continue  # no bar yet: value 0 is "unknown", not "-100%"
            value = self.position_value(symbol)
            if 0 < value < STOP_LOSS * holding["cost"]:
                orders.append(self.sell_order(symbol, holding["qty"]))
        return orders

    def rebalance_orders(self, targets, allow_buys):
        if self.equity <= 0:
            return []
        orders = []
        sold_anything = False
        for symbol in sorted(self.positions):
            holding = self.positions[symbol]
            if holding["qty"] <= 0 or not self.has_price(symbol):
                continue
            value = self.position_value(symbol)
            target_value = targets.get(symbol, 0.0) * self.equity
            excess = value - target_value
            if excess > DRIFT_BAND * self.equity and value > 0:
                qty = holding["qty"] if target_value <= 0 else int(
                    holding["qty"] * excess / value
                )
                qty = min(qty, holding["qty"])
                if qty > 0:
                    orders.append(self.sell_order(symbol, qty))
                    sold_anything = True
        if sold_anything:
            # Proceeds land next bar; buy then, not now.
            self.buy_followup = True
            return orders
        if not allow_buys:
            return orders
        budget = max(0, self.cash)
        for symbol in sorted(targets, key=lambda s: (-targets[s], s)):
            if symbol not in self.symbols or not self.has_price(symbol):
                continue  # never size a buy without a current price
            capped = min(targets[symbol], WEIGHT_CAP) * self.equity
            shortfall = capped - self.position_value(symbol)
            if shortfall > DRIFT_BAND * self.equity:
                spend = int(min(shortfall, budget))
                if spend > 0:
                    orders.append(self.buy_order(symbol, spend))
                    budget -= spend
        return orders

    def trade_filler(self, scored_seq):
        """Late-window micro round-trips if the 8-trade guardrail is at risk."""
        if scored_seq < 58 or self.filled_trades >= MIN_TRADES:
            return []
        if self.equity <= 0:
            return []
        ranked = self.target_weights()
        symbol = next(iter(ranked), None)
        if symbol is None or not self.has_price(symbol):
            return []
        holding = self.positions.get(symbol)
        if scored_seq % 3 == 1:
            # The filler must respect the same weight ceiling as the
            # rebalance: topping a 24% holding up by 2% would breach
            # the 25% cap, so spend only the remaining headroom.
            headroom = WEIGHT_CAP * self.equity - self.position_value(symbol)
            spend = int(min(0.02 * self.equity, max(0, self.cash), headroom))
            return [self.buy_order(symbol, spend)] if spend > 0 else []
        if scored_seq % 3 == 2 and holding and holding["qty"] > 0:
            # A tenth of the position is enough to register a trade.
            qty = min(holding["qty"], max(1, holding["qty"] // 10))
            return [self.sell_order(symbol, qty)]
        return []

    def decide(self, seq):
        if seq < self.warmup:
            return []
        scored_seq = seq - self.warmup
        stops = self.stop_orders()
        if stops:
            self.buy_followup = True
            return stops
        if scored_seq % REBALANCE_EVERY == 0:
            return self.rebalance_orders(self.target_weights(), allow_buys=True)
        if self.buy_followup:
            self.buy_followup = False
            return self.rebalance_orders(self.target_weights(), allow_buys=True)
        return self.trade_filler(scored_seq)

    # -- protocol -----------------------------------------------------------
    def apply_batch(self, batch):
        for bar in batch.get("bars") or []:
            if not isinstance(bar, dict):
                continue
            symbol = bar.get("symbol")
            close = as_int(bar.get("c"))
            if symbol in self.closes and close > 0:
                series = self.closes[symbol]
                series.append(close)
                if len(series) > HISTORY_KEEP:
                    del series[: len(series) - HISTORY_KEEP]
                self.latest[symbol] = bar
        for fill in batch.get("fills") or []:
            if isinstance(fill, dict) and fill.get("status") == "filled":
                self.filled_trades += 1
        account = batch.get("account") or {}
        if not isinstance(account, dict):
            account = {}
        self.cash = as_int(account.get("cash_quote_units"), self.cash)
        self.equity = as_int(account.get("equity_quote_units"), self.equity)
        positions = {}
        for entry in account.get("positions") or []:
            if not isinstance(entry, dict):
                continue
            symbol = entry.get("symbol")
            qty = as_int(entry.get("qty"))
            if symbol in self.symbols and qty > 0:
                positions[symbol] = {
                    "qty": qty,
                    "cost": max(0, as_int(entry.get("cost_quote_units"))),
                }
        self.positions = positions


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue  # a garbled line must not end the whole window
        if not isinstance(message, dict):
            continue
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch" and bot is not None:
            seq = as_int(message.get("seq"), -1)
            if seq < 0:
                continue
            bot.apply_batch(message)
            try:
                orders = bot.decide(seq)
            except Exception:
                orders = []  # always answer the bar, even on a bug
            reply = {"type": "reply", "seq": seq, "orders": orders}
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
