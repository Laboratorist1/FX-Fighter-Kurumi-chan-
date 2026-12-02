"""Long history for monthly strategies: Fed H.10 daily exchange rates (FRED) plus kurumi.rates short-term rates.

python -m kurumi.longhist          # download into data/ (h10_<PAIR>.csv, rates_<CCY>.csv) and print coverage
python -m kurumi.longhist check    # owner's PC only: H.10 vs cTrader D1 month-end returns, and the broker's swap markup per pair
python -m kurumi.longhist run      # trial 10: dollar carry, exactly as registered in PLAN.md (run once)

H.10 = noon buying rates in New York, one value per business day: no high/low, no spread. Fine for monthly signals and
returns; stops can only be checked at daily closes and costs have to be modelled.
"""
import csv
import json
import math
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone

from kurumi import rates

# Each H.10 series is quoted the same way as our pair name (e.g. DEXUSEU = USD per EUR, DEXJPUS = JPY per USD).
FX = {"EURUSD": "DEXUSEU", "GBPUSD": "DEXUSUK", "AUDUSD": "DEXUSAL", "NZDUSD": "DEXUSNZ",
      "USDJPY": "DEXJPUS", "USDCHF": "DEXSZUS", "USDCAD": "DEXCAUS"}
DATA = rates.DATA


def foreign(pair):
    return pair[3:] if pair.startswith("USD") else pair[:3]


CCYS = ["USD"] + [foreign(p) for p in FX]  # the rate series these pairs need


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
    rt = {c: rates.load(c) for c in CCYS}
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
    rt = {c: rates.load(c) for c in CCYS}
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


# Trial 10 (PLAN.md "Trial 10 registration"). Every number below is fixed by that registration.
MIN_BASKET = 5      # sample starts at the first month-end with >= 5 usable foreign currencies
VOL_DAYS = 63       # daily returns used for sigma
STOP_SIGMAS = 3.0   # stop distance = 3 x monthly sigma x entry
SPREAD_PIPS = 0.5   # per round trip
SLIP_PIPS = 0.5     # on a stop exit
IN_SAMPLE = 0.7
GATE_PF_IN, GATE_PF_OUT, GATE_MIN_MONTHS, GATE_T = 1.3, 1.2, 100, 2.0
# Broker costs per pair from `python -m kurumi.longhist check` on the owner's PC (Pepperstone demo, run 2026-12-01/02):
# (swap markup %/yr of position value, commission USD/lot/side). data/<PAIR>.json, when present, takes precedence.
BROKER = {"EURUSD": (0.95, 3.0), "GBPUSD": (0.70, 3.0), "AUDUSD": (0.83, 3.0), "NZDUSD": (0.84, 3.0),
          "USDJPY": (1.48, 3.0), "USDCHF": (1.36, 3.0), "USDCAD": (0.79, 3.0)}


def day(d):
    return datetime.strptime(d, "%Y-%m-%d").date()


def complete_months(fx):
    """Calendar months with full data: the data's final month counts only if its last observation is in its final week."""
    months = sorted({d[:7] for rows in fx.values() for d, _ in rows})
    last = max(rows[-1][0] for rows in fx.values())
    if (day(last) + timedelta(days=7)).month == day(last).month:
        months = [m for m in months if m != last[:7]]
    return months


def month_value(rows, month):
    """Latest monthly value dated at or before `month` ('YYYY-MM'), or None."""
    v = None
    for d, x in rows:
        if d[:7] > month:
            break
        v = x
    return v


def position_r(rows, i0, i1, sign, gap, pair, cost):
    """One month in one pair, in R. sign +1 = long the pair. gap = base minus quote rate, % per year (realised).
    cost: None (no broker costs) or (markup %/yr, commission USD/lot/side)."""
    p0 = rows[i0][1]
    rets = [math.log(rows[j][1] / rows[j - 1][1]) for j in range(i0 - VOL_DAYS + 1, i0 + 1)]
    dist = STOP_SIGMAS * statistics.stdev(rets) * math.sqrt(21) * p0
    pip = 0.01 if "JPY" in pair else 0.0001
    stop = p0 - sign * dist
    exit_i, exit_px = i1, rows[i1][1]
    for j in range(i0 + 1, i1 + 1):  # stop checked at daily closes only
        if sign * (rows[j][1] - stop) <= 0:
            exit_i, exit_px = j, rows[j][1] - sign * (SLIP_PIPS * pip if cost else 0)
            break
    days = (day(rows[exit_i][0]) - day(rows[i0][0])).days
    pnl = sign * (exit_px - p0) + sign * gap / 100 * p0 * days / 365
    if cost:
        markup, comm = cost
        pnl -= markup / 100 * p0 * days / 365                                # swap markup, either side
        pnl -= 2 * comm / 100_000 * (p0 if pair.startswith("USD") else 1)    # commission in quote currency, both sides
        pnl -= SPREAD_PIPS * pip
    return pnl / dist


def dollar_carry(fx, raw, costs):
    """fx: {pair: [(date, price)]} daily. raw: {ccy: [(date 'YYYY-MM-01', rate %)]} monthly, unlagged.
    costs: {pair: (markup %/yr, commission USD/lot/side)} or None. Returns [(month, basket R, +1 long/-1 short, {pair: R})]."""
    lag = {c: rates.lagged(rows) for c, rows in raw.items()}
    idx = {p: {} for p in fx}
    for p, rows in fx.items():
        for i, (d, _) in enumerate(rows):
            idx[p][d[:7]] = i  # month-end = last observation of the month

    def usable(p, m):
        if m not in idx[p] or idx[p][m] < VOL_DAYS:
            return False
        t = ts(fx[p][idx[p][m]][0])
        return rates.rate_at(lag["USD"], t) is not None and rates.rate_at(lag[foreign(p)], t) is not None

    months = complete_months(fx)
    start = next((m for m in months if sum(usable(p, m) for p in fx) >= MIN_BASKET), None)
    out = []
    for m, nxt in zip(months, months[1:]):
        if start is None or m < start:
            continue
        basket = [p for p in fx if usable(p, m) and nxt in idx[p]]
        if not basket:
            continue
        gaps = []
        for p in basket:
            t = ts(fx[p][idx[p][m]][0])
            gaps.append(rates.rate_at(lag[foreign(p)], t) - rates.rate_at(lag["USD"], t))
        afd = statistics.mean(gaps)
        if afd == 0:
            continue
        d = 1 if afd > 0 else -1
        rs = {}
        for p in basket:
            sign = d if p.endswith("USD") else -d  # long foreign = buy XXXUSD / sell USDXXX
            gap = month_value(raw[p[:3]], nxt) - month_value(raw[p[3:]], nxt)  # rate actually earned while holding
            rs[p] = position_r(fx[p], idx[p][m], idx[p][nxt], sign, gap, p, costs[p] if costs else None)
        out.append((m, statistics.mean(rs.values()), d, rs))
    return out


def summarize(res):
    """Gate numbers for a dollar_carry result."""
    from kurumi.backtest import stats
    rs = [r for _, r, _, _ in res]
    k = int(len(rs) * IN_SAMPLE)
    ins, outs, full = stats(list(enumerate(rs[:k]))), stats(list(enumerate(rs[k:]))), stats(list(enumerate(rs)))
    sd = statistics.stdev(rs)
    t = statistics.mean(rs) / (sd / math.sqrt(len(rs)))
    ok = ins["pf"] >= GATE_PF_IN and outs["pf"] >= GATE_PF_OUT and ins["n"] >= GATE_MIN_MONTHS and t >= GATE_T
    return {"in": ins, "out": outs, "full": full, "t": t, "sharpe": statistics.mean(rs) / sd * math.sqrt(12),
            "split": res[k][0], "pass": ok}


def broker_costs():
    """Per pair (markup %/yr, commission USD/lot/side): data/<PAIR>.json if present, else BROKER. Missing pairs get the
    largest of the others (registered fallback). Raises if nothing is known."""
    known = dict(BROKER)
    for pair in FX:
        if os.path.exists(f"{DATA}/{pair}.json"):
            with open(f"{DATA}/{pair}.json") as f:
                s = json.load(f)
            if s.get("swapCalculationType", 0) == 0 and s.get("commissionType", 2) == 2:
                pip, price = 10 ** -s["pipPosition"], load_fx(pair)[-1][1]
                known[pair] = (-(s.get("swapLong", 0) + s.get("swapShort", 0)) / 2 * pip * 365 / price * 100,
                               s.get("preciseTradingCommissionRate", 0) / 1e8)
    if not known:
        raise SystemExit("no broker costs: run `python -m kurumi.longhist check` on the PC and record them in BROKER first")
    worst = (max(v[0] for v in known.values()), max(v[1] for v in known.values()))
    return {p: known.get(p, worst) for p in FX}, sorted(set(FX) - set(known))


def run():
    fx = {p: load_fx(p) for p in FX}
    raw = {c: rates.read(c) for c in CCYS}
    costs, fallback = broker_costs()
    print("trial 10: dollar carry, as registered in PLAN.md")
    for p in FX:
        print(f"  {p}: markup {costs[p][0]:.2f} %/yr, commission {costs[p][1]:.2f} USD/lot/side{' (fallback)' if p in fallback else ''}")
    for label, c in (("WITH COSTS", costs), ("NO BROKER COSTS (reported only)", None)):
        res = dollar_carry(fx, raw, c)
        g = summarize(res)
        i, o = g["in"], g["out"]
        print(f"\n{label}: {res[0][0]} .. {res[-1][0]}, {len(res)} months, long the basket in "
              f"{sum(d > 0 for _, _, d, _ in res) / len(res):.0%} of them")
        print(f"  first 70% (to {g['split']}): PF {i['pf']:.2f} over {i['n']} months | last 30%: PF {o['pf']:.2f} over {o['n']} months")
        print(f"  full: mean {g['full']['avg_r']:+.3f} R/month, t {g['t']:.2f}, Sharpe {g['sharpe']:.2f}/yr, "
              f"max drawdown {g['full']['max_dd_r']:.1f} R")
        print(f"  {'decade':7} {'months':>6} {'PF':>5} {'Sharpe':>6}")
        for dec in sorted({m[:3] for m, _, _, _ in res}):
            x = [r for m, r, _, _ in res if m.startswith(dec)]
            sd = statistics.stdev(x) if len(x) > 1 else 0
            from kurumi.backtest import stats
            print(f"  {dec}0s   {len(x):6} {stats(list(enumerate(x)))['pf']:5.2f} {statistics.mean(x) / sd * math.sqrt(12) if sd else 0:6.2f}")
        print(f"  {'pair':7} {'months':>6} {'mean R':>7}")
        for p in FX:
            x = [rs[p] for _, _, _, rs in res if p in rs]
            print(f"  {p:7} {len(x):6} {statistics.mean(x):+7.3f}")
        if c:
            print(f"  RESULT: {'PASS' if g['pass'] else 'FAIL'} (gate: PF >= {GATE_PF_IN} first 70%, >= {GATE_PF_OUT} last 30%, "
                  f">= {GATE_MIN_MONTHS} months, t >= {GATE_T})")


if __name__ == "__main__":
    a = sys.argv[1:]
    if a == ["check"]:
        check()
    elif a == ["run"]:
        run()
    elif a in ([], ["fetch"]):
        fetch()
        coverage()
    else:
        sys.exit(__doc__)
