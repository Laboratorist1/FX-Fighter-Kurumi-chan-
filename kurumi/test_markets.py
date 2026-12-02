"""Offline self-test for the market inventory (stub connection, no network): python -m kurumi.test_markets"""
import calendar
import math

from kurumi import markets as M

# Swap conversions to % per year of position value, all three ProtoOASwapCalculationType values.
eurusd = {"swapCalculationType": 0, "pipPosition": 4, "swapLong": -0.71, "swapShort": 0.14}
lo, sh = M.per_year(eurusd, -0.71, 1.0857), M.per_year(eurusd, 0.14, 1.0857)
assert math.isclose(lo, -0.71 * 0.0001 * 365 / 1.0857 * 100)
assert round(-(lo + sh) / 2, 2) == 0.96  # same markup kurumi.longhist check reported for EURUSD (0.95, from the H.10 price)
assert math.isclose(M.per_year({"swapCalculationType": 2, "digits": 2}, -50, 5000), -3.65)  # points per day
assert M.per_year({"swapCalculationType": 1}, -4.2, 123.0) == -4.2                           # already annual %
assert M.commission_text({"commissionType": 2, "preciseTradingCommissionRate": 300000000}) == "$3/lot"
assert M.commission_text({"commissionType": 3, "preciseTradingCommissionRate": 500}) == "0.005% of value"
assert M.commission_text({"commissionType": 1, "preciseTradingCommissionRate": 3500000000}) == "$35/M USD"
assert M.commission_text({}) == "none"


def minutes(y, m):
    return calendar.timegm((y, m, 1, 0, 0, 0)) // 60


def bars(y0, y1):
    return [{"utcTimestampInMinutes": minutes(y, mo), "low": 100_000 * (y - 2000), "deltaClose": 5_000}
            for y in range(y0, y1 + 1) for mo in range(1, 13)]


class Stub:
    def __init__(self, answers):
        self.answers, self.seen = answers, []

    def _acc(self, **kw):
        return kw

    def _call(self, ptype, payload):
        self.seen.append(payload)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


now = minutes(2026, 12) * 60_000
# Server answers the latest part first, then (asked again up to the earliest bar) the older part.
s = Stub([{"trendbar": bars(2015, 2026), "hasMore": True}, {"trendbar": bars(2010, 2014), "hasMore": False}])
assert M.first_bar(s, 1, now) == ("2010-01", 26.05) and s.seen[1]["toTimestamp"] == minutes(2015, 1) * 60_000
# Server answers the earliest part first and repeats it when asked again: stop, don't loop.
s = Stub([{"trendbar": bars(2010, 2014), "hasMore": True}, {"trendbar": bars(2010, 2014), "hasMore": True}])
assert M.first_bar(s, 1, now) == ("2010-01", 14.05) and len(s.seen) == 2
assert M.first_bar(Stub([{"trendbar": []}]), 1, now) == (None, None)
# Rate limit: wait the server's retryAfter, then retry. Other errors still raise.
s = Stub([RuntimeError("cTrader error: {'errorCode': 'BLOCKED_PAYLOAD_TYPE', 'retryAfter': 0}"), {"ok": 1}])
assert M.call(s, 2137, {}) == {"ok": 1}
try:
    M.call(Stub([RuntimeError("cTrader error: {'errorCode': 'INVALID_REQUEST'}")]), 2137, {})
    raise AssertionError("other errors must raise")
except RuntimeError as e:
    assert "INVALID_REQUEST" in str(e)


class Spots(Stub):  # subscribe answers {}, then spot events, then silence
    def __init__(self, events):
        super().__init__([{}])
        self.events = events

    def _recv(self, timeout=15):
        if not self.events:
            raise TimeoutError
        return self.events.pop(0)


ev = [{"payloadType": 2131, "payload": {"symbolId": 7, "bid": 499_900_000}},
      {"payloadType": 2131, "payload": {"symbolId": 7, "ask": 500_100_000}},   # bid and ask arrive separately
      {"payloadType": 2131, "payload": {"symbolId": 8, "bid": 100_000}}]       # never gets an ask: dropped
assert M.spread_snapshot(Spots(ev), [7, 8], seconds=1) == {7: (4999.0, 5001.0)}
# Detail only for non-FX classes small enough to list.
by_class = {"Forex": [0] * 70, "FX Crosses": [0] * 5, "Indices": [0] * 25, "Shares": [0] * 1100, "Metals": [0] * 10}
assert M.detail_classes(by_class) == ["Indices", "Metals"]
# find: present symbols report history and costs; missing ones list near matches by currency code.
syms = [{"symbolId": 1, "symbolName": "USDZAR", "description": "US Dollar vs South African Rand", "symbolCategoryId": 5},
        {"symbolId": 2, "symbolName": "EURZAR", "symbolCategoryId": 5}, {"symbolId": 3, "symbolName": "EURUSD", "symbolCategoryId": 5}]
full = {1: {"swapCalculationType": 0, "pipPosition": 4, "swapLong": 3.0, "swapShort": -9.0, "commissionType": 2,
            "preciseTradingCommissionRate": 300000000}}
lines = M.find_lines(Stub([{"trendbar": bars(2016, 2026), "hasMore": False}]), ["USD/ZAR", "USDMXN"], syms, {5: (1, "FX Exotics")},
                     lambda sid: full.get(sid, {}))
assert lines[0].startswith("USD/ZAR: found as USDZAR (US Dollar vs South African Rand, FX Exotics), history from 2016-01")
assert "commission $3/lot" in lines[0] and "markup" in lines[0]
assert lines[1] == "USDMXN: NOT on this account"  # no symbol contains MXN
lines = M.find_lines(Stub([]), ["GBPZAR"], syms, {}, lambda sid: {})  # missing, but other ZAR pairs exist
assert lines == ["GBPZAR: NOT on this account (symbols with GBP/ZAR: EURZAR, USDZAR)"], lines
print("markets ok")
