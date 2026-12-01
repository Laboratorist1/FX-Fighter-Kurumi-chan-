"""Long history for monthly strategies: Fed H.10 daily exchange rates (FRED) plus kurumi.rates short-term rates.

python -m kurumi.longhist          # download into data/ (h10_<PAIR>.csv, rates_<CCY>.csv) and print coverage
python -m kurumi.longhist check    # owner's PC only: H.10 vs cTrader D1 month-end returns, and the broker's swap markup per pair

H.10 = noon buying rates in New York, one value per business day: no high/low, no spread. Fine for monthly signals and
returns; stops can only be checked at daily closes and costs have to be modelled.
"""
import csv
import json
import os
import statistics
import sys
from datetime import datetime, timezone

from kurumi import rates

# Each H.10 series is quoted the same way as our pair name (e.g. DEXUSEU = USD per EUR, DEXJPUS = JPY per USD).
FX = {"EURUSD": "DEXUSEU", "GBPUSD": "DEXUSUK", "AUDUSD": "DEXUSAL", "NZDUSD": "DEXUSNZ",
      "USDJPY": "DEXJPUS", "USDCHF": "DEXSZUS", "USDCAD": "DEXCAUS"}
DATA = rates.DATA


def foreign(pair):
    return pair[3:] if pair.startswith("USD") else pair[:3]


def ts(date):
    return int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def fetch():
    os.makedirs(DATA, exist_ok=True)
    for pair, sid in FX.items():
        rows = rates.fred(sid)
        with open(f"{DATA}/h10_{pair}.csv", "w", newline="") as f:
            csv.writer(f).writerows(rows)
        print(f"{pair} {sid}: {len(rows)} days, {rows[0][0]} .. {rows[-1][0]}, last {rows[-1][1]}")
    rates.fetch()


def load_fx(pair):
    with open(f"{DATA}/h10_{pair}.csv") as f:
        return [(d, float(v)) for d, v in csv.reader(f)]


def month_ends(rows):
    """{'YYYY-MM': (date, value)}: the last observation of each month."""
    out = {}
    for d, v in rows:
        out[d[:7]] = (d, v)
    return out


def coverage():
    """Which foreign currencies have a month-end price and usable rates (lag/staleness rules applied), month by month."""
    fx = {p: month_ends(load_fx(p)) for p in FX}
    rt = {c: rates.load(c) for c in rates.SERIES}
    months = sorted({m for v in fx.values() for m in v})
    first = {}
    usable = {}
    for m in months:
        ok = []
        for p in FX:
            if m not in fx[p]:
                continue
            t = ts(fx[p][m][0])
            if rates.rate_at(rt["USD"], t) is not None and rates.rate_at(rt[foreign(p)], t) is not None:
                ok.append(foreign(p))
                first.setdefault(foreign(p), m)
        usable[m] = ok
    print("first month each currency is usable:", ", ".join(f"{c} {m}" for c, m in sorted(first.items(), key=lambda x: x[1])))
    for n in (5, 6, 7):
        m = next((m for m in months if len(usable[m]) >= n), None)
        print(f"first month with >= {n} of 7 currencies usable: {m}")
    start = next(m for m in months if len(usable[m]) >= 5)
    gaps = [m for m in months if m >= start and len(usable[m]) < 5]
    print(f"months after {start} with < 5 usable: {len(gaps)}{' (' + ', '.join(gaps[:12]) + ')' if gaps else ''}")
    last = months[-1]
    print(f"last month {last}: usable {', '.join(usable[last])} | missing {', '.join(sorted(set(map(foreign, FX)) - set(usable[last]))) or 'none'}")


def check():
    """Owner's PC: needs data/<PAIR>_D1.csv and data/<PAIR>.json from kurumi.backtest fetch."""
    rt = {c: rates.load(c) for c in rates.SERIES}
    print(f"{'pair':7} {'months':>6} {'corr':>6} {'mean|diff|%':>11}   {'markup %/yr':>11} {'swap gap %':>10} {'FRED gap %':>10} "
          f"{'commission':>14}")
    for pair in FX:
        h10 = month_ends(load_fx(pair))
        line = f"{pair:7}"
        if os.path.exists(f"{DATA}/{pair}_D1.csv"):
            with open(f"{DATA}/{pair}_D1.csv") as f:
                ct = month_ends((datetime.fromtimestamp(int(r["time"]), timezone.utc).strftime("%Y-%m-%d"), float(r["c"]))
                                for r in csv.DictReader(f))
            common = sorted(set(h10) & set(ct))
            pairs_ = [(common[i - 1], common[i]) for i in range(1, len(common))]
            a = [h10[b][1] / h10[a_][1] - 1 for a_, b in pairs_]
            c = [ct[b][1] / ct[a_][1] - 1 for a_, b in pairs_]
            line += f" {len(a):6} {statistics.correlation(a, c):6.3f} {statistics.mean(abs(x - y) for x, y in zip(a, c)) * 100:11.3f}"
        else:
            line += f" {'no cTrader D1 data':>25}"
        if os.path.exists(f"{DATA}/{pair}.json"):
            with open(f"{DATA}/{pair}.json") as f:
                s = json.load(f)
            if s.get("swapCalculationType", 0) != 0:
                line += "   swaps not in pips: not handled"
            else:
                pip, price = 10 ** -s["pipPosition"], load_fx(pair)[-1][1]
                per_year = lambda pips_per_day: pips_per_day * pip * 365 / price * 100  # % of the position's value
                markup = per_year(-(s.get("swapLong", 0) + s.get("swapShort", 0)) / 2)
                gap = per_year((s.get("swapLong", 0) - s.get("swapShort", 0)) / 2)  # base minus quote rate, as the broker prices it
                fred_gap = rt[pair[:3]][-1][1] - rt[pair[3:]][-1][1]
                comm = s.get("preciseTradingCommissionRate", 0) / 1e8
                line += f"   {markup:11.2f} {gap:10.2f} {fred_gap:10.2f} {comm:7.2f} type {s.get('commissionType', 1)}"
        print(line)
    print("markup = cost of holding either side for a year; swap gap should be close to the FRED gap if the swap model holds;")
    print("commission type 2 = USD per lot per side")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a == ["check"]:
        check()
    elif a in ([], ["fetch"]):
        fetch()
        coverage()
    else:
        sys.exit(__doc__)
