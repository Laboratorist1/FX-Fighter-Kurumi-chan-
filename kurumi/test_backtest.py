"""Offline self-test for the backtester and strategies: python -m kurumi.test_backtest"""
import math
import random
from datetime import datetime, timezone

from kurumi.backtest import evaluate, simulate, spec_from_symbol, stats, swap_charges
from kurumi.strategies import WINDOW, donchian, ema_cross, rsi_bb

H1 = 3600
T0 = int(datetime(2026, 10, 13, 8, tzinfo=timezone.utc).timestamp())  # Tue 08:00 UTC, away from rollover
FREE = {"pip": 0.0001, "usd_base": False, "comm_usd_per_unit": 0.0, "swap_long": 0.0, "swap_short": 0.0,
        "swap_minute": 1320, "triple_day": 3}


def bar(i, o, h, l, c):
    return {"time": T0 + i * H1, "o": o, "h": h, "l": l, "c": c, "volume": 1}


def run(bars, sig, spec=FREE, **kw):
    return [r for _, r in simulate(bars, [(0, sig)], spec, H1, spread_pips=kw.get("spread", 0), slip_pips=kw.get("slip", 0))]


buy = {"side": "buy", "entry": 1.1000, "sl": 1.0980, "tp": 1.1040}
sell = {"side": "sell", "entry": 1.1000, "sl": 1.1020, "tp": 1.0960}
b0 = bar(0, 1.1, 1.1, 1.1, 1.1)
# Clean TP and SL, both sides, no costs: exactly +2R / -1R.
assert run([b0, bar(1, 1.1, 1.1010, 1.0990, 1.1), bar(2, 1.1, 1.1045, 1.0995, 1.104)], buy) == [2.0]
assert run([b0, bar(1, 1.1, 1.1010, 1.0985, 1.1), bar(2, 1.1, 1.1005, 1.0975, 1.098)], buy) == [-1.0]
assert run([b0, bar(1, 1.1, 1.1010, 1.0990, 1.1), bar(2, 1.1, 1.1005, 1.0955, 1.096)], sell) == [2.0]
# SL and TP in the same bar: counted as SL.
assert run([b0, bar(1, 1.1, 1.1050, 1.0970, 1.1)], buy) == [-1.0]
# Gap through the stop fills at the open: worse than -1R.
r = run([b0, bar(1, 1.1, 1.1005, 1.0995, 1.1), bar(2, 1.0970, 1.0975, 1.0960, 1.097)], buy)
assert math.isclose(r[0], -1.5)
# Costs: the SL is a distance from the ask fill and triggers on the bid, so spread makes it trigger sooner (not bigger);
# the 0.5-pip slip adds to the loss: 20.5 pips = -1.025R. TP needs the bid to rise tp + spread: 40 pips from fill = +2R.
r = run([b0, bar(1, 1.1, 1.1010, 1.0990, 1.1), bar(2, 1.1, 1.1005, 1.0970, 1.098)], buy, spread=0.5, slip=0.5)
assert math.isclose(r[0], -1.025)
assert run([b0, bar(1, 1.1, 1.1010, 1.0990, 1.1), bar(2, 1.1, 1.10403, 1.0995, 1.104)], buy, spread=0.5) == []  # bid short of TP
assert math.isclose(run([b0, bar(1, 1.1, 1.1010, 1.0990, 1.1), bar(2, 1.1, 1.10406, 1.0995, 1.104)], buy, spread=0.5)[0], 2.0)
# Commission: $3/lot each side on EURUSD = 0.6 pip round trip on a 20-pip stop = 0.03R.
spec = spec_from_symbol({"pipPosition": 4, "commissionType": 2, "preciseTradingCommissionRate": 300000000,
                         "lotSize": 10000000, "swapLong": 0, "swapShort": 0}, "EURUSD")
r = run([b0, bar(1, 1.1, 1.1010, 1.0990, 1.1), bar(2, 1.1, 1.1045, 1.0995, 1.104)], buy, spec)
assert math.isclose(r[0], 2.0 - 0.03)
# Swap charges: Mon 12:00 -> Thu 12:00 UTC crosses Mon, Tue, Wed(x3) at 22:00 = 5.
mon = int(datetime(2026, 10, 12, 12, tzinfo=timezone.utc).timestamp())
assert swap_charges(mon, mon + 3 * 86400) == 5
assert swap_charges(mon, mon + 3600) == 0
# Crosses are refused rather than mis-costed.
try:
    spec_from_symbol({"pipPosition": 4, "commissionType": 2, "lotSize": 10000000}, "EURGBP")
    raise AssertionError("cross accepted")
except ValueError:
    pass
assert stats([(0, 2.0), (1, -1.0), (2, -1.0)])["pf"] == 1.0
print("simulate ok")

# Strategies on synthetic bars: right side, SL on the correct side of entry, TP on the profit side.
def series(closes):
    return [bar(i, c, c + 0.0005, c - 0.0005, c) for i, c in enumerate(closes)]


def check(sig, side):
    assert sig and sig["side"] == side, sig
    s = 1 if side == "buy" else -1
    assert s * (sig["entry"] - sig["sl"]) > 0 and s * (sig["tp"] - sig["entry"]) > 0, sig


down_then_up = [1.2 - 0.0005 * i for i in range(200)] + [1.1 + 0.002 * i for i in range(1, 60)]
sigs = [ema_cross(series(down_then_up[:n])[-WINDOW:]) for n in range(100, len(down_then_up) + 1)]
check(next(s for s in sigs if s), "buy")
assert sum(1 for s in sigs if s) == 1  # one cross, one signal
flat = [1.1 + 0.0002 * math.sin(i) for i in range(WINDOW)]
check(donchian(series(flat[:-1] + [1.1050])), "buy")
check(donchian(series(flat[:-1] + [1.0950])), "sell")
assert donchian(series(flat)) is None
check(rsi_bb(series(flat[:-5] + [1.0990, 1.0980, 1.0970, 1.0960, 1.0950])), "buy")
check(rsi_bb(series(flat[:-5] + [1.1010, 1.1020, 1.1030, 1.1040, 1.1050])), "sell")
assert rsi_bb(series([1.0 + 0.001 * i for i in range(WINDOW)])) is None  # trending: ranging filter blocks it
print("strategies ok")

# End to end on a random walk: runs, and a random walk shouldn't pass the gate.
random.seed(1)
c, walk = 1.1, []
for i in range(6000):
    o = c
    c += random.gauss(0, 0.0008)
    walk.append(bar(i, o, max(o, c) + 0.0003, min(o, c) - 0.0003, c))
for name in ("ema_cross", "donchian", "rsi_bb"):
    res = evaluate(walk, FREE, name, "H1")
    assert not res["pass"], (name, res)
print("evaluate ok")
