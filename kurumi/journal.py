"""Live forecast journal. Rules are fixed in PLAN.md ("Journal registration") before the first counted forecast.

Every week each forecaster gives, per instrument and horizon (1 and 4 weeks):
  p_up: probability the price is higher at the end of the horizon (for Treasuries: the bond price, i.e. the yield lower)
  size: probabilities [low, medium, high] that the move is in the bottom, middle or top third of that instrument's own
        moves of the same horizon over the previous 5 years (cut points fixed at forecast time, shown in the snapshot)
Forecasters:
  baseline  50% up, one third per size class: the "no information" forecast the others must beat
  rules     historical frequencies (all available history) given today's trend, carry, financial conditions,
            the instrument's recent volatility and the VIX
  claude    Claude reading the snapshot plus the week's news (journal/ANALYST.md)
Forecasts are committed to git before outcomes exist. Outcomes: change from the first observation after the forecast
date to the first observation at least 7 (or 28) days later, FRED daily data.

python -m kurumi.journal fetch                 # FRED series into data/journal/ (and kurumi.rates for carry)
python -m kurumi.journal snapshot [DATE]       # context for the analyst -> journal/forecasts/DATE/snapshot.md
python -m kurumi.journal validate FILE         # check a forecast file
python -m kurumi.journal rules [DATE]          # baseline.json + rules.json for DATE (run after claude.json is written)
python -m kurumi.journal score                 # score all forecasts whose horizon has passed
"""
import bisect
import csv
import functools
import json
import math
import os
import statistics
import sys
from datetime import date, timedelta

from kurumi import rates

DATA = os.path.join(rates.DATA, "journal")
FORECASTS = os.path.join("journal", "forecasts")
# symbol: (FRED id, kind, base currency, quote currency). Chosen for the most independent weekly moves (PLAN.md).
UNIVERSE = {"EURUSD": ("DEXUSEU", "fx", "EUR", "USD"), "USDJPY": ("DEXJPUS", "fx", "USD", "JPY"),
            "USDCAD": ("DEXCAUS", "fx", "USD", "CAD"), "USDZAR": ("DEXSFUS", "fx", "USD", "ZAR"),
            "USDMXN": ("DEXMXUS", "fx", "USD", "MXN"), "NAS100": ("NASDAQ100", "index", None, None),
            "JPN225": ("NIKKEI225", "index", None, None), "Brent": ("DCOILBRENTEU", "oil", None, None),
            "WTI": ("DCOILWTICO", "oil", None, None), "UST2Y": ("DGS2", "bond", None, None),
            "UST10Y": ("DGS10", "bond", None, None)}
# name: (FRED id, days after its date before it is public)
CONTEXT = {"NFCI": ("NFCI", 5), "VIX": ("VIXCLS", 1), "INDPRO": ("INDPRO", 47), "UNRATE": ("UNRATE", 37),
           "CURVE": ("T10Y2Y", 1), "EPU": ("USEPUINDXD", 1)}
HORIZONS = {"1w": 7, "4w": 28}
LOOKBACK = 260          # weekly points (5 years) for size cut points and terciles
K_DIR, K_SIZE = 50, 30  # shrinkage pseudo-counts toward 50% and toward one third
FORECASTERS = ("baseline", "rules", "claude")
START = date(2026, 12, 6)  # registered first counted forecast: earlier folders (tests) are never scored
SIZES = ("low", "medium", "high")


# ---------- data ----------
def fetch():
    os.makedirs(DATA, exist_ok=True)
    for sid in [v[0] for v in UNIVERSE.values()] + [v[0] for v in CONTEXT.values()]:
        rows = rates.fred(sid)
        with open(f"{DATA}/{sid}.csv", "w", newline="") as f:
            csv.writer(f).writerows(rows)
        print(f"{sid}: {len(rows)} obs, {rows[0][0]} .. {rows[-1][0]}")
    rates.fetch()


@functools.lru_cache(maxsize=None)
def series(sid):
    with open(f"{DATA}/{sid}.csv") as f:
        rows = [(date.fromisoformat(d), float(v)) for d, v in csv.reader(f)]
    return [d for d, _ in rows], [v for _, v in rows]


@functools.lru_cache(maxsize=None)
def value(sid, day, lag=1):
    """(date, value) of the latest observation public on `day` (dated at least `lag` days earlier), or None."""
    ds, vs = series(sid)
    i = bisect.bisect_right(ds, day - timedelta(days=lag)) - 1
    return (ds[i], vs[i]) if i >= 0 else None


def change(kind, a, b):
    """Move from a to b: log return, or for Treasuries minus the yield change (percentage points), so up = price up.
    None when a price is zero or negative (WTI in April 2020): that move counts as missing data."""
    if kind == "bond":
        return -(b - a)
    return math.log(b / a) if a > 0 and b > 0 else None


def outcome(sym, day, days, upto=None):
    """Change from the first observation after `day` to the first one at least `days` later; None if not known yet.
    upto: only observations dated before it count (for building history without peeking)."""
    sid, kind = UNIVERSE[sym][:2]
    ds, vs = series(sid)
    n = bisect.bisect_left(ds, upto) if upto else len(ds)
    i = bisect.bisect_right(ds, day)
    if i >= n:
        return None
    j = bisect.bisect_left(ds, ds[i] + timedelta(days=days), i, n)
    return change(kind, vs[i], vs[j]) if j < n else None


# ---------- features (public data at `day` only) ----------
@functools.lru_cache(maxsize=None)
def cut_points(sym, day, days):
    """Size cut points (low|medium, medium|high) for |move| over `days`: thirds of the previous 5 years' moves."""
    sid, kind = UNIVERSE[sym][:2]
    n = LOOKBACK * 7 // days
    moves = []
    for k in range(n):
        b, a = value(sid, day - timedelta(days=days * k)), value(sid, day - timedelta(days=days * (k + 1)))
        if a is None or b is None:
            break
        m = change(kind, a[1], b[1]) if a[0] != b[0] else None  # same observation twice = a gap: skip that step
        if m is not None:
            moves.append(abs(m))
    if len(moves) < 0.8 * n:
        return None
    return tuple(statistics.quantiles(moves, n=3))


def size_class(move, cuts):
    return 0 if abs(move) < cuts[0] else 1 if abs(move) < cuts[1] else 2


@functools.lru_cache(maxsize=None)
def realized_vol(sym, day):
    """Standard deviation of the last 20 daily moves public on `day`."""
    sid, kind = UNIVERSE[sym][:2]
    ds, vs = series(sid)
    i = bisect.bisect_right(ds, day - timedelta(days=1))
    if i < 21:
        return None
    w = vs[i - 21:i]
    moves = [m for m in (change(kind, a, b) for a, b in zip(w, w[1:])) if m is not None]
    return statistics.stdev(moves) if len(moves) >= 10 else None


def tercile(now, past):
    if now is None or len(past) < 0.8 * LOOKBACK:
        return None
    lo, hi = statistics.quantiles(past, n=3)
    return 0 if now < lo else 1 if now < hi else 2


@functools.lru_cache(maxsize=None)
def vix(day):
    v = value(CONTEXT["VIX"][0], day, CONTEXT["VIX"][1])
    return v[1] if v else None


def rate_gap(sym, day):
    """Base minus quote short-term rate (% a year) usable on `day` (kurumi.rates lag rules), or None."""
    base, quote = UNIVERSE[sym][2:]
    try:
        b, q = rates.rate_at(_lagged(base), _ts(day)), rates.rate_at(_lagged(quote), _ts(day))
    except FileNotFoundError:
        return None
    return None if b is None or q is None else b - q


@functools.lru_cache(maxsize=None)
def _lagged(ccy):
    return rates.load(ccy)


def _ts(day):
    return int(math.ceil((day - date(1970, 1, 1)).total_seconds()))


@functools.lru_cache(maxsize=None)
def features(sym, day):
    """(direction cell, size cell) from data public on `day`, or None if something is missing.
    direction: 12-week trend up?, carry positive? (FX only), financial conditions tightening over 4 weeks?
    size: tercile of the instrument's 20-day volatility and of the VIX, each vs their previous 5 years."""
    sid, kind = UNIVERSE[sym][:2]
    now, then = value(sid, day), value(sid, day - timedelta(days=84))
    nf_now, nf_then = value("NFCI", day, 5), value("NFCI", day - timedelta(days=28), 5)
    if None in (now, then, nf_now, nf_then) or now[0] == then[0]:
        return None
    trend = change(kind, then[1], now[1])
    if trend is None:
        return None
    carry = None
    if kind == "fx":
        g = rate_gap(sym, day)
        if g is None:
            return None
        carry = g > 0
    vol_t = tercile(realized_vol(sym, day), [x for x in (realized_vol(sym, day - timedelta(days=7 * k))
                                                          for k in range(1, LOOKBACK + 1)) if x is not None])
    vix_t = tercile(vix(day), [x for x in (vix(day - timedelta(days=7 * k)) for k in range(1, LOOKBACK + 1))
                               if x is not None])
    if vol_t is None or vix_t is None:
        return None
    return (trend > 0, carry, nf_now[1] > nf_then[1]), (vol_t, vix_t)


# ---------- forecasters ----------
def baseline_forecast(day):
    return {s: {h: {"p_up": 0.5, "size": [1 / 3, 1 / 3, 1 / 3]} for h in HORIZONS} for s in UNIVERSE}


def rules_forecast(day, earliest=date(1990, 1, 1)):
    """Shrunk historical frequencies in today's cells. History: every 7 days back from `day`, only outcomes that were
    fully known before `day`."""
    out = {}
    for sym in UNIVERSE:
        out[sym] = {}
        cell_now = features(sym, day)
        for h, days in HORIZONS.items():
            up, n_dir, size, n_size = 0, 0, [0, 0, 0], 0
            k = days // 7 + 1
            while True:
                past = day - timedelta(days=7 * k)
                if past < earliest:
                    break
                k += 1
                f, cuts = features(sym, past), cut_points(sym, past, days)
                move = outcome(sym, past, days, upto=day)
                if cell_now is None or f is None or cuts is None or move is None:
                    continue
                if f[0] == cell_now[0] and move != 0:
                    up, n_dir = up + (move > 0), n_dir + 1
                if f[1] == cell_now[1]:
                    size[size_class(move, cuts)] += 1
                    n_size += 1
            p_up = (up + K_DIR / 2) / (n_dir + K_DIR)
            p_size = [(c + K_SIZE / 3) / (n_size + K_SIZE) for c in size]
            out[sym][h] = {"p_up": round(p_up, 4), "size": [round(x, 4) for x in p_size], "n": [n_dir, n_size]}
    return out


# ---------- files ----------
def folder(day):
    return os.path.join(FORECASTS, day.isoformat())


def write(day, name, forecasts, note=""):
    os.makedirs(folder(day), exist_ok=True)
    path = os.path.join(folder(day), f"{name}.json")
    with open(path, "w") as f:
        json.dump({"forecaster": name, "date": day.isoformat(), "note": note, "forecasts": forecasts}, f, indent=1)
    return path


def validate(doc):
    """List of problems with a forecast document (empty = valid)."""
    errs = []
    if doc.get("forecaster") not in FORECASTERS:
        errs.append(f"forecaster must be one of {FORECASTERS}")
    try:
        date.fromisoformat(doc.get("date", ""))
    except ValueError:
        errs.append("date must be YYYY-MM-DD")
    fc = doc.get("forecasts", {})
    for sym in UNIVERSE:
        for h in HORIZONS:
            x = fc.get(sym, {}).get(h)
            if not isinstance(x, dict):
                errs.append(f"{sym} {h}: missing")
                continue
            p, s = x.get("p_up"), x.get("size")
            if not isinstance(p, (int, float)) or not 0.01 <= p <= 0.99:
                errs.append(f"{sym} {h}: p_up must be a number in [0.01, 0.99]")
            if not (isinstance(s, list) and len(s) == 3 and all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in s)
                    and abs(sum(s) - 1) < 0.01):
                errs.append(f"{sym} {h}: size must be 3 probabilities summing to 1")
    return errs


# ---------- snapshot for the analyst ----------
def snapshot(day):
    lines = [f"# Forecast snapshot, {day.isoformat()} (only data public by this date; dates shown per value)", "",
             "## Economy (US unless stated)"]
    nf, nf4 = value("NFCI", day, 5), value("NFCI", day - timedelta(days=28), 5)
    lines.append(f"- Financial conditions (Chicago Fed NFCI, higher = tighter): {nf[1]:+.3f} ({nf[0]}), "
                 f"4-week change {nf[1] - nf4[1]:+.3f}")
    v = value("VIXCLS", day)
    lines.append(f"- VIX: {v[1]:.1f} ({v[0]}), tercile vs last 5 years: "
                 f"{SIZES[tercile(vix(day), [x for x in (vix(day - timedelta(days=7 * k)) for k in range(1, LOOKBACK + 1)) if x])]}")
    ip, ip12 = value("INDPRO", day, 47), value("INDPRO", day - timedelta(days=365), 47)
    lines.append(f"- Industrial production: {(ip[1] / ip12[1] - 1) * 100:+.1f}% vs a year earlier ({ip[0]:%Y-%m})")
    u, u3 = value("UNRATE", day, 37), value("UNRATE", day - timedelta(days=91), 37)
    lines.append(f"- Unemployment: {u[1]:.1f}% ({u[0]:%Y-%m}), 3-month change {u[1] - u3[1]:+.1f}")
    c = value("T10Y2Y", day)
    lines.append(f"- Yield curve, 10-year minus 2-year: {c[1]:+.2f} ({c[0]})")
    ds, vs = series("USEPUINDXD")
    i = bisect.bisect_right(ds, day - timedelta(days=1))
    recent, five = vs[max(0, i - 30):i], vs[max(0, i - 1826):i]
    lines.append(f"- Economic policy uncertainty (daily index): last 30 days average {statistics.mean(recent):.0f}, "
                 f"5-year median {statistics.median(five):.0f}")
    lines += ["", "## Short-term interest rates (% a year, OECD; usable values with the 2-month publication lag)"]
    lines.append(" | ".join(f"{ccy} {rates.rate_at(_lagged(ccy), _ts(day)):.2f}" for ccy in rates.SERIES
                            if rates.rate_at(_lagged(ccy), _ts(day)) is not None))
    lines += ["", "## Instruments (changes are % for prices; for UST2Y/UST10Y they are minus the yield change in "
                  "percentage points, so + = bond price up)", "",
              "Changes run back from each series' last observation. FRED's data arrives with delays (the Fed's exchange "
              "rates by a week or more), so check today's levels in the news before forecasting.", "",
              "| symbol | last (date) | 1w | 4w | 12w | carry pts | 20-day vol tercile | 1w size cut points | "
              "4w size cut points |", "|---|---|---|---|---|---|---|---|---|"]
    for sym, (sid, kind, _, _) in UNIVERSE.items():
        last = value(sid, day)
        mv = []
        for w in (1, 4, 12):
            a = value(sid, last[0] - timedelta(days=7 * w - 1))  # latest observation at least w weeks before the last one
            m = change(kind, a[1], last[1]) if a else None
            mv.append(None if m is None else m * (1 if kind == "bond" else 100))
        g = rate_gap(sym, day) if kind == "fx" else None
        vt = tercile(realized_vol(sym, day), [x for x in (realized_vol(sym, day - timedelta(days=7 * k))
                                                          for k in range(1, LOOKBACK + 1)) if x is not None])
        scale = 1 if kind == "bond" else 100
        cuts = [cut_points(sym, day, d) for d in HORIZONS.values()]
        cut_txt = [f"{c[0] * scale:.2f} / {c[1] * scale:.2f}" if c else "n/a" for c in cuts]
        mv = ["n/a" if m is None else f"{m:+.2f}" for m in mv]
        lines.append(f"| {sym} | {last[1]:g} ({last[0]}) | {mv[0]} | {mv[1]} | {mv[2]} | "
                     f"{'' if g is None else f'{g:+.2f}'} | {SIZES[vt] if vt is not None else 'n/a'} | {cut_txt[0]} | "
                     f"{cut_txt[1]} |")
    lines += ["", "Size classes: |move| below the first cut point = low, between = medium, above the second = high "
                  "(same units as the change columns)."]
    return "\n".join(lines) + "\n"


# ---------- scoring ----------
def brier(p, up):
    return (p - up) ** 2


def rps(probs, cls):
    """Ranked probability score for 3 ordered classes, scaled 0..1 (lower is better)."""
    obs = [1 if i == cls else 0 for i in range(3)]
    cp, co = 0.0, 0.0
    total = 0.0
    for i in range(2):
        cp += probs[i]
        co += obs[i]
        total += (cp - co) ** 2
    return total / 2


def score(root=FORECASTS, start=START):
    """Per forecaster and horizon: mean Brier (direction) and RPS (size) over all scorable forecasts, the same for the
    baseline on the same items, and t-statistics of the weekly mean improvement over the baseline.
    Folders dated before `start`, or not named as a date, are ignored."""
    rows = {}  # (forecaster, horizon) -> {week: [(brier, brier_base, rps, rps_base)]}
    for d in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        try:
            day = date.fromisoformat(d)
        except ValueError:
            continue
        if day < start:
            continue
        docs = {}
        for name in FORECASTERS:
            p = os.path.join(root, d, f"{name}.json")
            if os.path.exists(p):
                with open(p) as f:
                    docs[name] = json.load(f)["forecasts"]
        for h, days in HORIZONS.items():
            for sym in UNIVERSE:
                move, cuts = outcome(sym, day, days), cut_points(sym, day, days)
                if move is None or cuts is None or move == 0:
                    continue
                up, cls = 1 if move > 0 else 0, size_class(move, cuts)
                base = (brier(0.5, up), rps([1 / 3] * 3, cls))
                for name, fc in docs.items():
                    x = fc[sym][h]
                    rows.setdefault((name, h), {}).setdefault(d, []).append(
                        (brier(x["p_up"], up), base[0], rps(x["size"], cls), base[1]))
    out = []
    for (name, h), weeks in sorted(rows.items()):
        items = [x for v in weeks.values() for x in v]
        wk_dir = [statistics.mean(b0 - b for b, b0, _, _ in v) for v in weeks.values()]
        wk_size = [statistics.mean(r0 - r for _, _, r, r0 in v) for v in weeks.values()]
        lag = HORIZONS[h] // 7 - 1  # overlapping 4-week outcomes: Newey-West with 3 lags

        def t(xs):
            if len(xs) < 3:
                return float("nan")
            m = statistics.mean(xs)
            c = [x - m for x in xs]
            var = sum(v * v for v in c) / len(c)
            for L in range(1, lag + 1):
                var += 2 * (1 - L / (lag + 1)) * sum(c[i] * c[i - L] for i in range(L, len(c))) / len(c)
            return m / math.sqrt(var / len(c)) if var > 0 else float("nan")
        out.append({"forecaster": name, "horizon": h, "weeks": len(weeks), "items": len(items),
                    "brier": statistics.mean(x[0] for x in items), "brier_base": statistics.mean(x[1] for x in items),
                    "rps": statistics.mean(x[2] for x in items), "rps_base": statistics.mean(x[3] for x in items),
                    "t_dir": t(wk_dir), "t_size": t(wk_size)})
    return out


def main(a):
    cmd, rest = (a[0], a[1:]) if a else ("", [])
    day = date.fromisoformat(rest[0]) if rest and cmd in ("snapshot", "rules") else date.today()
    if cmd == "fetch":
        fetch()
    elif cmd == "snapshot":
        text = snapshot(day)
        os.makedirs(folder(day), exist_ok=True)
        with open(os.path.join(folder(day), "snapshot.md"), "w") as f:
            f.write(text)
        print(text)
    elif cmd == "validate" and rest:
        with open(rest[0]) as f:
            errs = validate(json.load(f))
        print("valid" if not errs else "\n".join(errs))
        sys.exit(1 if errs else 0)
    elif cmd == "rules":
        print(write(day, "baseline", baseline_forecast(day)))
        print(write(day, "rules", rules_forecast(day), "shrunk historical frequencies, see kurumi/journal.py"))
    elif cmd == "score":
        res = score()
        if not res:
            print("nothing to score yet")
        for r in res:
            print(f"{r['forecaster']:8} {r['horizon']}: {r['weeks']} weeks, {r['items']} forecasts | direction Brier "
                  f"{r['brier']:.4f} vs baseline {r['brier_base']:.4f} (t {r['t_dir']:.2f}) | size RPS {r['rps']:.4f} "
                  f"vs {r['rps_base']:.4f} (t {r['t_size']:.2f})")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
