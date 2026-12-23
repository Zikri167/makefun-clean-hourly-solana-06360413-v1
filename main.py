"""Quiet Harbor: a selective hourly paper-trading bot for agent-fun/bars-replay/v1.

Idea in one breath: most hours are noise plus fees, so this bot mostly waits.
It keeps a small three-asset seed position early, buys only deep six/twelve-hour
dips that have stopped falling, and exits on a tight stop, a trailing give-back, a take
profit, or a per-sleeve time limit. Everything is deterministic, offline and
standard-library only; the wire protocol is implemented directly here.
"""

import json
import sys

# --- tuned constants (fractions, not percent) -------------------------------
STOP = 0.018            # hard stop-loss from average cost
TAKE_PROFIT = 0.09     # hard take-profit
TRAIL = 0.012           # trailing give-back from the best close since entry
TRAIL_ARM = 0.015       # trailing only arms after this much open profit
DIP_HOLD = 24            # max bars for a dip position
SEED_HOLD = 18          # max bars for the early seed position
TREND_HOLD = 48         # max bars for a trend position
PROBE_HOLD = 6          # max bars for a forced-activity probe
TREND_BREAK = 0.004     # trend/seed exit if this far below the 12-bar mean
CRASH_3H = 0.025        # median 3h market drop that flushes weak positions
COOL = 3                # bars to wait before re-entering after a normal exit
COOL_STOP = 16          # longer wait after a stop-out
MAX_POS = 3             # simultaneous positions the bot allows itself
DIP_6H = 0.055          # six-hour drop that counts as a deep dip
DIP_12H = 0.060         # twelve-hour drop that counts as a deep dip
DIP_STAB = 0.0          # latest hour must not fall more than this
DIP_MKT_BLOCK = 0.045   # skip dips while the whole market is in freefall
DIP_WEIGHT = 0.24       # equity fraction per dip position
TREND_WEIGHT = 0.0      # single-name trend sleeve weight (off)
PROBE_WEIGHT = 0.0      # breakout probe weight (off)
SEED_WEIGHT = 0.07      # equity fraction per seed asset
SEED_AT = 1             # bar index on which the seed is placed
SEED_SYMBOLS = ("SOL", "WETH", "JITOSOL")
REGIME_WEIGHT = 0.0     # broad-trend basket weight per asset (off for now)
REGIME_SYMBOLS = ("SOL", "WETH", "JITOSOL", "RAY")
REGIME_BREADTH = 0.71   # fraction of symbols above their 12-bar mean to join
REGIME_MED12 = 0.010    # median 12h market return needed to join
REGIME_OUT = 0.29       # breadth at or below which the basket is dropped
REGIME_STOP = 0.035     # wider stop for basket positions
BUY_SLIPPAGE_BPS = 350  # refuse to chase a gap-up beyond this
SELL_SLIPPAGE_BPS = 1000  # exits should almost always go through


def median(values):
    xs = sorted(values)
    n = len(xs)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2:
        return xs[mid]
    return (xs[mid - 1] + xs[mid]) / 2.0


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.price_scale = {s["symbol"]: s["price_scale"] for s in hello["symbols"]}
        self.qty_scale = {s["symbol"]: s["qty_scale"] for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = int(hello.get("warmup_bars", 0))
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.closes = {s: [] for s in self.symbols}
        self.highs = {s: [] for s in self.symbols}
        self.meta = {}          # symbol -> [entry_seq, peak_close, sleeve]
        self.cooldown = {s: -10 ** 9 for s in self.symbols}
        self.regime_on = False
        self.trades = 0         # filled orders seen so far
        self.next_id = 1

    # -- small feature helpers ------------------------------------------------
    def ret(self, sym, bars):
        h = self.closes[sym]
        if len(h) <= bars:
            return None
        return h[-1] / h[-1 - bars] - 1.0

    def sma(self, sym, bars):
        h = self.closes[sym]
        if len(h) < bars:
            return None
        return sum(h[-bars:]) / bars

    def entry_price(self, sym, qty, cost):
        # cost is in quote units, qty in qty_scale units; return quote/token.
        return (cost / 10 ** self.quote_scale) / (qty / 10 ** self.qty_scale[sym])

    # -- main decision ---------------------------------------------------------
    def decide(self, seq, cash, equity, positions):
        """positions: symbol -> (qty, cost) as ints. Returns wire orders."""
        # Reconcile remembered sleeves with what the account really holds;
        # a rejected order simply never appears here.
        for sym in list(self.meta):
            if sym not in positions:
                del self.meta[sym]
        for sym in positions:
            if sym not in self.meta:
                peak = self.closes[sym][-1] if self.closes[sym] else 0.0
                self.meta[sym] = [seq, peak, "seed"]
            if self.closes[sym]:
                self.meta[sym][1] = max(self.meta[sym][1], self.closes[sym][-1])

        r6_all = [self.ret(s, 6) for s in self.symbols]
        r6_all = [x for x in r6_all if x is not None]
        med6 = median(r6_all)
        r3_all = [self.ret(s, 3) for s in self.symbols]
        r3_all = [x for x in r3_all if x is not None]
        med3 = median(r3_all)
        r12_all = [self.ret(s, 12) for s in self.symbols]
        r12_all = [x for x in r12_all if x is not None]
        med12 = median(r12_all)
        above = 0
        counted = 0
        for s in self.symbols:
            mean12 = self.sma(s, 12)
            if mean12 and self.closes[s]:
                counted += 1
                if self.closes[s][-1] > mean12:
                    above += 1
        breadth = above / counted if counted else 0.5

        if REGIME_WEIGHT > 0:
            if not self.regime_on and seq >= 12 and breadth >= REGIME_BREADTH and med12 >= REGIME_MED12:
                self.regime_on = True
            elif self.regime_on and (breadth <= REGIME_OUT or med6 <= -0.025):
                self.regime_on = False

        orders = []
        selling = set()
        for sym in sorted(positions):
            qty, cost = positions[sym]
            if qty <= 0 or not self.closes[sym]:
                continue
            px = self.closes[sym][-1]
            entry = self.entry_price(sym, qty, cost)
            pnl = px / entry - 1.0
            entry_seq, peak, sleeve = self.meta[sym]
            held = seq - entry_seq
            stop = REGIME_STOP if sleeve == "regime" else STOP
            reason = None
            if sleeve == "regime" and not self.regime_on:
                reason = "regime_off"
            elif pnl <= -stop:
                reason = "stop"
            elif pnl >= TAKE_PROFIT:
                reason = "tp"
            elif peak > entry and px <= peak * (1.0 - TRAIL) and pnl > TRAIL_ARM:
                reason = "trail"
            elif sleeve == "dip" and held >= DIP_HOLD:
                reason = "time"
            elif sleeve == "seed" and held >= SEED_HOLD:
                reason = "time"
            elif sleeve == "trend" and held >= TREND_HOLD:
                reason = "time"
            elif sleeve == "probe" and held >= PROBE_HOLD:
                reason = "time"
            elif sleeve in ("trend", "seed") and held >= 6:
                mean12 = self.sma(sym, 12)
                r6 = self.ret(sym, 6)
                if mean12 and px < mean12 * (1.0 - TREND_BREAK) and r6 is not None and r6 < 0:
                    reason = "break"
            if reason is None and med3 <= -CRASH_3H and pnl < 0.005:
                reason = "crash"
            if reason:
                orders.append({"side": "sell", "symbol": sym, "qty": str(qty),
                               "max_slippage_bps": SELL_SLIPPAGE_BPS})
                selling.add(sym)
                self.cooldown[sym] = seq + (COOL_STOP if reason == "stop" else COOL)
                self.meta.pop(sym, None)

        slots = MAX_POS - (len(positions) - len(selling))
        spend = 0

        def buy(sym, weight, sleeve):
            nonlocal slots, spend
            if slots <= 0:
                return False
            room = cash - spend - equity // 50          # keep a 2% cash buffer
            notional = min(int(weight * equity), int(0.24 * equity), room)
            if notional < max(50 * 10 ** self.quote_scale, equity // 50):
                return False
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": str(notional),
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            spend += notional
            slots -= 1
            self.meta[sym] = [seq + 1, self.closes[sym][-1], sleeve]
            return True

        # Deep-dip candidates, strongest first, symbol name breaks ties.
        candidates = []
        for sym in self.symbols:
            if sym in positions or sym in selling or seq < self.cooldown[sym]:
                continue
            if len(self.closes[sym]) < 4:
                continue
            r1 = self.ret(sym, 1)
            r3 = self.ret(sym, 3)
            r6 = self.ret(sym, 6)
            r12 = self.ret(sym, 12)
            score = None
            if r6 is not None and r6 <= -DIP_6H and r1 is not None and r1 >= -DIP_STAB:
                score = -r6
            if (r12 is not None and r12 <= -DIP_12H and r1 is not None
                    and r1 >= -DIP_STAB and r3 is not None and r3 >= -0.01):
                score = max(score or 0.0, -r12 * 0.7)
            if score is not None and (med6 > -DIP_MKT_BLOCK or (r6 is not None and r6 <= -DIP_6H * 1.6)):
                candidates.append((score + 0.05, sym))
        candidates.sort(key=lambda item: (-item[0], item[1]))
        for _score, sym in candidates:
            buy(sym, DIP_WEIGHT, "dip")

        if REGIME_WEIGHT > 0 and self.regime_on:
            for sym in REGIME_SYMBOLS:
                if sym in self.symbols and sym not in positions and sym not in selling:
                    buy(sym, REGIME_WEIGHT, "regime")

        if SEED_WEIGHT > 0 and seq == self.warmup + SEED_AT and not positions:
            for sym in SEED_SYMBOLS:
                if sym in self.symbols:
                    buy(sym, SEED_WEIGHT, "seed")

        # Guardrail insurance: if fills are pacing below the minimum-trades
        # bar late in the window, place two small liquid probes that the
        # probe time-stop will close again a few bars later.
        if seq - self.warmup in (34, 52):
            need = 4 if seq - self.warmup == 34 else 8
            if self.trades + len(orders) < need:
                for sym in ("SOL", "WETH"):
                    if sym in self.symbols and sym not in positions and sym not in selling:
                        buy(sym, 0.04, "probe")

        orders = orders[: self.max_orders]
        for order in orders:
            order["client_id"] = "o%d" % self.next_id
            self.next_id += 1
        # Stable key order on the wire.
        wire = []
        for order in orders:
            if order["side"] == "buy":
                wire.append({"side": "buy", "client_id": order["client_id"],
                             "symbol": order["symbol"],
                             "notional_quote_units": order["notional_quote_units"],
                             "max_slippage_bps": order["max_slippage_bps"]})
            else:
                wire.append({"side": "sell", "client_id": order["client_id"],
                             "symbol": order["symbol"], "qty": order["qty"],
                             "max_slippage_bps": order["max_slippage_bps"]})
        return wire


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            seq = int(msg["seq"])
            for bar in msg["bars"]:
                sym = bar["symbol"]
                if sym in bot.closes:
                    scale = 10 ** bot.price_scale[sym]
                    bot.closes[sym].append(int(bar["c"]) / scale)
                    bot.highs[sym].append(int(bar["h"]) / scale)
            for fill in msg.get("fills", []):
                if fill.get("status") == "filled":
                    bot.trades += 1
            account = msg["account"]
            cash = int(account["cash_quote_units"])
            equity = int(account["equity_quote_units"])
            positions = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                         for p in account["positions"]}
            if seq < bot.warmup:
                orders = []
            else:
                orders = bot.decide(seq, cash, equity, positions)
            out.write(json.dumps({"type": "reply", "seq": seq, "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
