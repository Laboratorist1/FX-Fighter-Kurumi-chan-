"""Historical short-term interest rates per currency, for carry. Source: OECD "immediate rates" (call money / interbank,
monthly, % per year) as hosted on FRED. No API key: the public fredgraph.csv endpoint.

python -m kurumi.rates      # download into data/rates_<CCY>.csv and print each series' coverage
"""
import bisect
import csv
import io
import os
import sys
import urllib.request
from datetime import datetime, timezone

# One OECD family for every currency so the definitions match. A later ID in a list only fills months the earlier ones lack
# (checked on FRED 2026-12-01): Germany's call rate equals the euro-area one since 2015 and runs past the euro-area series'
# end (2026-01); NZD's 3-month interbank runs ~0.24 pts above its call rate and covers 1973-84 and 2025+, where the call-rate
# series is missing; AUD's 3-month rate covers 1968-90, before its call-rate series starts.
SERIES = {"USD": ["IRSTCI01USM156N"], "EUR": ["IRSTCI01EZM156N", "IRSTCI01DEM156N"], "GBP": ["IRSTCI01GBM156N"],
          "JPY": ["IRSTCI01JPM156N"], "CHF": ["IRSTCI01CHM156N"], "CAD": ["IRSTCI01CAM156N"],
          "AUD": ["IRSTCI01AUM156N", "IR3TIB01AUM156N"], "NZD": ["IRSTCI01NZM156N", "IR3TIB01NZM156N"],
          "ZAR": ["IRSTCI01ZAM156N", "IR3TIB01ZAM156N"], "MXN": ["IRSTCI01MXM156N", "IR3TIB01MXM156N"]}  # journal: USDZAR, USDMXN
LAG = 62 * 86400     # a monthly value dated the 1st is used ~2 months later (publication lag; no peeking ahead)
STALE = 120 * 86400  # beyond this since the last usable value, the rate counts as unknown
DATA = "data"
URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="


def fred(sid):
    """[(date 'YYYY-MM-DD', value str)] from FRED, missing values ('.') dropped."""
    with urllib.request.urlopen(URL + sid, timeout=60) as r:
        text = r.read().decode()
    return [(d, v) for d, v in list(csv.reader(io.StringIO(text)))[1:] if v not in ("", ".")]


def splice(sources):
    """sources: [(sid, rows)] in priority order -> [(date, value, sid)]: each date from the first source that has it."""
    out = {}
    for sid, rows in reversed(sources):  # later sources first, so earlier ones overwrite them
        for d, v in rows:
            out[d] = (d, v, sid)
    return [out[d] for d in sorted(out)]


def spans(spliced):
    """'SID first..last' for each run of consecutive months taken from the same source."""
    runs = []
    for d, _, sid in spliced:
        if runs and runs[-1][0] == sid:
            runs[-1][2] = d[:7]
        else:
            runs.append([sid, d[:7], d[:7]])
    return ", ".join(f"{sid} {a}..{b}" for sid, a, b in runs)


def fetch():
    os.makedirs(DATA, exist_ok=True)
    for ccy, ids in SERIES.items():
        try:
            rows = splice([(sid, fred(sid)) for sid in ids])
        except Exception as e:  # report and carry on: one bad series shouldn't hide the others
            print(f"{ccy}: FAILED {e}")
            continue
        with open(f"{DATA}/rates_{ccy}.csv", "w", newline="") as f:
            csv.writer(f).writerows((d, v) for d, v, _ in rows)
        print(f"{ccy}: {len(rows)} months, last {rows[-1][1]}% | {spans(rows)}" if rows else f"{ccy}: EMPTY")


def read(ccy):
    """[(date 'YYYY-MM-DD', rate %)] as stored: no lag applied."""
    with open(f"{DATA}/rates_{ccy}.csv") as f:
        return [(d, float(v)) for d, v in csv.reader(f)]


def lagged(rows):
    """[(unix time the value becomes usable, rate %)]: a value dated the 1st is usable LAG later."""
    return [(int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) + LAG, v) for d, v in rows]


def load(ccy):
    """[(unix time the value becomes usable, rate %)], oldest first."""
    return lagged(read(ccy))


def rate_at(series, t):
    """Latest usable rate at unix t, or None if none yet or the newest usable one is stale."""
    i = bisect.bisect_right(series, (t, float("inf"))) - 1
    if i < 0 or t - series[i][0] > STALE:
        return None
    return series[i][1]


def annotate(bars, pair):
    """Add bar["diff"] = base rate - quote rate (% per year) as known at the bar's open (2-month lag), or None."""
    base, quote = load(pair[:3]), load(pair[3:])
    for b in bars:
        rb, rq = rate_at(base, b["time"]), rate_at(quote, b["time"])
        b["diff"] = None if rb is None or rq is None else rb - rq
    return bars


if __name__ == "__main__":
    fetch() if sys.argv[1:] in ([], ["fetch"]) else sys.exit(__doc__)
