# Strategies are judged as a bundle from 2027-03-22, and the first leg's one past reading is registered (Thomas 2026-12-23)

Thomas chose to judge a bundle fixed in advance instead of one strategy at a time ("예, 묶음 설계"), then took
B1–B4 of `docs/proposals/STRATEGY_BUNDLE_V0.1.md` at their defaults ("기본값대로").

- **What was decided.** Two or three legs, inverse-volatility weights, total position fixed at twice capital, one
  12-month forward read: one-sided 0.20, at least 15% a year on capital, drawdown shallower than 30% of capital. A leg
  does not need an annual Sharpe of 1.0 or 15% of total position; it needs its own unread test. In force from the
  2027-03-22 epoch boundary. A strategy judged alone keeps the old bar.
- **What it cannot do yet.** The universe stays at ranks 1–10, so the momentum screen (ranks 1–30) cannot be a leg and
  the second seat is empty. Trend alone reaches about 8% a year on capital at a Sharpe of 0.5.
- **What was built.** `scripts/research/multi_asset_trend.py`: `plan` reads dates, counts and hashes; `run` reads the
  book once, in the sandbox, and refuses other files or another window. Sixteen futures series from the public
  pysystemtrade repository at commit `bbf5cf82`, 1983-10 to 2024-03.
- **Why the return divides by the traded price.** The files are stitched by adding contract differences, so three
  adjusted series pass through zero. A percentage of the adjusted level would be meaningless over decades.
- **What was seen before registration:** dates, row counts, basket sizes and the count of impossible moves (none). No
  return of any book was computed on the real files.
- **What is weaker than usual.** The files roll contracts differently from the venue, which loop §421's yardstick 2
  said to refuse; B4 is that exception. The files were pulled by hand at a pinned commit, not by a merged fetch script.
  The three currency futures carry the interest differential, which a zero-funding perp does not pay, so their part of
  the reading can flatter the book; for metals and indices the substitution mostly costs it.
- **Checks.** 16 tests on synthetic markets; 28 of 28 deliberate breakages of the rules are caught.

No judgement code, running screen, factory or live path changed.
