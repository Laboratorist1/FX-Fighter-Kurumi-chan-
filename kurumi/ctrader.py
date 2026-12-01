"""Minimal cTrader Open API client: JSON over WebSocket, port 5036.

Message ids and fields come from spotware/openapi-proto-messages (OpenApiMessages.proto).
Env: CTRADER_CLIENT_ID, CTRADER_CLIENT_SECRET, CTRADER_ACCOUNT_ID, CTRADER_LIVE=1 for live.
Tokens live in CTRADER_TOKEN_FILE (default ctrader_token.json) and are refreshed automatically when < 7 days remain.
First run only: CTRADER_REFRESH_TOKEN (from the Playground) bootstraps the file; it is refreshed at once to learn the expiry.
Force a refresh: python -m kurumi.ctrader refresh
Smoke test (read-only, places nothing): python -m kurumi.ctrader
Find your CTRADER_ACCOUNT_ID (needs only client id/secret/token): python -m kurumi.ctrader accounts
"""
import json
import os
import sys
import time
import uuid

from websockets.sync.client import connect


ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")


def load_env(path=ENV_FILE):
    """KEY=VALUE lines from the repo's .env (gitignored) into os.environ. Variables already set win. # starts a comment."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:  # -sig: Notepad may add a BOM
        for line in f:
            k, sep, v = line.strip().partition("=")
            if sep and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()

HOSTS = {False: "wss://demo.ctraderapi.com:5036", True: "wss://live.ctraderapi.com:5036"}
PRICE = 100_000  # prices and relative SL/TP are in 1/100000 of a price unit
PERIODS = {"M15": (7, 15), "H1": (9, 60), "H4": (10, 240), "D1": (12, 1440)}  # name: (enum, minutes)
HEARTBEAT, ERROR_RES, OA_ERROR_RES, ORDER_ERROR_EVENT, EXECUTION_EVENT = 51, 50, 2142, 2132, 2126
FILLED, REJECTED = 3, 7
REFRESH_TOKEN_REQ = 2173
REFRESH_BEFORE = 7 * 86400  # refresh when less than this many seconds remain


def order_req(account, symbol_id, side, units, sl_dist, tp_dist, digits, step_volume, min_volume):
    """MARKET order payload. cTrader rejects absolute SL/TP on MARKET orders, so both are distances
    from the fill price. SL is mandatory. Volume is in 1/100 units, floored to the symbol's step."""
    if not sl_dist or sl_dist <= 0:
        raise ValueError("refusing to build an order without a stop-loss")
    volume = units * 100 // step_volume * step_volume
    if volume < min_volume:
        raise ValueError(f"volume {volume} below symbol minimum {min_volume}")
    grain = 10 ** (5 - digits)  # distances must sit on the symbol's price grid
    rel = lambda d: max(grain, round(d * PRICE / grain) * grain)
    p = {"ctidTraderAccountId": account, "symbolId": symbol_id, "orderType": 1,
         "tradeSide": 1 if side == "buy" else 2, "volume": volume, "relativeStopLoss": rel(sl_dist)}
    if tp_dist:
        p["relativeTakeProfit"] = rel(tp_dist)
    return p


class CTrader:
    def __init__(self, live=None):
        e = os.environ
        missing = [k for k in ("CTRADER_CLIENT_ID", "CTRADER_CLIENT_SECRET") if not e.get(k)]
        if missing:
            raise RuntimeError(f"{', '.join(missing)} not set. Put them in {ENV_FILE} "
                               f"({'found' if os.path.exists(ENV_FILE) else 'NOT found'}; check it isn't saved as .env.txt)")
        self.client_id, self.secret = e["CTRADER_CLIENT_ID"], e["CTRADER_CLIENT_SECRET"]
        self.account = int(e.get("CTRADER_ACCOUNT_ID") or 0)
        self.token_file = e.get("CTRADER_TOKEN_FILE", "ctrader_token.json")
        self.force_refresh = False
        self.host = HOSTS[e.get("CTRADER_LIVE") == "1" if live is None else live]

    # ponytail: one short connection per cycle, no heartbeat loop. Add heartbeats if a session ever lasts > ~10 s idle.
    def __enter__(self):
        self.ws = connect(self.host, open_timeout=15)
        self._call(2100, {"clientId": self.client_id, "clientSecret": self.secret})
        self.token = self._fresh_token()
        if self.account:
            self._call(2102, {"ctidTraderAccountId": self.account, "accessToken": self.token})
        self._symbols = None
        return self

    def __exit__(self, *a):
        self.ws.close()

    # ponytail: one process at a time. Two processes refreshing at once would invalidate each other's token; add a file lock if that ever happens.
    def _fresh_token(self):
        """Access token from the token file, refreshed first if it expires within REFRESH_BEFORE.
        Refreshing replaces BOTH tokens and invalidates the old ones, so the new pair is saved before use."""
        try:
            with open(self.token_file) as f:
                t = json.load(f)
        except FileNotFoundError:
            t = {"refreshToken": os.environ["CTRADER_REFRESH_TOKEN"], "expiresAt": 0}
        if not self.force_refresh and t["expiresAt"] - time.time() > REFRESH_BEFORE:
            return t["accessToken"]
        try:
            r = self._call(REFRESH_TOKEN_REQ, {"refreshToken": t["refreshToken"]})
        except RuntimeError as e:
            if "ACCESS_TOKEN_INVALID" in str(e):
                raise RuntimeError(f"refresh token rejected (already used, or revoked). Every refresh replaces it, so an old copy "
                                   f"never works again. Fix: get a new token pair from the Playground, delete {self.token_file}, "
                                   f"set CTRADER_REFRESH_TOKEN to the new refresh token, run: python -m kurumi.ctrader refresh") from e
            raise
        t = {"accessToken": r["accessToken"], "refreshToken": r["refreshToken"], "expiresAt": int(time.time()) + r["expiresIn"]}
        tmp = self.token_file + ".tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:  # owner-only on Linux
            json.dump(t, f)
        os.replace(tmp, self.token_file)  # atomic: never a half-written token file
        return t["accessToken"]

    def _send(self, ptype, payload):
        mid = uuid.uuid4().hex[:12]
        self.ws.send(json.dumps({"clientMsgId": mid, "payloadType": ptype, "payload": payload}))
        return mid

    def _recv(self, timeout=15):
        m = json.loads(self.ws.recv(timeout=timeout))
        if m["payloadType"] in (ERROR_RES, OA_ERROR_RES):
            raise RuntimeError(f"cTrader error: {m.get('payload')}")
        return m

    def _call(self, ptype, payload):
        """Send a request and return the payload of the reply carrying the same clientMsgId."""
        mid = self._send(ptype, payload)
        while True:
            m = self._recv()
            if m.get("clientMsgId") == mid:
                return m.get("payload", {})

    def accounts(self):
        """Accounts this token can reach: ctidTraderAccountId (what the API wants), login (what the UI shows), live?, broker."""
        r = self._call(2149, {"accessToken": self.token})
        return [{"ctidTraderAccountId": a["ctidTraderAccountId"], "login": a.get("traderLogin"),
                 "live": a.get("isLive", False), "broker": a.get("brokerTitleShort")} for a in r.get("ctidTraderAccount", [])]

    def _acc(self, **kw):
        if not self.account:
            raise RuntimeError("CTRADER_ACCOUNT_ID is not set. Find it with: python -m kurumi.ctrader accounts")
        return {"ctidTraderAccountId": self.account, **kw}

    def trader(self):
        """balance (float), currency, leverage, broker, isLimitedRisk."""
        t = self._call(2121, self._acc())["trader"]
        assets = {a["assetId"]: a["name"] for a in self._call(2112, self._acc())["asset"]}
        return {"balance": t["balance"] / 10 ** t.get("moneyDigits", 2), "currency": assets.get(t["depositAssetId"]),
                "leverage": t.get("leverageInCents", 0) / 100, "broker": t.get("brokerName"),
                "limited_risk": t.get("isLimitedRisk", False)}

    def equity(self):
        bal = self.trader()["balance"]
        r = self._call(2187, self._acc())
        pnl = sum(p["netUnrealizedPnL"] for p in r.get("positionUnrealizedPnL", []))
        return bal + pnl / 10 ** r["moneyDigits"]

    def symbol_id(self, name):
        """name like 'EURUSD' or 'EUR/USD'."""
        if self._symbols is None:
            self._symbols = {s["symbolName"].replace("/", "").upper(): s["symbolId"]
                             for s in self._call(2114, self._acc())["symbol"] if "symbolName" in s}
        return self._symbols[name.replace("/", "").replace("_", "").upper()]

    def symbol(self, name):
        return self._call(2116, self._acc(symbolId=[self.symbol_id(name)]))["symbol"][0]

    def candles(self, name, period="H1", count=200):
        """Last `count` completed bars, oldest first: dicts with time (bar open, unix s), o, h, l, c, volume."""
        now = int(time.time())
        return self.history(name, period, now - (count + 5) * PERIODS[period][1] * 60, now)[-count:]

    def history(self, name, period, start, end, chunk=1000):
        """Completed bars between unix seconds start..end, oldest first. Pages in windows of `chunk` bars;
        halves the window whenever the server says hasMore (its per-response cap isn't documented)."""
        enum, minutes = PERIODS[period]
        sid, step, now, bars, t = self.symbol_id(name), minutes * 60, time.time(), {}, start
        while t < end:
            e = min(end, t + chunk * step)
            r = self._call(2137, self._acc(symbolId=sid, period=enum, fromTimestamp=t * 1000, toTimestamp=e * 1000))
            if r.get("hasMore") and chunk > 1:
                chunk //= 2
                continue
            for b in r.get("trendbar", []):
                low, bt = b["low"], b["utcTimestampInMinutes"] * 60
                if bt + step <= now:  # skip the bar still forming
                    bars[bt] = {"time": bt, "volume": b["volume"], "l": low / PRICE, "o": (low + b.get("deltaOpen", 0)) / PRICE,
                                "h": (low + b.get("deltaHigh", 0)) / PRICE, "c": (low + b.get("deltaClose", 0)) / PRICE}
            t = e
            time.sleep(0.3)  # ponytail: fixed pacing, well under any sane rate limit; Pepperstone may restrict "unreasonable" traffic
        return [bars[k] for k in sorted(bars)]

    def price(self, name, timeout=10):
        """Current bid/ask from the first spot event carrying both."""
        sid = self.symbol_id(name)
        self._call(2127, self._acc(symbolId=[sid]))
        bid = ask = None
        end = time.time() + timeout
        while time.time() < end and not (bid and ask):
            m = self._recv(timeout=timeout)
            p = m.get("payload", {})
            if m["payloadType"] == 2131 and p.get("symbolId") == sid:
                bid, ask = p.get("bid", bid), p.get("ask", ask)
        if not (bid and ask):
            raise TimeoutError(f"no full quote for {name}")
        return {"bid": bid / PRICE, "ask": ask / PRICE}

    def positions(self):
        return self._call(2124, self._acc()).get("position", [])

    def market_order(self, name, side, units, sl_dist, tp_dist=None):
        """Place, then wait for FILLED. Returns the execution event payload; raises on reject or error."""
        s = self.symbol(name)
        req = order_req(self.account, s["symbolId"], side, units, sl_dist, tp_dist,
                        s["digits"], s.get("stepVolume", 100), s.get("minVolume", 100))
        self._send(2106, req)
        end = time.time() + 30
        while time.time() < end:
            m = self._recv(timeout=30)
            p = m.get("payload", {})
            if m["payloadType"] == ORDER_ERROR_EVENT:
                raise RuntimeError(f"order error: {p}")
            if m["payloadType"] == EXECUTION_EVENT:
                if p.get("executionType") == REJECTED:
                    raise RuntimeError(f"order rejected: {p.get('errorCode')}")
                if p.get("executionType") == FILLED:
                    return p
        raise TimeoutError("no fill confirmation in 30 s; check positions() before retrying")


if __name__ == "__main__":
    if sys.argv[1:] == ["accounts"]:
        os.environ.pop("CTRADER_ACCOUNT_ID", None)
        with CTrader() as c:
            for a in c.accounts():
                print(a)
        sys.exit()
    if sys.argv[1:] == ["refresh"]:
        os.environ.pop("CTRADER_ACCOUNT_ID", None)
        c = CTrader()
        c.force_refresh = True
        with c:
            with open(c.token_file) as f:
                print("token refreshed, expires", time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(json.load(f)["expiresAt"])))
        sys.exit()
    if sys.argv[1:] == ["ticks"]:  # raw EURUSD spot events for 10 s, to check bid/ask handling
        with CTrader() as c:
            c._call(2127, c._acc(symbolId=[c.symbol_id("EURUSD")]))
            end = time.time() + 10
            while time.time() < end:
                m = c._recv(timeout=15)
                if m["payloadType"] == 2131:
                    print({k: v for k, v in m["payload"].items() if k in ("bid", "ask", "timestamp")})
        sys.exit()
    with CTrader() as c:
        print("trader", c.trader())
        print("equity", c.equity())
        s = c.symbol("EURUSD")
        print("EURUSD", {k: s.get(k) for k in ("symbolId", "digits", "pipPosition", "minVolume", "stepVolume", "lotSize")})
        print("price", c.price("EURUSD"))
        for b in c.candles("EURUSD", "H1", 3):
            print(b)
        print("open positions", len(c.positions()))
