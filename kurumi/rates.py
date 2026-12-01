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

# ponytail: one series family for every currency so the definitions match. Swap IDs here if one turns out stale.
SERIES = {"USD": "IRSTCI01USM156N", "EUR": "IRSTCI01EZM156N", "GBP": "IRSTCI01GBM156N", "JPY": "IRSTCI01JPM156N",
          "CHF": "IRSTCI01CHM156N", "CAD": "IRSTCI01CAM156N", "AUD": "IRSTCI01AUM156N", "NZD": "IRSTCI01NZM156N"}
LAG = 62 * 86400     # a monthly value dated the 1st is used ~2 months later (publication lag; no peeking ahead)
STALE = 120 * 86400  # beyond this since the last usable value, the rate counts as unknown
DATA = "data"
URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="


def fetch():
    os.makedirs(DATA, exist_ok=True)
    for ccy, sid in SERIES.items():
        try:
            with urllib.request.urlopen(URL + sid, timeout=30) as r:
                text = r.read().decode()
        except Exception as e:  # report and carry on: one bad series shouldn't hide the others
            print(f"{ccy} {sid}: FAILED {e}")
            continue
        rows = [(d, v) for d, v in list(csv.reader(io.StringIO(text)))[1:] if v not in ("", ".")]
        with open(f"{DATA}/rates_{ccy}.csv", "w", newline="") as f:
            csv.writer(f).writerows(rows)
        print(f"{ccy} {sid}: {len(rows)} months, {rows[0][0]} .. {rows[-1][0]}, last {rows[-1][1]}%" if rows else f"{ccy} {sid}: EMPTY")


def load(ccy):
    """[(unix time the value becomes usable, rate %)], oldest first."""
    with open(f"{DATA}/rates_{ccy}.csv") as f:
        out = []
        for d, v in csv.reader(f):
            t = int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
            out.append((t + LAG, float(v)))
    return out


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
