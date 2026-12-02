# FX Fighter Kurumi-chan

Human-in-the-loop FX bot (Pepperstone via cTrader Open API). See [PLAN.md](PLAN.md).

**Status:** strategy search ended. 10 pre-registered strategies failed the backtest gate, the last one (dollar carry) on
48 years of history. The infrastructure below works. See the trial log in PLAN.md.

## Run on the VPS (Python 3.10+)

```sh
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
python3 -m kurumi.test_risk          # offline self-test: risk engine + order builder
# Credentials from openapi.ctrader.com. Either export them, or put them in .env in the repo root (gitignored, read automatically):
#   CTRADER_CLIENT_ID=...
#   CTRADER_CLIENT_SECRET=...
#   CTRADER_ACCOUNT_ID=...
# On the VPS: chmod 600 .env
export CTRADER_CLIENT_ID=... CTRADER_CLIENT_SECRET=...
export CTRADER_REFRESH_TOKEN=...     # first run only, from the app's Playground. Tokens then live in ctrader_token.json
                                     # (gitignored, refreshed automatically when < 7 days remain). Keep that file private.
python3 -m kurumi.ctrader refresh    # optional: force a refresh, prints the new expiry
python3 -m kurumi.ctrader accounts   # lists your accounts -> copy ctidTraderAccountId of the DEMO one into CTRADER_ACCOUNT_ID
python3 -m kurumi.ctrader            # read-only smoke test: account, equity, EURUSD spec/price/candles. Places nothing.

python3 -m kurumi.test_backtest      # offline self-test: backtester + strategies
python3 -m kurumi.backtest fetch 5   # download ~5 years of history for the 7 majors into data/ (read-only, paced)
python3 -m kurumi.backtest           # run all strategies through the gate (or name some: ... backtest rsi_bb)
python3 -m kurumi.rates              # download historical interest rates (FRED) for carry and the swap model
python3 -m kurumi.longhist           # long history: Fed H.10 daily FX + rates from FRED, prints coverage
python3 -m kurumi.longhist check     # compare H.10 with cTrader D1, print the broker's swap markup and commission per pair
python3 -m kurumi.test_longhist      # offline self-test: dollar carry (trial 10) on synthetic data
python3 -m kurumi.markets            # read-only inventory: what the account can trade beyond FX, history start, holding costs
python3 -m kurumi.test_markets       # offline self-test: inventory helpers
python3 -m kurumi.journal fetch      # live forecast journal (see journal/ANALYST.md): data from FRED
python3 -m kurumi.test_journal       # offline self-test: journal (outcomes, size classes, scoring, no peeking)
```
