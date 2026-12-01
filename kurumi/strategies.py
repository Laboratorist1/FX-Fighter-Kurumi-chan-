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


def trend_pullback(bars, rsi_lo=40, rsi_hi=60, atr_mult=2.0, rr=2.0):
    """Trend pullback: trade with the trend (close and EMA50 both beyond EMA200) when RSI(14) recovers from a pullback
    (crosses back above 40 in an uptrend, below 60 in a downtrend). SL atr_mult x ATR, TP rr x the SL distance."""
    c = [b["c"] for b in bars]
    e50, e200 = ema(c, 50)[-1], ema(c, 200)[-1]
    r0, r1 = rsi(c[:-1]), rsi(c)
    d = atr_mult * atr(bars)
    if c[-1] > e200 and e50 > e200 and r0 < rsi_lo <= r1:
        return _signal("buy", c[-1], d, c[-1] + rr * d, f"uptrend pullback, RSI back above {rsi_lo}")
    if c[-1] < e200 and e50 < e200 and r0 > rsi_hi >= r1:
        return _signal("sell", c[-1], d, c[-1] - rr * d, f"downtrend pullback, RSI back below {rsi_hi}")
    return None


trend_pullback.window = 600  # EMA200 needs ~600 bars to forget its seed (0.25% residual)


def london_breakout(bars, rr=2.0, max_range_atr=3.0):
    """H1 only. Asian range = highs/lows of bars opening 00:00-06:59 UTC today. During London (bar closes 08:00-12:00 UTC),
    the first close beyond the range trades the break. SL the other side of the range, TP rr x the SL distance.
    Skips days whose Asian range is wider than max_range_atr x ATR (already a big move)."""
    last = bars[-1]
    day = last["time"] - last["time"] % 86400
    close_hour = (last["time"] + 3600 - day) // 3600
    if not 8 <= close_hour <= 12:
        return None
    asia = [b for b in bars if day <= b["time"] < day + 7 * 3600]
    if len(asia) < 6:  # missing data (e.g. Monday after the weekend gap)
        return None
    hi, lo = max(b["h"] for b in asia), min(b["l"] for b in asia)
    if hi - lo > max_range_atr * atr(bars):
        return None
    earlier = [b["c"] for b in bars if day + 7 * 3600 <= b["time"] < last["time"]]
    if any(x > hi or x < lo for x in earlier):
        return None  # range already broken today: only the first break counts
    c = last["c"]
    if c > hi:
        return _signal("buy", c, c - lo, c + rr * (c - lo), "London break above the Asian range")
    if c < lo:
        return _signal("sell", c, hi - c, c - rr * (hi - c), "London break below the Asian range")
    return None


london_breakout.window = 30


def tsmom(bars, lookback=252, hold=21, atr_mult=3.0):
    """Time-series momentum (D1): long if the close is above the close `lookback` bars ago, short if below.
    Hold `hold` bars then exit at the close (re-entered next bar if still signalled). No TP; SL atr_mult x ATR(20)
    as a safety stop because the risk engine requires one."""
    c = bars[-1]["c"]
    past = bars[-1 - lookback]["c"]
    if c == past:
        return None
    side = "buy" if c > past else "sell"
    d = atr_mult * atr(bars, 20)
    s = _signal(side, c, d, None, f"{lookback}-day return {'up' if side == 'buy' else 'down'}")
    s["hold"] = hold
    return s


tsmom.window = 253


def tsmom_3m(bars):
    return tsmom(bars, lookback=63)


tsmom_3m.window = 64


def carry(bars, threshold=0.5, hold=21, atr_mult=3.0, trend=0):
    """Carry (D1): hold the higher-yielding currency when base - quote rate (bar["diff"], % per year, from kurumi.rates)
    is at least `threshold` points apart. trend > 0: only when the `trend`-day return agrees. Hold `hold` bars,
    exit at the close, no TP, SL atr_mult x ATR(20)."""
    d = bars[-1].get("diff")
    if d is None or abs(d) < threshold:
        return None
    side = "buy" if d > 0 else "sell"
    if trend:
        r = bars[-1]["c"] - bars[-1 - trend]["c"]
        if (r > 0) != (side == "buy") or r == 0:
            return None
    c = bars[-1]["c"]
    s = _signal(side, c, atr_mult * atr(bars, 20), None, f"carry {d:+.2f} pts{', trend agrees' if trend else ''}")
    s["hold"] = hold
    return s


carry.window = 64


def carry_trend(bars):
    return carry(bars, trend=63)


carry_trend.window = 64


STRATEGIES = {"ema_cross": ema_cross, "donchian": donchian, "rsi_bb": rsi_bb,
              "trend_pullback": trend_pullback, "london_breakout": london_breakout,
              "tsmom_12m": tsmom, "tsmom_3m": tsmom_3m, "carry": carry, "carry_trend": carry_trend}
# which timeframes each strategy runs on (PLAN.md "First strategies"; the last two added after the first run)
TIMEFRAMES = {"ema_cross": ("H4",), "donchian": ("H1", "H4"), "rsi_bb": ("H1",),
              "trend_pullback": ("H1", "H4"), "london_breakout": ("H1",),
              "tsmom_12m": ("D1",), "tsmom_3m": ("D1",), "carry": ("D1",), "carry_trend": ("D1",)}
# D1 strategies are gated with trades pooled across all pairs (too few trades per pair for the 100-trade minimum)
POOLED = {"tsmom_12m", "tsmom_3m", "carry", "carry_trend"}
