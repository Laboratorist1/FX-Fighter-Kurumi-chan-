"""Backtester: replays cached cTrader history through the strategies with costs, then applies the PLAN.md gate.

python -m kurumi.backtest fetch [years] [TF ...]   # download history + symbol specs into data/ (default: every TF in use)
python -m kurumi.backtest [strategy ...]   # run every strategy/pair/timeframe on the cached data, print the gate table
python -m kurumi.backtest --no-costs ...   # sanity check: zero spread/slip/commission/swap. No-edge strategies should land near PF 1.0

Fills are modelled like the live executor: entry at the next bar's open (buy at ask = bid + spread), SL/TP as distances
from that fill. Candles are taken as bid prices (unverified for cTrader trendbars). SL and TP inside the same bar counts
as SL. A gap through the stop fills at the open. Stops also slip by SL_SLIP_PIPS. A signal with "hold": N exits at the close
of its Nth bar if SL/TP haven't hit. Known limit: swap uses TODAY's swap rates for the whole history (rates moved a lot
2016-2026); it matters for multi-day holds only.
"""
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone

from kurumi import rates
from kurumi.ctrader import PERIODS
from kurumi.risk import in_rollover
from kurumi.strategies import POOLED, STRATEGIES, TIMEFRAMES, WINDOW

PAIRS = ("EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDJPY", "USDCHF", "USDCAD")
# UTC hours [start, end) of the signal bar's close. ponytail: fixed UTC, ignores DST shifts of ~1 h. Fine for a filter.
SESSIONS = {"all": (0, 24), "asia": (0, 7), "london": (7, 16), "ny": (12, 21), "overlap": (12, 16)}
# ponytail: assumptions until the demo measures them. EURUSD showed 0.0-0.2 pip; other majors are usually wider.
SPREAD_PIPS = 0.5
SL_SLIP_PIPS = 0.5
COMMISSION_SIDES = 2  # $/lot charged on open AND close: the worse case until a demo trade confirms (PLAN.md)
GATE = {"pf_in": 1.3, "pf_out": 1.2, "min_trades": 100, "in_sample": 0.7}
DATA = "data"


def spec_from_symbol(s, name):
    """Cost model from a ProtoOASymbol dict (see PLAN.md 'EURUSD trading costs')."""
    if s.get("commissionType", 1) != 2:
        raise ValueError(f"{name}: only USD_PER_LOT commission is modelled, got type {s.get('commissionType')}")
    if not (name.endswith("USD") or name.startswith("USD")):
        raise ValueError(f"{name}: crosses need a USD conversion rate; only USD pairs are modelled")
    return {"pip": 10 ** -s["pipPosition"], "usd_base": name.startswith("USD"),
            "comm_usd_per_unit": s.get("preciseTradingCommissionRate", 0) / 1e8 / (s["lotSize"] / 100),
            "swap_long": s.get("swapLong", 0.0), "swap_short": s.get("swapShort", 0.0),
            "swap_minute": s.get("swapTime", 1320), "triple_day": s.get("swapRollover3Days", 3)}


def swap_charges(t0, t1, minute=1320, triple_day=3):
    """Swap charges between unix t0 and t1: one per weekday (Mon-Fri UTC) at `minute` past 00:00 UTC, x3 on triple_day
    (1=Mon .. 7=Sun). ponytail: approximates the broker's rollover calendar; holidays ignored."""
    n, d = 0, t0 - t0 % 86400 + minute * 60
    d += 86400 if d <= t0 else 0
    while d < t1:
        wd = datetime.fromtimestamp(d, timezone.utc).isoweekday()
        n += 0 if wd > 5 else 3 if wd == triple_day else 1
        d += 86400
    return n


def simulate(bars, signals, spec, step, hours=(0, 24), spread_pips=SPREAD_PIPS, slip_pips=SL_SLIP_PIPS, rollover=True):
    """signals: [(bar index, signal)]. One position at a time. Returns [(entry_time, R multiple)].
    rollover=False skips the rollover filter (D1 bars close inside it; the live executor must delay such entries)."""
    pip = spec["pip"]
    spread, slip = spread_pips * pip, slip_pips * pip
    trades, busy = [], -1
    for i, s in signals:
        if i <= busy or i + 1 >= len(bars):
            continue
        close_t = bars[i]["time"] + step
        if not hours[0] <= datetime.fromtimestamp(close_t, timezone.utc).hour < hours[1]:
            continue
        if rollover and in_rollover(datetime.fromtimestamp(close_t, timezone.utc)):
            continue
        buy = s["side"] == "buy"
        sign, adj = (1, 0) if buy else (-1, spread)  # a buy closes at bid, a sell closes at ask
        sl_d = abs(s["entry"] - s["sl"])
        fill = bars[i + 1]["o"] + (spread if buy else 0)
        sl = fill - sign * sl_d
        tp = fill + sign * abs(s["tp"] - s["entry"]) if s.get("tp") is not None else None
        last = i + s["hold"] if s.get("hold") else len(bars) - 1
        for j in range(i + 1, min(last, len(bars) - 1) + 1):
            b = bars[j]
            o, h, l = b["o"] + adj, b["h"] + adj, b["l"] + adj
            if buy and l <= sl:
                exit_ = min(sl, o) - slip
            elif not buy and h >= sl:
                exit_ = max(sl, o) + slip
            elif tp is not None and buy and h >= tp:
                exit_ = max(tp, o)
            elif tp is not None and not buy and l <= tp:
                exit_ = min(tp, o)
            elif s.get("hold") and j == last:
                exit_ = b["c"] + adj  # time exit at the close
            else:
                continue
            comm = COMMISSION_SIDES * spec["comm_usd_per_unit"] * (fill if spec["usd_base"] else 1)  # in quote currency
            nights = swap_charges(bars[i + 1]["time"], b["time"] + step, spec["swap_minute"], spec["triple_day"])
            diff = bars[i + 1].get("diff")
            if diff is None:  # no rate history: today's swap for the whole period (known error for long holds)
                per_night = spec["swap_long"] if buy else spec["swap_short"]
            else:  # historical carry from the rate gap, plus the broker markup implied by today's long/short asymmetry
                per_night = sign * fill * diff / 100 / 365 / pip + (spec["swap_long"] + spec["swap_short"]) / 2
            swap = nights * per_night * pip
            trades.append((bars[i + 1]["time"], (sign * (exit_ - fill) - comm + swap) / sl_d))
            busy = j - 1 if j == last and s.get("hold") else j  # after a time exit at the close, that bar's signal may re-enter
            break
        else:
            break  # still open at the end of the data: dropped
    return trades


def stats(trades):
    rs = [r for _, r in trades]
    win, loss = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    peak = eq = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"n": len(rs), "pf": win / loss if loss else float("inf") if win else 0.0,
            "win": sum(r > 0 for r in rs) / len(rs) if rs else 0.0, "avg_r": sum(rs) / len(rs) if rs else 0.0, "max_dd_r": dd}


def evaluate(bars, spec, strategy, tf, **costs):
    """Choose the session on in-sample data, then confirm it out-of-sample. Returns a result dict.
    costs: spread_pips / slip_pips overrides passed to simulate."""
    f, step = STRATEGIES[strategy], PERIODS[tf][1] * 60
    w = getattr(f, "window", WINDOW)
    signals = [(i, s) for i in range(w - 1, len(bars)) if (s := f(bars[i - w + 1:i + 1]))]
    split = bars[int(len(bars) * GATE["in_sample"])]["time"]
    best = None
    for name, hours in SESSIONS.items():
        trades = simulate(bars, signals, spec, step, hours, rollover=tf != "D1", **costs)
        ins, outs = stats([t for t in trades if t[0] < split]), stats([t for t in trades if t[0] >= split])
        if ins["n"] >= GATE["min_trades"] and (best is None or ins["pf"] > best["in"]["pf"]):
            best = {"session": name, "in": ins, "out": outs}
    if best is None:
        return {"session": "-", "pass": False, "why": f"no session reaches {GATE['min_trades']} in-sample trades"}
    ok_in, ok_out = best["in"]["pf"] >= GATE["pf_in"], best["out"]["pf"] >= GATE["pf_out"]
    why = "" if ok_in and ok_out else "in-sample PF" if not ok_in else "out-of-sample PF"
    return {**best, "pass": ok_in and ok_out, "why": why}


def evaluate_pooled(series, strategy, tf, **costs):
    """series: {pair: (bars, spec)}. All hours, trades from every pair pooled, each pair split at its own 70% point."""
    f, step = STRATEGIES[strategy], PERIODS[tf][1] * 60
    w = getattr(f, "window", WINDOW)
    ins, outs = [], []
    for bars, spec in series.values():
        signals = [(i, s) for i in range(w - 1, len(bars)) if (s := f(bars[i - w + 1:i + 1]))]
        split = bars[int(len(bars) * GATE["in_sample"])]["time"]
        for t in simulate(bars, signals, spec, step, rollover=tf != "D1", **costs):
            (ins if t[0] < split else outs).append(t)
    i, o = stats(sorted(ins)), stats(sorted(outs))
    if i["n"] < GATE["min_trades"]:
        return {"session": "all", "in": i, "out": o, "pass": False, "why": f"< {GATE['min_trades']} in-sample trades"}
    ok_in, ok_out = i["pf"] >= GATE["pf_in"], o["pf"] >= GATE["pf_out"]
    return {"session": "all", "in": i, "out": o, "pass": ok_in and ok_out,
            "why": "" if ok_in and ok_out else "in-sample PF" if not ok_in else "out-of-sample PF"}


def fetch(years=5, tfs=None):
    from kurumi.ctrader import CTrader
    os.makedirs(DATA, exist_ok=True)
    tfs = tfs or sorted({tf for v in TIMEFRAMES.values() for tf in v})
    now = int(time.time())
    with CTrader() as c:
        for pair in PAIRS:
            with open(f"{DATA}/{pair}.json", "w") as fh:
                json.dump(c.symbol(pair), fh)
            for tf in tfs:
                bars = c.history(pair, tf, now - int(years * 365 * 86400), now)
                with open(f"{DATA}/{pair}_{tf}.csv", "w", newline="") as fh:
                    w = csv.DictWriter(fh, ["time", "o", "h", "l", "c", "volume"])
                    w.writeheader()
                    w.writerows(bars)
                first = datetime.fromtimestamp(bars[0]["time"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if bars else "-"
                print(f"{pair} {tf}: {len(bars)} bars from {first}")


def load(pair, tf):
    with open(f"{DATA}/{pair}_{tf}.csv") as fh:
        bars = [{k: (int(v) if k in ("time", "volume") else float(v)) for k, v in r.items()} for r in csv.DictReader(fh)]
    if all(os.path.exists(f"{DATA}/rates_{c}.csv") for c in (pair[:3], pair[3:])):
        rates.annotate(bars, pair)  # historical rate gap: used by carry and by the swap model
    with open(f"{DATA}/{pair}.json") as fh:
        return bars, spec_from_symbol(json.load(fh), pair)


def main(names, no_costs=False):
    costs = {"spread_pips": 0, "slip_pips": 0} if no_costs else {}
    print("costs: NONE (sanity check)" if no_costs else
          f"costs: spread {SPREAD_PIPS} pip, SL slip {SL_SLIP_PIPS} pip, commission x{COMMISSION_SIDES} sides, swap from symbol")
    print(f"gate: PF >= {GATE['pf_in']} in-sample and >= {GATE['pf_out']} out-of-sample, >= {GATE['min_trades']} in-sample trades")
    print(f"{'strategy':15} {'pair':7} {'tf':3} {'session':8} {'n_in':>5} {'PF_in':>6} {'n_out':>5} {'PF_out':>6} {'maxDD_R':>7}  result")
    def row(strategy, pair, tf, r):
        if "in" not in r:
            print(f"{strategy:15} {pair:7} {tf:3} {'-':8} {'':>5} {'':>6} {'':>5} {'':>6} {'':>7}  FAIL ({r['why']})")
            return
        i, o = r["in"], r["out"]
        print(f"{strategy:15} {pair:7} {tf:3} {r['session']:8} {i['n']:5} {i['pf']:6.2f} {o['n']:5} {o['pf']:6.2f} "
              f"{max(i['max_dd_r'], o['max_dd_r']):7.1f}  {'PASS' if r['pass'] else 'FAIL (' + r['why'] + ')'}")

    for strategy in names:
        for tf in TIMEFRAMES[strategy]:
            if strategy in POOLED:
                series = {}
                for pair in PAIRS:
                    bars, spec = load(pair, tf)
                    if no_costs:
                        spec = {**spec, "comm_usd_per_unit": 0.0, "swap_long": 0.0, "swap_short": 0.0}
                    series[pair] = (bars, spec)
                row(strategy, "pooled", tf, evaluate_pooled(series, strategy, tf, **costs))
                continue
            for pair in PAIRS:
                bars, spec = load(pair, tf)
                if no_costs:
                    spec = {**spec, "comm_usd_per_unit": 0.0, "swap_long": 0.0, "swap_short": 0.0}
                row(strategy, pair, tf, evaluate(bars, spec, strategy, tf, **costs))


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["fetch"]:
        fetch(float(a[1]) if a[1:] else 5, a[2:] or None)
    else:
        nc = "--no-costs" in a
        a = [x for x in a if x != "--no-costs"]
        main(a or list(STRATEGIES), nc)
