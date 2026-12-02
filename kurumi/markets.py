"""Read-only inventory of what this cTrader account can trade, for exploring markets beyond FX. Places nothing.

python -m kurumi.markets     # asset classes and categories; for each non-FX class with <= DETAIL_MAX symbols: when its
                             # monthly history starts, current price, holding cost per year, commission, spread snapshot
python -m kurumi.markets find USDZAR USDMXN   # are these symbols on the account? history start, costs; near matches if not
"""
import re
import sys
import time

from kurumi.ctrader import PRICE, CTrader

ASSET_CLASSES, CATEGORIES, SYMBOLS, SYMBOL_BY_ID, SUBSCRIBE_SPOTS, SPOT_EVENT, TRENDBARS = 2153, 2160, 2114, 2116, 2127, 2131, 2137
MN1 = 14          # monthly trendbars
DETAIL_MAX = 100  # bigger asset classes (shares) are only counted


def call(c, ptype, payload, tries=4):
    """c._call, waiting out the server's rate limit (BLOCKED_PAYLOAD_TYPE) instead of failing."""
    for i in range(tries):
        try:
            return c._call(ptype, payload)
        except RuntimeError as e:
            if "BLOCKED_PAYLOAD_TYPE" not in str(e) or i == tries - 1:
                raise
            m = re.search(r"'retryAfter': (\d+)", str(e))
            time.sleep(int(m.group(1)) if m else 5)


def per_year(sym, value, price):
    """A swap value of this symbol as % per year of the position's value (positive = the account receives)."""
    t = sym.get("swapCalculationType", 0)
    if t == 1:  # PERCENTAGE: already annual %
        return value
    unit = 10 ** -sym["pipPosition"] if t == 0 else 10 ** -sym["digits"]  # PIPS or POINTS, charged per day
    return value * unit * 365 / price * 100


def commission_text(sym):
    """Commission per side, in the symbol's own terms (ProtoOACommissionType)."""
    r = sym.get("preciseTradingCommissionRate", 0)
    if not r:
        return "none"
    t = sym.get("commissionType", 1)
    if t == 3:  # PERCENTAGE_OF_VALUE, x10^5
        return f"{r / 1e5:.4g}% of value"
    v = r / 1e8
    return {1: f"${v:g}/M USD", 2: f"${v:g}/lot", 4: f"{v:g} quote/lot"}.get(t, f"{v:g} (type {t})")


def first_bar(c, sid, now_ms):
    """(first monthly bar 'YYYY-MM', latest monthly close) for a symbol. If the server says hasMore, it asks again for
    the part before the earliest bar it got, whichever end of the range the server returned first."""
    first = last_close = None
    to = now_ms
    for _ in range(20):
        r = call(c, TRENDBARS, c._acc(symbolId=sid, period=MN1, fromTimestamp=0, toTimestamp=to))
        bars = r.get("trendbar", [])
        if not bars:
            break
        if last_close is None:
            b = max(bars, key=lambda x: x["utcTimestampInMinutes"])
            last_close = (b["low"] + b.get("deltaClose", 0)) / PRICE
        t = min(x["utcTimestampInMinutes"] for x in bars)
        if first is not None and t >= first:
            break
        first = t
        if not r.get("hasMore"):
            break
        to = t * 60_000
        time.sleep(0.3)
    return (time.strftime("%Y-%m", time.gmtime(first * 60)) if first is not None else None), last_close


def spread_snapshot(c, sids, seconds=8):
    """{symbolId: (bid, ask)} from spot events over a few seconds. Closed markets send nothing."""
    quotes = {}
    try:
        call(c, SUBSCRIBE_SPOTS, c._acc(symbolId=sids))
    except RuntimeError as e:
        print(f"(spread snapshot unavailable: {e})")
        return quotes
    end = time.time() + seconds
    while time.time() < end:
        try:
            m = c._recv(timeout=max(0.1, end - time.time()))
        except TimeoutError:
            break
        p = m.get("payload", {})
        if m["payloadType"] == SPOT_EVENT:
            b, a = quotes.get(p.get("symbolId"), (None, None))
            quotes[p.get("symbolId")] = (p.get("bid", b), p.get("ask", a))
    return {k: (b / PRICE, a / PRICE) for k, (b, a) in quotes.items() if b and a}


def detail_classes(by_class):
    """Classes worth a detailed look: not FX (already tested) and small enough to list."""
    return [n for n, v in sorted(by_class.items()) if len(v) <= DETAIL_MAX and not re.search(r"forex|\bfx\b", n, re.I)]


def main():
    with CTrader() as c:
        classes = {a["id"]: a.get("name", "?") for a in call(c, ASSET_CLASSES, c._acc()).get("assetClass", [])}
        cats = {k["id"]: (k["assetClassId"], k["name"]) for k in call(c, CATEGORIES, c._acc()).get("symbolCategory", [])}
        syms = [s for s in call(c, SYMBOLS, c._acc()).get("symbol", []) if s.get("enabled", True)]
        by_class = {}
        for s in syms:
            cls, cat = cats.get(s.get("symbolCategoryId"), (None, "?"))
            by_class.setdefault(classes.get(cls, "?"), []).append((cat, s))
        print("ASSET CLASSES (enabled symbols, by category)")
        for name, items in sorted(by_class.items(), key=lambda x: -len(x[1])):
            per_cat = {}
            for cat, _ in items:
                per_cat[cat] = per_cat.get(cat, 0) + 1
            print(f"  {name}: {len(items)} | " + ", ".join(f"{k} {v}" for k, v in sorted(per_cat.items())))
        detail = detail_classes(by_class)
        ids = [s["symbolId"] for n in detail for _, s in by_class[n]]
        full = {}
        for i in range(0, len(ids), 50):
            for s in call(c, SYMBOL_BY_ID, c._acc(symbolId=ids[i:i + 50])).get("symbol", []):
                full[s["symbolId"]] = s
        now_ms = int(time.time() * 1000)
        rows = []
        for n in detail:
            for cat, sym in sorted(by_class[n], key=lambda x: (x[0], x[1].get("symbolName", ""))):
                try:
                    start, price = first_bar(c, sym["symbolId"], now_ms)
                except RuntimeError as e:  # one symbol's history refused shouldn't stop the inventory
                    start, price = "err: " + str(e)[-40:], None
                rows.append((n, cat, sym, start, price))
                time.sleep(0.3)
        quotes = spread_snapshot(c, ids) if ids else {}  # last: live ticks would otherwise stream during the requests
    print("\nDETAIL: swap = % per year of position value (+ receive, - pay); markup = -(long + short) / 2;")
    print("commission per side; spread = snapshot now, basis points of price; history = first monthly bar")
    print(f"{'symbol':14} {'category':16} {'description':28} {'history':>7} {'price':>11} {'long':>6} {'short':>6} "
          f"{'markup':>6} {'commission':>14} {'spread':>7}")
    shown = None
    for n, cat, sym, start, price in rows:
        if n != shown:
            print(f"[{n}]")
            shown = n
        f = full.get(sym["symbolId"], {})
        if price and f:
            lo, sh = per_year(f, f.get("swapLong", 0), price), per_year(f, f.get("swapShort", 0), price)
            swaps = f"{lo:6.2f} {sh:6.2f} {-(lo + sh) / 2:6.2f}"
        else:
            swaps = f"{'?':>6} {'?':>6} {'?':>6}"
        q = quotes.get(sym["symbolId"])
        spread = f"{(q[1] - q[0]) / ((q[0] + q[1]) / 2) * 1e4:7.1f}" if q else f"{'closed':>7}"
        print(f"{sym.get('symbolName', '?')[:14]:14} {cat[:16]:16} {(sym.get('description') or '')[:28]:28} "
              f"{start or '-':>7} {price if price else 0:11.5g} {swaps} {commission_text(f) if f else '?':>14} {spread}")


def norm(name):
    return name.replace("/", "").replace("_", "").upper()


def find_lines(c, wanted, syms, cats, full_of):
    """Report lines for `find`: one per wanted symbol, with near matches (same currency code) when it's missing."""
    by_name = {norm(s.get("symbolName", "")): s for s in syms}
    now_ms = int(time.time() * 1000)
    lines = []
    for w in wanted:
        s = by_name.get(norm(w))
        if s is None:
            codes = {norm(w)[:3], norm(w)[3:6]} - {"USD", ""}
            near = sorted(x.get("symbolName", "") for x in syms if any(cd in norm(x.get("symbolName", "")) for cd in codes))
            lines.append(f"{w}: NOT on this account" + (f" (symbols with {'/'.join(sorted(codes))}: {', '.join(near[:15])})"
                                                        if near else ""))
            continue
        f = full_of(s["symbolId"])
        start, price = first_bar(c, s["symbolId"], now_ms)
        swaps = ""
        if price and f:
            lo, sh = per_year(f, f.get("swapLong", 0), price), per_year(f, f.get("swapShort", 0), price)
            swaps = f", swap long {lo:+.2f} / short {sh:+.2f} %/yr (markup {-(lo + sh) / 2:.2f})"
        cat = cats.get(s.get("symbolCategoryId"), (None, "?"))[1]
        lines.append(f"{w}: found as {s.get('symbolName')} ({s.get('description', '')}, {cat}), history from {start}, "
                     f"price {price:g}{swaps}, commission {commission_text(f) if f else '?'}")
    return lines


def find(wanted):
    with CTrader() as c:
        cats = {k["id"]: (k["assetClassId"], k["name"]) for k in call(c, CATEGORIES, c._acc()).get("symbolCategory", [])}
        syms = [s for s in call(c, SYMBOLS, c._acc()).get("symbol", []) if s.get("enabled", True)]
        full_of = lambda sid: (call(c, SYMBOL_BY_ID, c._acc(symbolId=[sid])).get("symbol") or [{}])[0]
        for line in find_lines(c, wanted, syms, cats, full_of):
            print(line)


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a:
        main()
    elif a[0] == "find" and a[1:]:
        find(a[1:])
    else:
        sys.exit(__doc__)
