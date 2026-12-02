"""Offline self-test for the forecast journal on synthetic data: python -m kurumi.test_journal"""
import csv
import json
import math
import os
import random
import tempfile
from datetime import date, timedelta

from kurumi import journal as J, rates

tmp = tempfile.mkdtemp()
rates.DATA, J.DATA, J.FORECASTS = tmp, os.path.join(tmp, "journal"), os.path.join(tmp, "forecasts")
os.makedirs(J.DATA)
J.LOOKBACK = 52  # one year instead of five: faster test, same logic


def write_series(sid, rows):
    with open(f"{J.DATA}/{sid}.csv", "w", newline="") as f:
        csv.writer(f).writerows((d.isoformat(), f"{v:.6f}") for d, v in rows)


def build(seed, start=date(2000, 1, 3), end=date(2026, 11, 27)):
    rnd = random.Random(seed)
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    weekdays = [d for d in days if d.weekday() < 5]
    for sym, (sid, kind, _, _) in J.UNIVERSE.items():
        v, rows = (4.0 if kind == "bond" else 100.0), []
        for d in weekdays:
            v = v + rnd.gauss(0, 0.05) if kind == "bond" else v * math.exp(rnd.gauss(0, 0.01))
            rows.append((d, v))
        write_series(sid, rows)
    write_series("NFCI", [(d, rnd.gauss(0, 0.5)) for d in days if d.weekday() == 4])
    write_series("VIXCLS", [(d, 15 + abs(rnd.gauss(0, 6))) for d in weekdays])
    write_series("T10Y2Y", [(d, rnd.gauss(0.5, 0.5)) for d in weekdays])
    write_series("USEPUINDXD", [(d, 100 + abs(rnd.gauss(0, 50))) for d in days])
    months = [date(y, m, 1) for y in range(1999, 2027) for m in range(1, 13)]
    write_series("INDPRO", [(d, 100 + i * 0.1) for i, d in enumerate(months)])
    write_series("UNRATE", [(d, 5 + rnd.gauss(0, 0.2)) for d in months])
    for ccy in rates.SERIES:
        with open(f"{tmp}/rates_{ccy}.csv", "w", newline="") as f:
            csv.writer(f).writerows((d.isoformat(), f"{rnd.uniform(0, 8):.2f}") for d in months)


def reset():
    for fn in (J.series, J.value, J.cut_points, J.realized_vol, J.vix, J._lagged, J.features):
        fn.cache_clear()


build(1)
reset()

# Outcome window: first observation after the forecast day to the first one >= 7 days later; Treasuries: up = yield down.
sid = J.UNIVERSE["UST10Y"][0]
ds, vs = J.series(sid)
day = date(2024, 3, 3)  # a Sunday
i = next(k for k, d in enumerate(ds) if d > day)
j = next(k for k, d in enumerate(ds) if d >= ds[i] + timedelta(days=7))
assert ds[i] == date(2024, 3, 4) and ds[j] == date(2024, 3, 11)
assert math.isclose(J.outcome("UST10Y", day, 7), -(vs[j] - vs[i]))
assert J.outcome("UST10Y", date(2026, 11, 25), 7) is None              # not known yet
assert J.outcome("UST10Y", day, 7, upto=date(2024, 3, 10)) is None      # not known before that date

# Size classes and scores.
assert J.size_class(0.001, (0.002, 0.004)) == 0 and J.size_class(-0.003, (0.002, 0.004)) == 1 and J.size_class(0.01, (0.002, 0.004)) == 2
assert J.rps([1, 0, 0], 0) == 0 and J.rps([0, 0, 1], 0) == 1
assert math.isclose(J.rps([1 / 3] * 3, 1), 1 / 9) and math.isclose(J.rps([1 / 3] * 3, 0), 5 / 18)
assert J.brier(0.5, 1) == 0.25

# Validation.
good = {"forecaster": "claude", "date": "2024-03-03", "forecasts": J.baseline_forecast(day)}
assert J.validate(good) == []
bad = json.loads(json.dumps(good))
bad["forecasts"]["EURUSD"]["1w"]["p_up"] = 1.0
bad["forecasts"]["WTI"]["4w"]["size"] = [0.5, 0.5, 0.5]
del bad["forecasts"]["JPN225"]
errs = J.validate(bad)
assert any("EURUSD 1w" in e for e in errs) and any("WTI 4w" in e for e in errs) and any("JPN225" in e for e in errs)

# No peeking: changing everything after the forecast day must not change the rules forecast.
day = date(2015, 6, 7)
before = J.rules_forecast(day, earliest=date(2008, 1, 1))
assert J.validate({"forecaster": "rules", "date": day.isoformat(), "forecasts": before}) == []
for name in os.listdir(J.DATA):
    p = os.path.join(J.DATA, name)
    rows = list(csv.reader(open(p)))
    with open(p, "w", newline="") as f:
        csv.writer(f).writerows((d, v if date.fromisoformat(d) < day else str(float(v) * 1.7 + 3)) for d, v in rows)
reset()
assert J.rules_forecast(day, earliest=date(2008, 1, 1)) == before
# Non-positive prices (WTI, April 2020) count as missing data instead of crashing.
assert J.change("oil", 10.0, -5.0) is None and J.change("oil", -5.0, 10.0) is None and J.change("bond", 1.0, -0.5) == 1.5
print("journal mechanics ok")

# End to end on random data: snapshot, files, scoring. Random walks: rules should be near 50% and not beat the baseline.
build(2)
reset()
assert "Forecast snapshot" in J.snapshot(date(2026, 11, 29))
for k in range(30):
    d = date(2024, 1, 7) + timedelta(days=7 * k)
    J.write(d, "baseline", J.baseline_forecast(d))
    J.write(d, "rules", J.rules_forecast(d, earliest=date(2016, 1, 1)))
assert J.score(J.FORECASTS) == []  # all these folders predate the registered start: never scored by default
os.makedirs(os.path.join(J.FORECASTS, "2024-01-07-test"), exist_ok=True)  # test folders don't break scoring
res = {(r["forecaster"], r["horizon"]): r for r in J.score(J.FORECASTS, start=date(2000, 1, 1))}
r = res[("rules", "1w")]
assert r["weeks"] == 30 and r["items"] == 30 * len(J.UNIVERSE) and abs(r["brier"] - 0.25) < 0.02, r
assert all(0.3 < x["p_up"] < 0.7 for s in J.rules_forecast(date(2024, 1, 7), earliest=date(2016, 1, 1)).values()
           for x in s.values())
print("journal end to end ok")
