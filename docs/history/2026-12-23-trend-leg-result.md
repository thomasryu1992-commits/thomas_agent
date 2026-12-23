# The multi-asset trend leg passed its one past reading, with almost nothing since 2010 (2026-12-23)

Thomas answered "병합하고 측정": #1498 was merged and `scripts/research/multi_asset_trend.py run` ran once from a clean
`origin/main` checkout (`8033d11f`, run `20261223T021209Z-3253959`).

- **Result.** `LEG_PASS`. Annual Sharpe 0.341 over 486 months (one-sided p 0.015), 2.65% a year of total position after
  cost and funding. Since 2010 the Sharpe is 0.026 and the mean 0.19% a year: above zero, so the registered second line
  passes, but inside the assumed half-spread's own cost.
- **Checked.** A separately written calculator gave the same Sharpe, p-value and decade means; on synthetic markets it
  had matched the script to rounding before the run.
- **What it changes.** Trend is an eligible first leg of `STRATEGY_BUNDLE_V0.1`. The second leg now needs an annual
  Sharpe near 1.0 at 20% volatility, about the bar for a strategy standing alone, so the bundle eases the bar little.
- **What stays shut.** No second lookback, basket, sizing or recent-only version is measured. The rule was not tightened
  after seeing the weak recent stretch either.

No code, running screen, factory or live path changed.
