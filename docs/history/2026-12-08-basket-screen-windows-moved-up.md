# 2026-12-08 — the two basket screens' windows move up to 2027-01-04..2027-04-30, before any day of either

`scripts/research/momentum_basket_screen.py` and `scripts/research/metrics_basket_screen.py` (`SCREEN_WINDOW`, the
docstrings, and in the metrics screen `universes`), the step-6 lines of `scripts/research/funding_basis_refresh.py`'s
docstring, the two screens' test files, and the "수정 (2026-12-08)" sections of `MOMENTUM_BASKET_V0.1` and
`METRICS_BASKET_SCREEN_V0.1`.

**What it is for.** The four screens were registered a month apart, so their verdicts came one a month from
2027-04 to 2027-07. Thomas, 2026-12-07: "왜이렇게 오래 걸려?", then "예, 확인하기" on reading whether the two windows
that had not opened could move; 2026-12-08, on preparing this change: **"예, PR 준비"**. That is as far as his words
go. The dates are Claude's picks, stated to him as the default before he answered, and the merge is the approval.

**What moved.** The momentum basket's window was 2027-02-01..2027-05-31 (120 days) and the metrics basket's
2027-03-01..2027-06-30 (122 days). Both are now 2027-01-04..2027-04-30 (117 days). No day of either old or new
window has come, and the earliest month the new window reads (2026-12, which ranks January's universe) is published
in 2027-01. The first days that ranking reads (from 2026-12-02) have passed on the calendar; they are inputs to
the first basket, not window returns, and nothing of them was read for this change. The one earlier window move (the funding basis, 2026-11-09) was also made before any day of it.

**Why those dates.**

- *Start on Monday 2027-01-04.* Both screens decide the first basket at the close of the day before the window and
  hold from its first day; their tests pin "the day before the window is a Sunday". 2027-01-01 is a Friday. Starting
  there would decide the first basket on 01-03 anyway, so the held days are the same.
- *End on 2027-04-30.* Three days short of the registered length and of the gate's "four months". Ending later
  needs May's klines, and the verdict would land where the old window put it (on or after 2027-06-09).

**The one function body that changed.** `metrics_basket_screen.universes` started its table at the month before the
window's first month; it now starts at the month of the day before the window, as the momentum screen's does. For a
window that starts on a month's first day the two are the same table, which is every case before this one
(`basket_search` and the registered window). With a start on the 4th, the old form names December's universe, which
decides no basket (the first decision, 01-03, reads January's). The funding check would still ask for those
members' settlements on 01-04..01-07, the refresh's step 6 fetches nothing for them, and their ranking month
(2026-11) is outside the asked-again rule: a screen held at `NOT_YET` for a universe nothing reads. The shown-only
split (`metrics_basket_diagnostic`) is untouched; its table still carries December and no decision reads it.

**What follows from the constant, with no other code change.** The first basket is decided on Sunday 2027-01-03
from January's universe (for the momentum basket that is the same universe as before; its ranking month is still
2026-12). The months read are 2026-12..2027-04. The "at least 30 perps" count covers 2027-01..04, the hole rule
looks from 2026-12-04, and the metrics rows are needed from 2026-12-02. The refresh's step 6 has work as soon as
2026-12's klines exist.

**What did not change.** The verdict rule, the baskets and M04's definition, weights, costs, the coverage rules, the
Sunday pin, the command-line lock, and the funding-basis and premium-convergence windows. In the momentum screen
only the constant and docstrings changed.

**What it costs.** All four screens now sit in nearly the same four months (2026-12-01..2027-03-31,
2027-01-01..04-30, and these two), so they live through one market together, and the verdicts arrive in 2027-04
and 2027-05 instead of one a month. `METRICS_BASKET_SCREEN_V0.1` Q1 named this trade when the window was first
chosen. The screen's discrimination, already low, is a little lower over 117 days; it was not recomputed.

**Operation.** The monthly refresh is needed through `--month 2027-04`. With the runs already queued, the earliest
official run of either screen is 2027-05-09: April's klines asked again a week after the month ended, step 6 run
once after the window, and for the momentum basket the funding top-up `plan` names after that. Reminders and queued
runs outside the repo still follow the old windows; moving them is Thomas's. The change must be on `main` by
2027-01-03 and is closed, not merged, after that. Nothing was run on the real cache for it.

**Tests.** The pinned values moved with the window. One test was added to the metrics screen: on a synthetic market
with a coin that is a December member only, the daily returns are identical with and without December in the table,
the screen is judged without that coin's first-week funding, and the old table would have asked for four days of
it. A first-of-month window still gets `basket_search`'s table.
