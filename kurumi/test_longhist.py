"""Offline self-test for trial 10 (dollar carry) on synthetic data: python -m kurumi.test_longhist"""
import math
import random
import statistics
from datetime import date, timedelta

from kurumi import longhist as LH


def daily(start, prices):  # one observation per calendar day
    d0 = date.fromisoformat(start)
    return [((d0 + timedelta(days=i)).isoformat(), p) for i, p in enumerate(prices)]


def monthly(value, start=1998, end=2002):
    return [(f"{y}-{m:02d}-01", value) for y in range(start, end + 1) for m in range(1, 13)]


def path(level, n, trend=None, crash=None):
    """Alternating +-0.05% noise around `level` (sigma ~0.1%/day). trend: {day index: change per day}; crash: (day, factor)."""
    out, lv = [], level
    for i in range(n):
        lv += (trend or {}).get(i, 0) * level
        if crash and i == crash[0]:
            lv *= crash[1]
        out.append(lv * (1.0005 if i % 2 else 0.9995))
    return out


N = 213  # 2000-01-01 .. 2000-07-31
may = {i: 0.0005 for i in range(121, 152)}           # 2000-05-01 .. 05-31: EURUSD up 0.05%/day
may_down = {i: -0.0005 for i in range(121, 152)}      # USDJPY down: JPY up
fx = {"EURUSD": daily("2000-01-01", path(1.0, N, may, crash=(161, 0.97))),  # 2000-06-10: -3% in a day
      "USDJPY": daily("2000-01-01", path(100.0, N, may_down))}
foreign_up = {"USD": monthly(0.0), "EUR": monthly(1.0), "JPY": monthly(1.0)}
LH.MIN_BASKET = 2
res = {m: (r, d, rs) for m, r, d, rs in LH.dollar_carry(fx, foreign_up, None)}
assert res["2000-04"][1] == 1                                   # foreign rates above USD: long the basket
assert res["2000-04"][2]["EURUSD"] > 0.5                        # bought EURUSD, it rose in May
assert res["2000-04"][2]["USDJPY"] > 0.5                        # sold USDJPY, it fell in May
assert res["2000-05"][2]["EURUSD"] < -1                         # June 10 crash: stopped at a daily close beyond the stop
assert "2000-07" not in res and max(res) == "2000-06"           # July is the last complete month: no entry at its end
assert min(res) == "2000-03"                                    # 63 daily returns needed before the first entry
usd_up = {"USD": monthly(3.0), "EUR": monthly(1.0), "JPY": monthly(1.0)}
flip = {m: (r, d, rs) for m, r, d, rs in LH.dollar_carry(fx, usd_up, None)}
assert flip["2000-04"][1] == -1 and flip["2000-04"][2]["EURUSD"] < 0 and flip["2000-04"][2]["USDJPY"] < 0

# Carry: price flat apart from noise, EUR rate 5 pts above USD, no costs -> earns ~5%/yr of the position, in R.
flat = {"EURUSD": daily("2000-01-01", path(1.0, N))}
carry = {"USD": monthly(0.0), "EUR": monthly(5.0)}
LH.MIN_BASKET = 1
c0 = {m: rs["EURUSD"] for m, _, _, rs in LH.dollar_carry(flat, carry, None)}
c1 = {m: rs["EURUSD"] for m, _, _, rs in LH.dollar_carry(flat, carry, {"EURUSD": (1.0, 3.0)})}
rows = flat["EURUSD"]
i0 = next(i for i, (d, _) in enumerate(rows) if d == "2000-04-30")
p0 = rows[i0][1]
rets = [math.log(rows[j][1] / rows[j - 1][1]) for j in range(i0 - 62, i0 + 1)]
dist = 3 * statistics.stdev(rets) * math.sqrt(21) * p0
assert math.isclose(c0["2000-04"], ((rows[i0 + 31][1] - p0) + 0.05 * p0 * 31 / 365) / dist, rel_tol=1e-9)
cost = 0.01 * p0 * 31 / 365 + 2 * 3.0 / 100_000 + 0.5 * 0.0001  # markup 1 %/yr, $3/lot/side both sides, 0.5-pip spread
assert math.isclose(c0["2000-04"] - c1["2000-04"], cost / dist, rel_tol=1e-9)
print("dollar carry mechanics ok")

# Fairness: random walks, foreign rates random around USD each month. The signal (2-month-lagged rates) carries no
# information about later prices or later rates, so with no costs the mean basket R must be ~0.
rnd = random.Random(11)
pairs = list(LH.FX)
fxr = {}
for p in pairs:
    lv, out = 1.0, []
    for _ in range(16000):
        lv *= math.exp(rnd.gauss(0, 0.006))
        out.append(lv)
    fxr[p] = daily("1980-01-01", out)
raw = {"USD": [(f"{y}-{m:02d}-01", 0.0) for y in range(1975, 2026) for m in range(1, 13)]}
for p in pairs:
    raw[LH.foreign(p)] = [(f"{y}-{m:02d}-01", rnd.gauss(0, 1)) for y in range(1975, 2026) for m in range(1, 13)]
LH.MIN_BASKET = 5
res = LH.dollar_carry(fxr, raw, None)
rs = [r for _, r, _, _ in res]
z = statistics.mean(rs) / (statistics.stdev(rs) / math.sqrt(len(rs)))
assert len(rs) > 500 and abs(z) < 3, (len(rs), z)
g = LH.summarize(res)
assert set(g) >= {"in", "out", "full", "t", "sharpe", "pass"}
print("dollar carry fairness ok")
