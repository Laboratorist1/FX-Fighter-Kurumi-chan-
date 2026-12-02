# FX Fighter Kurumi-chan — Plan

> **Status (2026-12-02): strategy search ended.** 9 pre-registered strategy families on 7 majors over 10 years failed the gate,
> then the literature-backed dollar carry (trial 10) failed on 48 years of history, which by its pre-registered rule ends the search. Phases 0–2 are working infrastructure: approval bridge (Phase 0), cTrader client
> with token refresh and risk engine (Phase 1), bias-checked backtester and history/rates download (Phase 2). Phase 3 not started.
> To resume: add a new strategy idea as a trial-log row *before* running it, then `python -m kurumi.backtest <name>`.

Human-in-the-loop FX bot. The VPS does all the work; Claude only carries proposals
to the human and decisions back.

## Decisions so far

| Topic | Decision |
|---|---|
| Broker | **Pepperstone Markets Ltd (SCB, Bahamas), cTrader demo account.** Open API app created (status: Submitted, credentials issued). OANDA dropped: no v20 for Costa Rica residents |
| Human approves | Every trade **entry**. Exits (SL/TP) are automatic, held at OANDA |
| Approval UI | Private Claude Artifact page (Approve / Reject + size scale) |
| Proposal expiry | At the close of the next candle of its timeframe |
| Market | Major pairs, H1–H4 |
| Risk | Global **risk dial** (presets) + **per-proposal size scale** at approval |
| Hard caps (always on) | Max risk/trade %, daily loss limit, max open positions, mandatory SL |
| Strategies | Pluggable, several. Backtest gate → demo forward test → small live |
| Runtime | Always-on VPS runs everything. Claude routine is a thin bridge |

## Architecture

```
            ┌───────────────────────── VPS (always on) ─────────────────────────┐
 OANDA ◄──► │ data feed → strategies → risk engine → proposals ── executor     │
            │                                   ▲          │          ▲        │
            │                         SQLite (state, trades, stats)    │        │
            │              small HTTPS API: GET /proposals, POST /decisions,    │
            │                           GET/PUT /dial, GET /status             │
            └───────────────┬──────────────────────────────────────┬───────────┘
        new proposal → POST │ routine /fire                        │ decisions
                            ▼                                      │
                ┌──── Claude routine (bridge) ────┐                │
                │ pulls VPS API, writes page db,  │────────────────┘
                │ pushes decisions back to VPS    │
                └───────────────┬─────────────────┘
                                │ ArtifactData read/write
                                ▼
                ┌──── Artifact page (you) ─────────┐
                │ proposals, Approve/Reject,        │
                │ size scale, risk dial, status     │
                │ Approve → fire_trigger (connector)│
                └───────────────────────────────────┘
```

Event flow:
1. Candle closes → VPS strategies run → risk engine sizes the trade → proposal stored
   with an expiry, and the VPS calls the routine's API `/fire` endpoint.
2. The routine fetches `/proposals` from the VPS and writes them into the page's db.
3. You click Approve (with a size scale) or Reject. The page writes the decision to the db and
   calls `fire_trigger` through the "Claude Code Remote" connector.
4. The routine reads the decisions and POSTs them to the VPS `/decisions` endpoint.
5. The VPS **re-validates** each approval (not expired, price hasn't drifted past its
   threshold, caps still OK, dial re-applied) and places the order with SL/TP attached.
6. The hourly schedule on the same routine is a safety-net sync if a fire was missed.

### Trust boundaries
- The VPS is the only authority. It enforces every cap no matter what a decision says,
  and treats page and db data as untrusted input.
- VPS API: HTTPS + bearer token, stored as a routine **network secret**. The routine
  environment needs a custom allowlist entry for the VPS host.
- OANDA token lives only on the VPS.
- Page db rules: only the owner can write decisions and the dial.
- Fire `text` is ignored. The routine always pulls the real data from the VPS API.

## Components (VPS, Python)

1. `oanda.py` — candles, pricing, account, orders (practice/live by config).
2. `strategies/` — each strategy is a function `(candles) -> signal | None`
   (side, entry, SL, TP, reason). A list in config picks which ones run, on which pairs and timeframes.
3. `risk.py` — position size from dial % and SL distance, daily loss stop,
   max-positions check, refuses anything without an SL. Self-test included.
4. `backtest.py` — replays OANDA history through the same strategy and risk code,
   including spread. Outputs per-strategy stats.
5. `bot.py` — main loop on candle close, the proposal store, the executor, and the HTTP API.
6. SQLite — proposals, decisions, trades, per-strategy P&L.
7. systemd service plus a daily heartbeat in `/status`.

## Bridge (Claude side)
- One routine: prompt = "sync proposals/decisions between VPS API and artifact db".
  Triggers: API (fired by the VPS), connector fire (from the page), and hourly.
- One Artifact page with `db` + `user` + `mcp` (Claude Code Remote: `fire_trigger`) capabilities.

## Phases
0. **Prove the bridge** (riskiest, unverified): page button → `fire_trigger` → routine
   run → round-trip to a stub VPS endpoint → result back in the page db. Measure the latency
   and usage cost of one run.
1. OANDA client + risk engine + self-tests (practice account).
2. Backtester + baseline strategies + session parameter.
   2b. High-impact news study.
3. Live loop on demo: proposals → approvals → orders. Paper-trade for N weeks.
4. Go-live review against the criteria → small live allocation.

## Unverified / risks
- Calling `fire_trigger` from an Artifact page via the Claude Code Remote connector is documented
  but untested. Phase 0 settles it. Fallback: hourly sync only, which is too slow for H1 expiry.
- Routines are a **research preview**. Limits and behavior may change. Runs can start late,
  and a green status ≠ task succeeded.
- Every routine run uses Claude subscription usage. Cost per run is unmeasured (Phase 0).
- If the bridge is down, no new trades are placed. Open trades keep their broker-side SL/TP (fail-safe).

## Settled
- **Host:** Hetzner VPS. API on a subdomain of the owner's domain, with TLS via Caddy
  (automatic Let's Encrypt).
- **Language:** Python.

## Proposed (confirm or change)

### Risk dial
The dial is set from the page. The hard ceilings live in VPS config, and the page cannot change them.

| Level | Risk / trade | Daily loss stop | Max open |
|---|---|---|---|
| 0 Paused | — | — | 0 |
| 1 | 0.25% | 0.75% | 2 |
| 2 | 0.5% | 1.5% | 3 |
| 3 | 1% | 3% | 3 |
| 4 | 1.5% | 4.5% | 4 |
| **Hard ceiling** | 2% | 5% | 5 |

- Per-proposal size scale at approval: 0.25×, 0.5×, 0.75× or 1×. It can only scale **down**.
- Demo starts at level 2.

### Stale approval (price drift)
When an approval arrives, the VPS takes the current price and:
- rejects if `|price − entry| > 0.25 × |entry − SL|` (a quarter of the stop distance);
- rejects if the spread is more than 2× that pair's typical spread;
- otherwise keeps the SL level fixed and **re-sizes** from the actual entry.

### Backtest gate (profit factor)
Profit factor alone is noisy on small samples, so it comes with guards:
- PF ≥ 1.3 net of spread on in-sample data, **and** PF ≥ 1.2 on held-out (out-of-sample) data;
- at least 100 trades;
- max drawdown is reported, but it isn't a gate.

### Demo → live
- Demo PF ≥ 1.2 net of costs over at least 30 trades or 6 weeks, whichever comes later.
- Minimum live allocation: spread scales with position size, so the fixed monthly costs
  (VPS, domain) are what need covering. Live capital ≥ (fixed costs ÷ demo net monthly return)
  × 3 safety margin. This is computed from the real demo results, not guessed up front.

### Trading hours
The session (Asia / London / NY / London–NY overlap) is a **backtested parameter per strategy
and pair**. It's chosen on in-sample data and confirmed out-of-sample, so it isn't overfitted.

### High-impact news — dedicated research phase (2b)
- Needs a historical economic-calendar source. Whether OANDA offers one is **unverified**.
  Otherwise a third-party feed (free scraping has ToS issues; paid APIs cost money).
- Study: per pair, spread, volatility and returns around high-impact events. Each strategy's PF with vs.
  without blackout windows (±15 / 30 / 60 min).
- Until the study is done, demo runs without a news filter but **tags** every trade near
  an event, so the demo data feeds the study.

### First strategies (blank slate → simple, testable baselines)
1. Trend: EMA 20/50 crossover, ATR-based SL, 2R TP (H4).
2. Breakout: Donchian 20-bar channel break, opposite-channel or ATR SL (H1/H4).
3. Mean reversion: RSI(14) extremes inside Bollinger bands, ranging filter (H1).

These are baselines. Most won't pass the gate. That's the gate doing its job.

## Still open
- The news calendar data source, and whether paying for one is OK.
- Confirm or change the proposed numbers above.

## Phase 0 results (2026-10-13)
- Page: https://claude.ai/artifact/SEeDvZWLAjWrS9NoCLPY5C · routine `trig_01DTWFuUYztsBGy6Q79qbBkT` (fire-only, no schedule).
- **Verified:** fire → fresh routine session → ArtifactData read + write → ack visible on the page.
  Fire 13:47:16Z → session up 13:47:22Z → ack written 13:47:53Z, about **37 s** end to end. No approval prompt stalled the run.
- **Cost of one run:** ~45k tokens, reported as `cost_usd` 0.11 (an API-equivalent figure; on a subscription it draws plan usage).
  An hourly safety sync would be about 520 runs/month, roughly $57 equivalent. **Make the bridge event-driven only**
  (VPS fires on a new proposal, the page fires on approval), with at most a sync every few hours, or none.
- **Verified (owner click):** page button → `fire_trigger` via the Claude Code Remote connector → ack in about 25 s.

## Phase 1 status
- `kurumi/risk.py`: dial, ceilings, sizing, all reject rules. `kurumi/oanda.py`: stdlib v20 client, SL-mandatory order builder.
- Offline self-test passes (`python3 -m kurumi.test_risk`).
- **Not yet run against OANDA.** This container can't reach it. The VPS smoke test still has to confirm the response shapes,
  especially `homeConversions[].accountLoss` for sizing pairs whose quote currency differs from the account currency.

## Broker issue (2026-10-13)
- Owner resides in Costa Rica. The OANDA division is set by residence, not server location. Costa Rica appears either unsupported
  or under OANDA Global Markets (BVI), and OANDA's docs exclude Global Markets from v20 API access. The $450/mo figure on Capterra
  is OANDA's Exchange Rates data product, not the trading API.
- TradersUnion "Costa Rica" list (affiliate page): IUX, Exness, Pepperstone, XM, GTCFX, Valetax all say they accept residents. The page
  has nothing on APIs. All are MetaTrader brokers. The MT5 Python package is Windows-only, so it needs Wine or a Windows VPS. Avoid.
- Lead candidate: **Pepperstone + cTrader Open API**, which works on Linux. To verify: Costa Rica onboarding (probably the SCB Bahamas entity),
  and that this account can use the cTrader Open API.
- Only `kurumi/oanda.py` changes. The risk engine, page and bridge are broker-agnostic.

## Pepperstone Markets Ltd (SCB, Bahamas) terms: what affects the bot
Read 2026-10-13: Client T&Cs, Risk Disclosure, Order Execution Policy (also copy-trading, privacy, cookie, conflicts, complaints; nothing relevant in those).
- **Eligibility:** products are not for residents of Australia, UK, EU, US, or anywhere it would be unlawful (T&Cs, "Important").
  Costa Rica isn't named. Checking local law is the client's responsibility. Residence is what counts, not the server's location.
- **Automated trading is allowed at their discretion** (Risk Disclosure 12.4–12.5). They can restrict the account or change its password if
  "activity or server messages" are unreasonable. → The bot stays low-frequency: act on candle close, no tight polling loops.
- **Prohibited:** latency abuse, arbitrage, price/time manipulation, and strategies with "no downside market risk" (T&Cs 8.2(h), 12(m)).
  → Only directional strategies with real stop-losses. No cross-account hedging.
- **Stop-losses aren't guaranteed.** Slippage and gaps happen, mostly around news (Risk Disclosure 6.7, 7.1, 10.1). → Backtests must include
  SL slippage. Real loss can exceed the dial %. Feeds the news study.
- **Pepperstone is the counterparty** (principal, central risk book; Order Execution Policy 4.3, 6.1). Market orders may fill as a VWAP of several prices.
- **Their records prevail** (T&Cs 2.18), and they can void or adjust trades on pricing errors (2.21). → Each cycle the bot reconciles positions and
  equity from the broker and never trusts its own copy.
- **Rollover 16:59–17:01 NY**: trading disabled for 2–5 min, spreads widen (Risk Disclosure 6.9). Hours Sun 17:01 to Fri 16:55 NY (T&Cs 1.37).
  → **Implemented:** `risk.in_rollover` blocks 16:50–17:15 NY daily and the weekend.
- **Retail stop-out at 50% margin level**, and retail clients get negative balance protection (Risk Disclosure 5.3, 5.5).
- **Order types:** market, limit and stop-loss (T&Cs 2.12). Our market + SL/TP fits.
- **Not covered by any of these documents:** whether the cTrader Open API is available on this account. That's still open.

## cTrader client (2026-10-15)
- `kurumi/ctrader.py` replaces `kurumi/oanda.py`. JSON over WebSocket, `wss://demo|live.ctraderapi.com:5036`. Message ids and fields are
  taken from the official `spotware/openapi-proto-messages`, not from memory.
- From the proto: **MARKET orders don't accept absolute SL/TP**, only `relativeStopLoss`/`relativeTakeProfit` (distance from the fill, in
  1/100000 of a price unit). So the executor sends SL as a distance and sizes from that same distance. Risk at the stop matches the dial
  whatever the fill, apart from slippage at the stop itself. Volume is in 1/100 units, floored to the symbol's `stepVolume`.
- One short connection per cycle (auth → work → close). No long-lived socket or heartbeat loop needed at H1–H4.
- **Not yet run against the server.** This container can't reach it. The VPS smoke test confirms the JSON envelope and field shapes.
- ~~Open: access-token refresh~~ **Done (2026-12-01):** every connection refreshes via `ProtoOARefreshTokenReq` (2173) when < 7 days
  remain, saving the new pair to `ctrader_token.json` (atomic write, owner-only on Linux). A refresh invalidates the old tokens,
  so only one process may use the file at a time. The bot must connect at least weekly, or a systemd timer runs `refresh`. Redirect URI to add once
  the app is approved. Then a one-time OAuth step to get the token.

## Phase 1 smoke test (2026-12-01, owner's Windows PC, demo)
- OAuth token obtained via the app's Playground (scope `accounts`, read-only). Expires in about 30 days; refresh still to build.
- `python -m kurumi.ctrader` passed end to end: app + account auth, trader (50,000 USD, 1:200, pepperstone), equity,
  EURUSD spec (`minVolume`/`stepVolume` 100000 = 0.01 lot, `lotSize` 10000000 = 1 lot), 3 completed H1 bars (forming bar excluded), positions.
  Field shapes match the code. `order_req` volume assumptions confirmed.
- **Resolved:** bid == ask is real. `ticks` shows the server itself sends equal bid/ask most of the time, ask sometimes +1 point
  (0.1 pip), and some partial (ask-only) events, which `price()` handles. The demo account prices with raw spreads.
  → Typical spread needs a floor (e.g. 0.2 pip) or the 2× spread rule rejects everything. → Raw-spread accounts usually charge
  commission per lot: **unverified for this account**. Backtests must include it once confirmed (check the symbol data / account terms).
- Windows needs `tzdata` for `zoneinfo` (added to requirements, Windows only).
- **EURUSD trading costs** (`ProtoOASymbol`, decoded with spotware `OpenApiModelMessages.proto`):
  - Commission: `commissionType` 2 = USD_PER_LOT, `preciseTradingCommissionRate` 300000000 / 10^8 = **$3 per lot**
    (= 0.3 pip on EURUSD). Per side or round turn is **unverified**: the proto gives each deal its own `commission` field, which
    suggests per side. Backtests assume **$3 each side ($6 round turn, 0.6 pip)** until a demo trade's deals confirm it.
  - Swap: `swapCalculationType` 0 = pips/day: long −0.71, short +0.14; tripled Wednesday (`swapRollover3Days` 3); charged 22:00 UTC (`swapTime` 1320).
  - Trading schedule (NY time): Sun 17:01 → Fri 16:55, daily break 16:59–17:01. Matches `risk.in_rollover`'s margins.
  - The `holiday` list only has 2025 dates. Don't rely on it for future closures.
  - Costs differ per symbol: read them from `symbol()` per pair rather than hard-coding.
- **Token refresh verified on the real server** (2026-12-01): `refresh` returned a new pair, expiry 2027-01-01 07:07 UTC (~30 days),
  and the smoke test then ran on the saved token.

**Phase 1: done.** Carried into later phases:
- Before Phase 3: a new Playground token with scope **trading** (the current one is `accounts`, read-only), then `refresh` to bootstrap it.
- First demo trade: confirm whether the $3/lot commission is per side or round turn (deal `commission` fields).
- Typical-spread floor for the 2× spread rule (spreads seen: 0.0–0.2 pip on EURUSD).

## Phase 2 status (2026-12-01)
- `kurumi/strategies.py`: `ema_cross` (H4), `donchian` (H1, H4), `rsi_bb` (H1). Parameters chosen as standard defaults, **not tuned**:
  EMA 20/50, SL 2×ATR(14), TP 2R · Donchian 20, SL 2×ATR, TP 2R (ATR stop instead of the opposite channel, which is often far wider) ·
  RSI(14) < 30 / > 70 outside Bollinger(20, 2), SL 1.5×ATR, TP the middle band; "ranging" = EMA50 moved < 0.5 ATR over 10 bars.
- `kurumi/backtest.py`: history paged from cTrader (`hasMore` → halve the window), cached in `data/`. Fills modelled like the executor
  (next-bar open, buy at ask, SL/TP as distances from the fill), same-bar SL+TP counts as SL, gaps fill at the open, plus SL slippage,
  commission (both sides), swap (from the symbol, Wed ×3). Signals inside `risk.in_rollover` are skipped.
- Session = best in-sample PF among all/asia/london/ny/overlap (UTC hours, DST ignored), then checked out-of-sample (last 30% of bars).
- Gate as proposed: PF ≥ 1.3 in-sample, ≥ 1.2 out-of-sample. **Interpretation to confirm:** "≥ 100 trades" is applied to the in-sample part.
- **Assumptions to confirm or measure:** spread 0.5 pip on every major, SL slippage 0.5 pip, trendbars are bid prices.
  Only USD pairs (no crosses: those need a conversion rate).
- Offline self-test passes (`python -m kurumi.test_backtest`). **Not yet run on real history.**
- Not started: 2b news study.

## Phase 2 first real run (2026-12-01, owner's PC)
- History: cTrader served the full 5 years asked for (from 2021-12-02): ~31,090 H1 and ~7,776 H4 bars per major. More may exist.
- **All 28 strategy/pair/timeframe combinations fail the gate.**
  - `donchian` and `rsi_bb`: in-sample PF 0.79–1.20, mostly 0.9–1.1 → no edge after costs.
  - Session picked in-sample usually does worse out-of-sample: the selection fits noise, as the OOS check intends to catch.
  - A few OOS PFs look good (rsi_bb USDJPY 1.55, donchian AUDUSD H4 1.39) on < 70 trades with failing in-sample: chance.
  - `ema_cross` H4: < 100 in-sample trades on every pair (crossovers too rare in 3.5 years). Untested rather than failed.
- Not yet done: zero-cost sanity run of the backtester (no-edge strategies should land near PF 1.0 without costs).

## Phase 2: backtester sanity check + second strategy batch (2026-12-01)
- **Backtester fairness verified offline:** on driftless random walks with zero costs, random entries and every strategy average ~0 R
  (|z| < 2: random entries −0.013R, donchian −0.001R, trend_pullback +0.019R, rsi_bb +0.066R at z 1.9). Now part of the self-test.
  Lesson: synthetic bars with fixed wicks around open/close are not a fair walk and bias results by several % of R.
  Test bars must be built from sub-steps.
- `--no-costs` option added: run it on the real data too. Real-data PFs near 1.0 without costs confirm "no edge" rather than "costs too high".
- History: try `fetch 10` so `ema_cross` H4 gets enough in-sample trades.

### Trial log (every strategy/variant ever run against real data; each one spends some of the history's evidence)
| # | Date | Strategy | Variant | Result |
|---|---|---|---|---|
| 1 | 2026-12-01 | ema_cross H4 | 20/50, 2 ATR, 2R | < 100 in-sample trades (5 y); 10 y: fail, PF 0.69–1.21 |
| 2 | 2026-12-01 | donchian H1/H4 | 20 bars, 2 ATR, 2R | fail, PF 0.79–1.20 (5 y); 10 y: 0.90–1.27 |
| 3 | 2026-12-01 | rsi_bb H1 | RSI 30/70, BB 20/2, 1.5 ATR, mid-band TP | fail, PF 0.84–1.12 (5 y); 10 y: 0.73–1.06 |
| 4 | 2026-12-01 | trend_pullback H1/H4 | EMA50/200 trend, RSI back through 40/60, 2 ATR, 2R | fail, PF 0.93–1.26 in-sample |
| 5 | 2026-12-01 | london_breakout H1 | Asian range 00–07 UTC, first London close beyond it, SL other side, 2R, skip range > 3 ATR | fail, PF 0.82–1.08 in-sample |
| 6 | 2026-12-01 | tsmom_12m D1 | long/short by sign of 252-day return, hold 21 bars, exit at close, SL 3×ATR(20), no TP; gate pooled over 7 pairs | fail: PF 0.93 / 0.82 (no costs 1.02 / 0.90), 600 / 291 trades |
| 7 | 2026-12-01 | tsmom_3m D1 | same, 63-day return | fail: PF 0.82 / 0.92 (no costs 0.92 / 1.01), 663 / 285 trades |
| 8 | 2026-12-01 | carry D1 | hold the higher-yielding currency when the OECD short-rate gap (2-month lag) is ≥ 0.5 pts; hold 21, exit at close, SL 3×ATR(20), no TP; pooled | fail: PF 1.06 / 1.28 (no broker costs 1.17 / 1.42), 417 / 178 trades |
| 9 | 2026-12-01 | carry_trend D1 | same, only when the 63-day return agrees | fail: PF 1.02 / 1.30 (no broker costs 1.15 / 1.47), 258 / 110 trades |
| 10 | 2026-12-01/02 | dollar_carry, monthly, 1978–2026 | basket of 7 currencies vs USD, direction by the sign of the average rate gap; full spec in "Trial 10 registration" | **fail**: PF 1.43 / **0.91**, t **1.96** (no broker costs: 1.62 / 1.03, t 3.12), 408 / 175 months |
Rule: parameters are fixed before a run. No re-running a variant with tweaked numbers without adding a row.

## Phase 2 10-year run (2026-12-01, owner's PC)
- **With costs: 49 of 49 strategy/pair/timeframe combinations fail.** In-sample PF 0.69–1.27.
- **Without costs (sanity): PFs cluster around 1.0 (0.73–1.37).** So these rules have no edge even before costs; costs only push
  them below 1. One combination passes without costs (trend_pullback NZDUSD H4: 1.31 / 1.34 on 106 / 50 trades). With 49
  combinations × 5 sessions searched, about one chance pass is expected. With costs it fails (1.26 / 1.28).
- Conclusion: five standard indicator families on 7 majors at H1–H4 show no edge over 10 years. The backtester is verified fair
  offline, so this is the market, not the tool. Tweaking these same families further would be data mining.

## Option 1: longer-horizon batch (decided 2026-12-01)
- Owner chose to test longer-horizon ideas after all H1–H4 baselines failed. This **departs from the H1–H4 market decision** for this test.
- Batch: time-series momentum (rows 6–7 of the trial log), fixed before seeing data. D1 bars, gate pooled across 7 pairs
  (≈ 85 in-sample trades per pair is too few on its own).
- Backtest changes: `hold` (time exit at the close), pooled gate, `fetch <years> <TF>`, and no rollover filter on D1 because D1 bars
  close inside it. **If D1 goes live, the executor must delay entries until after 17:15 NY.**
- **Carry not tested yet.** It needs historical interest rates (cTrader only gives today's swap). Candidate: central-bank policy rates
  from FRED (unverified for coverage/terms). Same root issue: the backtest applies today's swap to all 10 years, a known error for
  multi-day holds.
- If neither momentum variant passes: recommendation is to stop the strategy search (option 3), keeping Phases 0–2 as working infrastructure.

## Option 1 result (2026-12-01)
- Both momentum variants fail. **Without costs PF ≈ 1.0** (0.90–1.02), so no edge even before costs, same as the H1–H4 batch.
  With-costs numbers are rough here (today's swap applied to 10 years), but they don't change the verdict.
- 7 pre-registered families tested in total, none with an edge on 7 majors over 10 years.
- Per the rule written before the run: **recommendation is to stop the strategy search** (owner to decide). Carry remains untested
  (needs historical rates data).

## Carry batch (decided 2026-12-01)
- Rates: OECD "immediate rates" per currency on FRED (`kurumi/rates.py`, `python -m kurumi.rates`), monthly, used with a 2-month lag,
  stale after 4 months → no trade. FRED is blocked from the Claude container. Series existence and freshness are checked by the fetch output.
- Swap model (all strategies, when rates are present): per night = rate gap × price / 365 (sign by side) + the broker markup implied by
  today's long/short asymmetry, `(swapLong + swapShort) / 2`. Replaces "today's swap for 10 years".
- Carry's edge in the model *is* this swap income, so **a pass depends on the swap model being right**. Demo must confirm real swap
  amounts before any live decision. `--no-costs` keeps the rate income and drops only broker costs (spread, commission, slip, markup).
- On synthetic random-walk prices with synthetic rates, carry_trend passes. That's expected (random prices plus earned interest), not a bug.
  The real-data question is whether exchange rates offset the interest gap.

## Carry result (2026-12-01)
- Rates coverage (FRED/OECD): USD, GBP, JPY, CHF, CAD, AUD to 2026-10. **EUR ends 2026-01, NZD ends 2024-12.** With the 2-month lag and
  4-month staleness rule, NZDUSD has no carry signals from ~mid-2025 and EURUSD from ~mid-2026, so part of the out-of-sample period is
  missing those pairs. A fresher source for NZD (RBNZ) and EUR (ECB) would be needed for any further carry work.
- **Both fail the pre-registered gate on the in-sample part** (1.06 and 1.02 with costs). Out-of-sample looks better (1.28 / 1.30),
  i.e. carry did better in ~2023–2026 than in ~2016–2023. Reading that as "carry works when rate gaps are large" is a hypothesis
  formed *after* seeing this data, so this history can't test it. The only clean test is new data: a demo forward test.
- Closest any strategy has come, but not a pass. 9 families tested in total.

## Decision (2026-12-01)
- Owner chose to **stop the strategy search** (option 1 of the carry review). No demo forward test, no live trading.
- Leftovers that cost nothing: the Phase 0 routine (fire-only, no schedule), the Phase 0 artifact page, the cTrader app and the demo account.
  The access token lapses on its own about 30 days after its last refresh. To resume after that, get a new Playground pair.

## Long-history data (step 1, 2026-12-01)
- Owner restarted the search with a literature-first plan: (1) long-history data, (2) register before running, (3) run once,
  (4) demo forward test only if it passes. Research behind it: see the conversation of 2026-12-01 (sources cited there).
- `kurumi/longhist.py`: Fed H.10 daily exchange rates from FRED (noon New York, one value per business day): all 7 pairs from
  1971 (EURUSD from 1999) to 2026-11-23. `kurumi/rates.py` now splices fallback series where the OECD call rate is missing:
  EUR uses Germany's rate after 2026-01 (identical to the euro-area series since 2015), NZD the 3-month interbank rate
  (~0.24 pts higher) before 1985 and after 2024-12, AUD the 3-month rate before 1990-08.
- Coverage with the 2-month lag and staleness rules: ≥ 5 of 7 currencies usable from 1978-03, 6 from 1985-09, all 7 from
  1999-01, no gaps after 1978-03, all 7 usable in 2026-11.
- Value (real exchange rates) is **not feasible from FRED**: the OECD price-index series are gone and the remaining ones are
  stale (Japan's ends 2021-06). So the planned carry/momentum/value combination is dropped; dollar carry is the only trial.
- Swap model check (EURUSD, broker swaps of 2026-12-01): the broker's implied rate gap −1.42 %/yr vs FRED −1.44 %/yr;
  markup 0.95 %/yr of position value. The other pairs come from `python -m kurumi.longhist check` on the owner's PC.

## Trial 10 registration: dollar carry (written before any strategy code or run)
**Hypothesis (literature):** Lustig, Roussanov & Verdelhan, "Countercyclical Currency Risk Premia" (JFE 2014): go long a basket
of foreign currencies against USD when the average foreign-minus-US short-rate gap of developed countries is positive, short it
when negative. Reported Sharpe ratio > 0.5 (0.56–0.66 across drafts). Trading each currency by the sign of its own gap gives
~0.3, ~0 after transaction costs (close to what trial 8 tested). Not verified in the paper's text: its sample period, basket
weights, rebalancing wording and cost treatment.

**Data:** H.10 prices (DEXUSEU, DEXUSUK, DEXUSAL, DEXUSNZ, DEXJPUS, DEXSZUS, DEXCAUS). Month-end = each pair's last
observation in the calendar month. Rates = `kurumi.rates` spliced series. The signal uses only values usable at the month-end
(dated the 1st + 62 days, stale after 120 days). Carry earned while holding uses the rate dated in the holding month (realised
P&L, not a signal input). Sample: first month-end with ≥ 5 of 7 foreign currencies usable (1978-03) to the last complete
month (2026-10).

**Basket at month-end M:** foreign currencies with a month-end price at M, usable rates for that currency and USD at M, and at
least 63 daily returns of history.

**Signal:** AFD = mean over the basket of (foreign rate − USD rate). AFD > 0: long every basket currency against USD
(buy XXXUSD, sell USDXXX). AFD < 0: the opposite. AFD = 0: flat. No threshold.

**Positions:** open at month-end M's price, close at month-end M+1's price. Closed and reopened every month, costs charged
every month. Equal risk per currency: stop distance = 3 × σ × entry, σ = standard deviation of the last 63 daily log returns × √21.
Result per position in R = P&L ÷ stop distance. The stop is checked at daily closes only: a close beyond it exits at that close
(minus slippage), flat in that currency until the next month-end.

**Costs (today's broker applied to all history):** spread 0.5 pip per round trip and stop slippage 0.5 pip (same assumptions as
trials 1–9); commission per pair from the account's symbol data, both sides; swap = realised rate gap (signed by position) minus
the broker's markup per pair from `kurumi.longhist check` (−(swapLong + swapShort)/2, as %/yr of position value), accrued over
calendar days held. A pair whose markup can't be read gets the largest of the others.

**Evaluation unit:** one basket-month = mean R of that month's positions.

**Pass = all of:**
1. Profit factor ≥ 1.3 on the first 70% of basket-months, ≥ 1.2 on the last 30%, ≥ 100 months in the first part.
2. t-statistic of the mean monthly basket R over the full sample ≥ 2.0.

**Reported, not criteria:** the same run without costs (to compare with the paper's > 0.5), Sharpe and profit factor by decade,
share of months long vs short the basket, max drawdown in R, per-pair results.

**Decision, fixed now:** pass → the next step is a demo forward test (Phase 3 build), no real money. Fail → the strategy search
ends for good.

**Known limits:** closes only (no intraday stop checks); today's costs applied to 1978–2026; 7 currencies vs the paper's wider
developed-country set; equal-risk weights (the paper's weighting unverified); OECD monthly averages with a 2-month lag vs the
paper's month-end forward rates; the last 30% (~2012–2026) overlaps the 2016–2026 window already seen in trials 1–9;
deviations from covered interest parity ignored beyond what the broker's swaps show.

**For live use only (not part of the test):** 7 positions at once exceed the plan's hard cap of 5 and all carry the same USD
exposure, so risk would have to be set per basket (e.g. dial % ÷ 7 per position). That's an owner decision for later.

## Trial 10 status (2026-12-01)
- Code written to the registration (`kurumi/longhist.py`: `dollar_carry`, `summarize`, `run`). Tested on synthetic data only:
  trade direction for XXXUSD and USDXXX pairs, the sign flip, stops at daily closes, cost arithmetic, the start rule and the
  incomplete-month rule, and fairness on random walks (mean ≈ 0 when the signal carries no information).
- **Not run on real data yet.** `run` refuses until the broker's markup and commission per pair are recorded
  (from `python -m kurumi.longhist check` on the owner's PC). Then it runs exactly once.

## Trial 10 inputs, recorded before the run (owner's PC check, 2026-12-01/02)
- Broker costs per pair (swap markup %/yr, commission $/lot/side): EURUSD 0.95, GBPUSD 0.70, AUDUSD 0.83, NZDUSD 0.84,
  USDJPY 1.48, USDCHF 1.36, USDCAD 0.79; commission $3 on all seven.
- Swap model: the broker's implied rate gap matches FRED within 0.15 pts for EUR, GBP, AUD and CAD, but differs by 0.5–0.7 pts
  for NZD (−1.31 vs −0.63), JPY (2.14 vs 2.65) and CHF (3.57 vs 4.21). Causes not verified: rate moves after FRED's latest month
  (2026-10), FRED's NZD fallback being a 3-month rate, or unequal markups on the long and short side. The registered markup
  (−(swapLong + swapShort)/2) is the average of the two sides' markups whatever the cause, so a one-sided strategy could pay up
  to ~0.3–0.7 %/yr more or less than modelled in those three pairs.
- H.10 vs cTrader D1 month-end returns, 119 months: correlation 0.94–0.97, mean difference 0.44–0.63 %/month. Explained by
  timing: shifting H.10's own month-end by one business day gives larger differences (0.91–0.95, 0.53–0.82 %). The test uses
  H.10 only, so its month-ends are consistent.

## Trial 10 result (single registered run, 2026-12-02): FAIL
| | first 70% (1978-03..2012-02) | last 30% (2012-03..2026-09) | full: mean R/month, t, Sharpe |
|---|---|---|---|
| with broker costs | PF 1.43 (gate ≥ 1.3 ✓) | PF **0.91** (gate ≥ 1.2 ✗) | +0.023, t **1.96** (gate ≥ 2 ✗), 0.28 |
| no broker costs (reported only) | PF 1.62 | PF 1.03 | +0.037, t 3.12, 0.45 |

- **The documented effect reproduces where the paper looked.** Without broker costs the Sharpe ratio is 0.97 (1978–79), 0.74
  (1980s), 0.74 (1990s), close to the paper's 0.56–0.66. That's also a check on the implementation.
- **It decayed.** 2000s 0.39, 2010s −0.10, 2020s 0.35 (no costs). Over the last 30% it's barely positive before costs (PF 1.03),
  and broker costs (~1 %/yr swap markup is most of it) turn it negative (PF 0.91).
- Long the basket in 52% of months. Every pair positive before costs; with costs EURUSD (from 1999) slightly negative.
- The out-of-sample failure isn't marginal: it fails even before costs. The t-statistic miss (1.96 vs 2.0) doesn't matter on its own.

**Decision (pre-registered): the strategy search ends.** 10 strategy families tested, none passes. What remains is working
infrastructure (Phases 0–2) and a backtesting setup that can judge future ideas honestly: register first, run once.

## Exploring other markets (started 2026-12-02)
- Owner asked whether Pepperstone offers the markets behind the multi-asset trend-following evidence (stock indices, bonds,
  commodities, currencies). Pepperstone's own pages advertise all four as CFDs: 20+ indices, ~40 commodities, six bond CFDs
  priced off futures (US 2/5/10/30-year, UK 10-year gilt, Bund/Buxl). One third-party review says no bonds. Not yet verified for
  this account (Bahamas entity, cTrader): availability, history depth, holding costs.
- Bond CFDs track the front-month future and roll quarterly with a swap charge at the roll, so their price history can jump at
  rolls. Any trend test needs that handled first.
- Step 1: `python -m kurumi.markets` (read-only) lists the account's asset classes and, for the non-FX ones, history start,
  holding cost per year, commission and a spread snapshot. No strategy is registered or tested yet.

## Market inventory results (owner's account, 2026-12-02)
- **All four asset classes exist on the account** (cTrader, Pepperstone Markets Ltd demo):
  - indices: 22 cash index CFDs, 11 dated forwards on indices, energies and metals, 3 index perpetuals
  - commodities: 13 cash commodity CFDs (softs, grains, base metals), 16 metals, 4 energies, 4 commodity perpetuals
  - bonds: 7 bond forwards, plus Treasury ETFs among 95 ETF CFDs (TLT, IEF, SHY, SHV)
  - currencies: 93 FX pairs and 3 currency indices
  - also ~1,400 single-stock CFDs and 38 cryptos.
- **History** (first monthly bar): US500 1994, 11 more indices 2014. Gold 1998, silver 2002. Cocoa, coffee and sugar 1995.
  Crude, Brent and natural gas 2013–2015. **Bond forwards only since 2025-08.** Bond ETF CFDs since 2020.
  Daily-bar depth not checked.
- **Holding cost**, markup = −(long + short) / 2, % per year:
  - cash indices 2.50 (benchmark ± 2.5)
  - metals 2.2–4.9, softs and grains ~2.5–2.8, crude and Brent ~1.8, natural gas ~12, ETFs ~2.5–3.0
  - perpetuals 0: funding is symmetric (e.g. US500 ±5.97 %/yr) plus 0.015–0.03 % commission per side
  - dated forwards: no swap; financing is in the forward price and can't be measured from a snapshot
  - FX majors for comparison: 0.7–1.5.
- **Commodity CFD swaps are strongly one-sided**: natural gas long −160 %/yr and short +136, Brent +31/−35, crude +16/−19,
  sugar −13.5/+10.9. That fits the futures curve being passed through as swap (mechanism not verified). These rates change
  over time and their history isn't available, so commodity CFD returns can't be rebuilt from price bars.
- **Price scaling is right for every instrument.** For example, gold is 3,626.8 USD and 578,870 JPY, a ratio of about 159.6,
  matching USDJPY. That also settles the earlier open question about JPY prices.
- **FRED long history** (checked 2026-12-02):
  - stock indices: Nasdaq Composite since 1971, Nasdaq-100 since 1986, Nikkei 225 since 1949. S&P 500 and the Dow only since 2016.
  - Treasury yields: 2-year since 1976, 5- and 10-year since 1962, 30-year since 1977.
  - energy: WTI since 1986, Brent since 1987, Henry Hub gas since 1997. These are spot prices with no futures roll.
  - LBMA gold is no longer on FRED.
- **Assessment:** from the account's own data, only equity indices are testable (~12 years). Bonds (16 months) and
  commodities (no swap history) aren't. A longer, partly synthetic version could be built from FRED: 3 stock indices,
  US Treasuries from yields, and FX. No strategy is registered.

## Live forecast journal (designed 2026-12-02; registered below)
- Owner's idea: a model that uses current economic context, judged by a **live test** rather than a backtest. A live
  test avoids revised data and an AI model's knowledge of past outcomes, because forecasts are recorded before outcomes exist.
- Owner's decisions:
  - forecasters: baseline, rules model and Claude analyst; no personal forecasts for now
  - weekly runs, forecasting the next week and the next 4 weeks: direction (P up) plus size (low / medium / high)
  - forecasts only, no trading; trading wouldn't add usable insight yet
  - checkpoints at 12 and 24 months
  - markets: as many as give the best result.
- **Market choice (evidence):** weekly returns 2017–2026 from FRED, effective number of independent markets = N² / Σρ².
  - 7 FX majors alone: 2.3. Adding stock indices, oil and Treasuries: 4.6.
  - Emerging-market currencies on top of all that lower it, because near-duplicates overweight the same moves.
  - A greedy search peaks at **11 instruments, 5.6 effective**: EURUSD, USDJPY, USDCAD, USDZAR, USDMXN, Nasdaq-100,
    Nikkei 225, Brent, WTI, UST2Y and UST10Y (Treasuries scored as bond price, i.e. minus the yield change).
  - All 11 are scorable from FRED daily data and tradable on the account. USDZAR and USDMXN availability on the account
    is not yet confirmed.
- **Power:** telling a 55% hit rate from 50% takes ~300–600 independent forecasts, about 1–2 years at ~5.6 per week.
  A 53% edge takes ~1,700.
- **Code:** `kurumi/journal.py`, with the protocol in `journal/ANALYST.md`. The rules model uses shrunk historical
  frequencies since 1990:
  - direction cells: 12-week trend, carry (FX), 4-week change in Chicago Fed financial conditions
  - size cells: the instrument's 20-day volatility tercile and the VIX tercile
  - only outcomes known before the forecast date; a test checks that changing later data doesn't change the forecast.
- Size classes: thirds of the instrument's own moves over the previous 5 years, cut points fixed at forecast time.
  Scores: Brier (direction) and ranked probability score (size), against the 50% / one-third baseline.
- **Dry run 2026-12-02** (`journal/dryrun/`, never scored): all three forecasters produced valid files.
  Rules and Claude disagree most on USDJPY over 4 weeks (rules 0.57 up, Claude 0.46, citing intervention risk and the
  expected BoJ hike) and on oil and UST10Y. Data checks done in the dry run:
  - WTI's negative price in 2020 is handled as missing data.
  - The Fed's exchange rates arrive 1–2 weeks late, so the snapshot says so and the analyst checks today's levels in the news.
  - The Sep–Nov 2026 oil spike is genuine: smooth in both Brent and WTI, and matching the account's prices.

## Journal registration (2026-12-02, before any counted forecast; pass rule and schedule approved by the owner)
- **Start and schedule:** the first counted forecast is the scheduled run on **Sunday 2026-12-06**. After that, a run every
  Sunday at 18:40 UTC, as a fresh cloud session in the `fx-fighter-kurumi` environment. Each run follows
  `journal/ANALYST.md` and commits only its week's folder to the **`claude/journal`** branch (amended, see below). Dry runs (`journal/dryrun/`) never count.
- **Instruments (11):** EURUSD, USDJPY, USDCAD, USDZAR, USDMXN, NAS100 (Nasdaq-100), JPN225 (Nikkei 225), Brent, WTI,
  UST2Y and UST10Y, with the FRED series in `kurumi/journal.py`.
  - USDZAR and USDMXN are still to be confirmed on the account (`python -m kurumi.markets find USDZAR USDMXN`).
  - A missing one is replaced **before the start** by the next eligible instrument in the effective-N order: USDCHF, then
    GBPUSD. (US30 and US500 are skipped because FRED has only 10 years of them.)
- **Forecasters:** `baseline` (50%, one third per size class), `rules` (`kurumi/journal.py` at this commit) and `claude`
  (`journal/ANALYST.md` at this commit, which writes its file before the rules run).
- **Forecasts:** for each instrument and for 1 and 4 weeks: P(up), and P(low / medium / high).
  - A horizon runs from the first daily observation after the forecast date to the first observation at least 7 or 28
    days later.
  - Treasuries count as bond prices (up = yield down).
  - Size classes are thirds of the instrument's own moves over the previous 5 years, with cut points fixed at the
    forecast date.
- **Scores:** Brier for direction, ranked probability score for size, each against the baseline on the same items.
- **Primary test (approved):** the 1-week direction score.
  - Each week, take the mean improvement over the baseline across the instruments; then a one-sided t-test over weeks.
  - At the **24-month checkpoint** (runs to 2028-11-26, scored once their outcomes are in), `rules` and `claude` each
    pass only if **t ≥ 1.96**. That is 5% split over the two comparisons.
  - The **12-month checkpoint** is a report only, with no decision.
  - Secondary, reported only: 4-week direction, size scores for both horizons, and the average of `rules` and `claude`.
- **Missing weeks** stay missing: no filling in, and a failed run leaves `FAILED.txt`.
- **No changes after the start:** code, protocol and instruments stay fixed. A defect that forces a change goes here as a
  dated amendment, with results before and after reported separately.
- **If a forecaster passes,** the next step is designing demo trading for it (Phase 3), not real money.

### Journal registration amendments (2026-12-02, before the start; nothing counted yet)
- **Branch `claude/journal` instead of `journal`.** Scheduled-task sessions may only push to `claude/` branches by default.
  They also need the repository added to the scheduled task itself (owner action). The first test run (2026-12-02)
  did every step but couldn't push (403) for that reason, so nothing was recorded.
- **Scoring ignores folders dated before 2026-12-06** (`journal.START`). That test run's instruction to write into
  `journal/dryrun/` wasn't applied, so a pre-start folder could have reached `journal/forecasts/`.
  The scheduled task's prompt now also treats any run before the start date as a test.
- Measured from the test run: about 3 minutes and about $1.06 API-equivalent per run, using FRED and 13 web searches.
- Scheduled task: `trig_018APBT1etVJTC2at6Vn8YBw`, Sundays 18:40 UTC, fresh session per run, environment `fx-fighter-kurumi`.
- **Second test run (2026-12-02 18:36 UTC): full success**, after the owner attached the repository to the scheduled task
  in the claude.ai scheduled-tasks page.
  - It pushed commit `945e555` to `claude/journal`, writing only to `journal/dryrun/2026-12-02-test/`; all three files are valid.
  - 11 web searches, about 2 minutes, about $0.76 API-equivalent.
  - Its largest disagreement with the rules model was again USDJPY over 4 weeks: Claude 42% up, rules 57%.
  - **Sunday 2026-12-06 18:40 UTC is the first counted forecast.**
