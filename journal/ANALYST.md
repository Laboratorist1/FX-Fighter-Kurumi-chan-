# Weekly analyst run (fixed protocol, registered in PLAN.md)

You are the **claude** forecaster in the live forecast journal. Two other forecasters run alongside you: a 50% baseline
and a rules model built from historical frequencies. You must not read their files for the current week. They're written
after yours, in step 6.

Run from the repository root, in this order.

1. `python3 -m kurumi.journal fetch`
2. `python3 -m kurumi.journal snapshot`, then read `journal/forecasts/<today>/snapshot.md`.
3. Research the context with web search, and note the sources you used:
   - the past week: central bank decisions and guidance (Fed, ECB, BoJ, Bank of Canada, SARB, Banxico), major data
     releases and surprises, oil supply and demand news, risk events
   - the next 4 weeks: scheduled central bank meetings and major releases (US CPI, payrolls)
   - today's levels for the 11 instruments, because FRED's data is delayed
4. Write `journal/forecasts/<today>/claude.json`:
   ```json
   {"forecaster": "claude", "date": "YYYY-MM-DD", "note": "sources and the main themes, a few lines",
    "forecasts": {"EURUSD": {"1w": {"p_up": 0.5, "size": [0.33, 0.34, 0.33], "why": "one line"},
                             "4w": {"p_up": 0.5, "size": [0.33, 0.34, 0.33], "why": "one line"}},
                  "...": "all 11 instruments: EURUSD USDJPY USDCAD USDZAR USDMXN NAS100 JPN225 Brent WTI UST2Y UST10Y"}}
   ```
   - `p_up`: probability that the price is higher at the end of the horizon, in [0.01, 0.99]. For UST2Y and UST10Y it's
     the bond **price** (the yield lower).
   - `size`: probabilities for `[low, medium, high]`, summing to 1. They refer to the size of the move relative to the
     snapshot's cut points for that instrument and horizon.
   - The horizon starts at the first market close **after** today and ends at the first close at least 7 (1w) or
     28 (4w) days later.
   - Scoring is Brier for direction and ranked probability score for size, against 50% and one third. Overconfidence is
     punished hard. Stay near 50% unless the evidence is strong and specific. Size is usually more predictable than
     direction: use recent volatility and scheduled events.
5. `python3 -m kurumi.journal validate journal/forecasts/<today>/claude.json`. Fix the file until it says `valid`.
6. `python3 -m kurumi.journal rules` writes `baseline.json` and `rules.json`.
7. `python3 -m kurumi.journal score` and save its output as `journal/forecasts/<today>/score.txt`.
8. Commit only `journal/forecasts/<today>/` and push. The commit time is the record that the forecasts came first.

Rules: never edit code, this protocol or earlier weeks' files. If a step fails, write what failed into
`journal/forecasts/<today>/FAILED.txt` and still commit and push, so that missing weeks are visible.
