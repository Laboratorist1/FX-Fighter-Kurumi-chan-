"""Baseline strategies. Each takes the most recent completed bars (oldest first, >= WINDOW of them) and returns
a signal dict {side, entry, sl, tp, reason} for the LAST bar, or None. entry is that bar's close (bid)."""
from statistics import mean, pstdev

WINDOW = 250  # bars handed to a strategy; enough for EMA50 to converge


def ema(xs, n):
    a, e = 2 / (n + 1), xs[0]
    out = []
    for x in xs:
        e = a * x + (1 - a) * e
        out.append(e)
    return out


def atr(bars, n=14):
    # ponytail: simple mean of true range, not Wilder smoothing. Close enough for stop distances.
    tr = [max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])) for p, b in zip(bars[-n - 1:], bars[-n:])]
    return mean(tr)


def rsi(closes, n=14):
    # ponytail: Cutler's RSI (simple averages), not Wilder's. Same idea, slightly noisier.
    d = [b - a for a, b in zip(closes[-n - 1:], closes[-n:])]
    up, down = sum(x for x in d if x > 0), -sum(x for x in d if x < 0)
    return 100.0 if down == 0 else 100 - 100 / (1 + up / down)


def _signal(side, entry, sl_dist, tp, reason):
    sl = entry - sl_dist if side == "buy" else entry + sl_dist
    return {"side": side, "entry": entry, "sl": sl, "tp": tp, "reason": reason}


def ema_cross(bars, fast=20, slow=50, atr_mult=2.0, rr=2.0):
    """Trend: EMA fast crosses EMA slow. SL atr_mult x ATR, TP rr x the SL distance."""
    c = [b["c"] for b in bars]
    f, s = ema(c, fast), ema(c, slow)
    up, down = f[-2] <= s[-2] and f[-1] > s[-1], f[-2] >= s[-2] and f[-1] < s[-1]
    if not (up or down):
        return None
    side, d = ("buy" if up else "sell"), atr_mult * atr(bars)
    return _signal(side, c[-1], d, c[-1] + (rr * d if up else -rr * d), f"EMA{fast} crossed {'above' if up else 'below'} EMA{slow}")


def donchian(bars, n=20, atr_mult=2.0, rr=2.0):
    """Breakout: close breaks the prior n-bar high/low (fresh break only). SL atr_mult x ATR, TP rr x the SL distance."""
    c = bars[-1]["c"]
    hi, lo = max(b["h"] for b in bars[-n - 1:-1]), min(b["l"] for b in bars[-n - 1:-1])
    phi, plo = max(b["h"] for b in bars[-n - 2:-2]), min(b["l"] for b in bars[-n - 2:-2])
    up, down = c > hi and bars[-2]["c"] <= phi, c < lo and bars[-2]["c"] >= plo
    if not (up or down):
        return None
    d = atr_mult * atr(bars)
    return _signal("buy" if up else "sell", c, d, c + (rr * d if up else -rr * d), f"{n}-bar {'high' if up else 'low'} breakout")


def rsi_bb(bars, n=20, k=2.0, lo=30, hi=70, atr_mult=1.5):
    """Mean reversion: RSI(14) extreme AND close outside the Bollinger band, only while ranging.
    Ranging = EMA50 moved less than 0.5 ATR over the last 10 bars. SL atr_mult x ATR, TP the middle band."""
    c = [b["c"] for b in bars]
    mid, sd = mean(c[-n:]), pstdev(c[-n:])
    a = atr(bars)
    e = ema(c, 50)
    if abs(e[-1] - e[-11]) >= 0.5 * a:
        return None
    r = rsi(c)
    if r < lo and c[-1] < mid - k * sd:
        return _signal("buy", c[-1], atr_mult * a, mid, f"RSI {r:.0f} below lower band, ranging")
    if r > hi and c[-1] > mid + k * sd:
        return _signal("sell", c[-1], atr_mult * a, mid, f"RSI {r:.0f} above upper band, ranging")
    return None


STRATEGIES = {"ema_cross": ema_cross, "donchian": donchian, "rsi_bb": rsi_bb}
# which timeframes each strategy runs on (PLAN.md "First strategies")
TIMEFRAMES = {"ema_cross": ("H4",), "donchian": ("H1", "H4"), "rsi_bb": ("H1",)}
