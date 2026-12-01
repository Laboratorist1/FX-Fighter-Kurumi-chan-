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
# Time exit: hold 2 bars, no TP, SL untouched -> exit at the close of the 2nd bar: +5 pips on a 20-pip stop = +0.25R.
hold = {"side": "buy", "entry": 1.1, "sl": 1.098, "tp": None, "hold": 2}
three = [b0, bar(1, 1.1, 1.1010, 1.0990, 1.1002), bar(2, 1.1002, 1.1010, 1.0995, 1.1005), bar(3, 1.1005, 1.1100, 1.1, 1.11)]
assert [round(r, 6) for r in run(three, hold)] == [0.25]
assert run(three[:2], hold) == []  # data ends before the hold: dropped, not closed early
# Without hold, a trade still open at the end of the data is dropped (not closed at the last bar).
assert run(three, {**buy, "tp": 1.2}) == []
# Back-to-back: a time exit at bar 2's close lets bar 2's own signal enter at bar 3's open.
sigs2 = [(0, hold), (2, hold)]
assert len(simulate(three + [bar(4, 1.11, 1.111, 1.109, 1.11), bar(5, 1.11, 1.111, 1.109, 1.11)], sigs2, FREE, H1,
                    spread_pips=0, slip_pips=0)) == 2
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
# trend_pullback: steady uptrend, a 6-bar dip, then a recovery bar -> buy on the bar RSI crosses back above 40.
from kurumi.strategies import london_breakout, trend_pullback
up = [1.0 + 0.0004 * i for i in range(600)]
up += [up[-1] - 0.0012 * k for k in range(1, 7)] + [up[-1] - 0.0072 + 0.0030]  # RSI ~31 -> ~45
tp_sigs = [trend_pullback(series(up[:n])[-600:]) for n in range(600, len(up) + 1)]
check(tp_sigs[-1], "buy")
assert sum(1 for s in tp_sigs if s) == 1
assert trend_pullback(series(up[:600])) is None  # no pullback, no trade


# london_breakout: quiet Asian session on a Tuesday, then a London bar closes above it.
def day_bars(closes):  # one bar per hour starting Tue 00:00 UTC, after 10 bars of Monday history for ATR
    t = int(datetime(2026, 10, 13, tzinfo=timezone.utc).timestamp())
    pre = [{"time": t - (10 - i) * H1, "o": 1.1, "h": 1.1010, "l": 1.0990, "c": 1.1, "volume": 1} for i in range(10)]
    return pre + [{"time": t + i * H1, "o": c, "h": c + 0.0003, "l": c - 0.0003, "c": c, "volume": 1} for i, c in enumerate(closes)]


asia = [1.1000, 1.1005, 1.0995, 1.1002, 1.0998, 1.1004, 1.1001]  # 00:00-06:00 opens, range 1.0992-1.1008
s = london_breakout(day_bars(asia + [1.1003, 1.1015]))  # 08:00 bar closes 09:00 above the range
check(s, "buy")
assert math.isclose(s["entry"] - s["sl"], 1.1015 - 1.0992)
assert london_breakout(day_bars(asia + [1.1015, 1.1020])) is None   # second close beyond: already broken
assert london_breakout(day_bars(asia[:4])) is None                   # still in Asia: no trade
check(london_breakout(day_bars(asia + [1.1003, 1.0980])), "sell")
# tsmom: up over the lookback -> buy with an ATR stop, no TP, hold 21.
from kurumi.strategies import tsmom, tsmom_3m
s = tsmom(series([1.0 + 0.001 * i for i in range(253)]))
assert s["side"] == "buy" and s["tp"] is None and s["hold"] == 21 and s["sl"] < s["entry"]
assert tsmom_3m(series([1.2 - 0.001 * i for i in range(64)]))["side"] == "sell"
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
# Fairness: random entries on a driftless walk with zero costs must average ~0 R. Bars are built from sub-steps so their
# high/low are real extremes; bars with fixed wicks around open/close are NOT a fair walk and bias this by several % of R.
import statistics
rnd = random.Random(7)
rs = []
for k in range(4):
    c, wk = 1.1, []
    for i in range(20000):
        o = h = l = c
        for _ in range(30):
            c += rnd.gauss(0, 0.0008 / 30 ** 0.5)
            h, l = max(h, c), min(l, c)
        wk.append(bar(i, o, h, l, c))
    sig = [(i, {"side": "buy", "entry": b["c"], "sl": b["c"] - 0.0024, "tp": b["c"] + 0.0048}) if rnd.random() < .5 else
           (i, {"side": "sell", "entry": b["c"], "sl": b["c"] + 0.0024, "tp": b["c"] - 0.0048}) for i, b in enumerate(wk)]
    rs += [r for _, r in simulate(wk, sig, FREE, H1, spread_pips=0, slip_pips=0)]
z = statistics.mean(rs) / (statistics.stdev(rs) / len(rs) ** 0.5)
assert len(rs) > 3000 and abs(z) < 3, (len(rs), z)
# Pooled gate runs over several "pairs" on D1 with time exits.
from kurumi.backtest import evaluate_pooled
D1 = 86400
dw = [{**b, "time": T0 + k * D1} for k, b in enumerate(walk[:3000])]
dw2 = [{**b, "time": T0 + k * D1} for k, b in enumerate(walk[3000:6000])]
res = evaluate_pooled({"A": (dw, FREE), "B": (dw2, FREE)}, "tsmom_3m", "D1", spread_pips=0, slip_pips=0)
assert res["in"]["n"] > 100, res
# Rates: a value dated the 1st is usable only ~2 months later, and goes stale after 4 months without a newer one.
from kurumi.rates import LAG, STALE, rate_at
jan = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp())
series_r = [(jan + LAG, 1.5), (jan + 31 * 86400 + LAG, 1.75)]
assert rate_at(series_r, jan + 30 * 86400) is None                 # January's value not yet published
assert rate_at(series_r, jan + LAG) == 1.5
assert rate_at(series_r, jan + 40 * 86400 + LAG) == 1.75
assert rate_at(series_r, jan + 31 * 86400 + LAG + STALE + 1) is None  # no newer data for > 4 months
# Historical swap: rate gap +3 pts at price 1.0, held over 1 swap night (Tue 22:00 UTC), markup 0:
# 1.0 * 3% / 365 = 0.0000822 price units = 0.822 pip; on a 20-pip stop +0.0411R on top of the price move.
spec0 = {**FREE, "swap_long": -0.3, "swap_short": 0.3}  # symmetric today -> markup 0
day = [{**b, "diff": 3.0} for b in (b0, bar(1, 1.0, 1.0005, 0.9995, 1.0), bar(14, 1.0, 1.0005, 0.9995, 1.0))]
day[0]["o"] = day[0]["c"] = 1.0
sig = {"side": "buy", "entry": 1.0, "sl": 0.998, "tp": None, "hold": 2}
r = run(day, sig, spec0)
assert math.isclose(r[0], 3 / 100 / 365 / 0.0001 / 20, rel_tol=1e-6), r
assert math.isclose(run(day, {**sig, "side": "sell", "sl": 1.002}, spec0)[0], -r[0], rel_tol=1e-6)  # short pays it
# Carry signals: long the higher yielder past the threshold; carry_trend also needs the 63-day return to agree.
from kurumi.strategies import carry, carry_trend
cb = [{**b, "diff": 1.0} for b in series([1.0 + 0.001 * i for i in range(64)])]
assert carry(cb)["side"] == "buy" and carry(cb)["hold"] == 21
assert carry([*cb[:-1], {**cb[-1], "diff": -0.6}])["side"] == "sell"
assert carry([*cb[:-1], {**cb[-1], "diff": 0.4}]) is None and carry([*cb[:-1], {**cb[-1], "diff": None}]) is None
assert carry_trend(cb)["side"] == "buy"
assert carry_trend([*cb[:-1], {**cb[-1], "diff": -1.0}]) is None   # carry says sell, trend says up
# Rate splicing: the first series wins wherever it has a month; later ones only fill gaps (before, inside, after).
from kurumi.rates import splice, spans
sp = splice([("A", [("2000-02-01", "1"), ("2000-03-01", "2")]), ("B", [("2000-01-01", "9"), ("2000-02-01", "9"), ("2000-04-01", "4")])])
assert [(d, v) for d, v, _ in sp] == [("2000-01-01", "9"), ("2000-02-01", "1"), ("2000-03-01", "2"), ("2000-04-01", "4")]
assert spans(sp) == "B 2000-01..2000-01, A 2000-02..2000-03, B 2000-04..2000-04"
print("evaluate ok")
