# 2026-12-08 — the two basket screens' windows move to days neither strategy was measured on, part of them already past

`scripts/research/momentum_basket_screen.py` and `scripts/research/metrics_basket_screen.py` (`SCREEN_WINDOW`, the
docstrings, and in the metrics screen `universes`), the step-6 lines of `scripts/research/funding_basis_refresh.py`'s
docstring, the two screens' test files, the "수정 (2026-12-08)" sections of `MOMENTUM_BASKET_V0.1` and
`METRICS_BASKET_SCREEN_V0.1`, and one dated line each in `STRATEGY_SCREEN_GATE_V0.1` and `NEXT_LOCKED_SPAN_V0.1`.

**What it is for.** The four screens were registered a month apart, so their verdicts came one a month from
2027-04 to 2027-07. Thomas, 2026-12-07: "왜이렇게 오래 걸려?", then "예, 확인하기" on reading whether the two windows
that had not opened could move. 2026-12-08: "예, PR 준비", then "두 선별 창을 지금해볼 수는 없나", then
**"예, 지금 돌리기"**, and for the momentum basket **"예, 1월 말까지"**. The dates were laid out by Claude next to
each question and he answered to them. The merge is the approval.

**What moved.**

| screen | registered window | new window | first basket decided |
|---|---|---|---|
| metrics basket (M04) | 2027-03-01..2027-06-30, 122 days | 2026-10-05..2026-11-30, 57 days | Sunday 2026-10-04, October's universe |
| momentum basket (S-MOM30) | 2027-02-01..2027-05-31, 120 days | 2026-11-02..2027-01-31, 91 days | Sunday 2026-11-01, November's universe |

**Two versions in one day, and one wrong statement.** The first version of this change moved both windows to
2027-01-04..2027-04-30, before any day of either (pushed, never merged). When Thomas asked whether the screens
could run now, Claude told him both strategies were unread from 2026-10-01. That was wrong for the momentum basket:
its one measurement ran through 2026-10-30 (`cross_section_basket.END`). He had already answered "예, 지금 돌리기"
on it. Claude said so before editing anything, laid out three windows for the momentum basket (November alone,
through 2027-01-31, or the January version), and he chose the middle one. The metrics basket's window was not
affected: M04 was measured on its dev and confirm spans only, and the confirm span ends 2026-09-30.

**Each window starts on the first unread day that keeps the Sunday pin.** Both screens decide the first basket at
the close of the day before the window; their tests pin that day to a Sunday. 2026-10-04 and 2026-11-01 are
Sundays.

**Where this leaves the gate.** `STRATEGY_SCREEN_GATE_V0.1` asks for four months, forward. These windows depart from
both:

- *Length.* 57 and 91 days. A strategy whose true annual Sharpe is 1.0 is kept with probability 0.65 and 0.69,
  against 0.72 at four months; a strategy with none is kept half the time at any length.
- *Forward.* M04's whole window is past, and 2026-10-05..11-10 precede the screen's own registration (11-11). The
  momentum basket's window is past through 12-08, and 2026-11-02..11-09 precede its registration (11-10). The
  ground is "neither strategy's returns were ever computed on these days", not "these days had not come". What
  supports it: the search tools refuse any span that touches 2026-10-01 or later (`basket_search.RESERVED_FROM`),
  the momentum measurement's last held day is 2026-10-30, and each screen's window was fixed in 2027 with no
  command-line override, so neither screen could return a result for these days (the recorded unofficial run of
  each returned NOT_YET with no result key).
- *Not unseen.* The momentum basket was measured through 2026-10-30 on the same top-30 universe, so the prices of
  2026-10-05..10-30 were read by that measurement. What was never computed there is M04's return.

One verdict each, as before. A SCREEN_DROP closes the strategy and it is not run again on a later window. A
SCREEN_KEEP only keeps it; stage 2 stays Thomas's decision.

**The one function body that changed.** `metrics_basket_screen.universes` started its table at the month before the
window's first month; it now starts at the month of the day before the window, as the momentum screen's does. For a
window that starts on a month's first day the two are the same table, which is every case before this one
(`basket_search` and the registered window). With a start on the 5th, the old form names September's universe, which
decides no basket (the first decision, 10-04, reads October's). The funding check would still ask for those
members' settlements on 10-05..10-07, the refresh's step 6 fetches nothing for them, and their ranking month
(2026-08) is outside the asked-again rule: a screen held at `NOT_YET` for a universe nothing reads. The shown-only
split (`metrics_basket_diagnostic`) is untouched; its table still carries September and no decision reads it.

**What did not change.** The verdict rule, the baskets and M04's definition, weights, costs, the coverage rules, the
Sunday pin, the command-line lock, and the funding-basis and premium-convergence windows. In the momentum screen
only the constant and docstrings changed.

**2026-10-28.** `FUNDING_BASIS_V0.2` §10 recorded that day missing from the archive for every perp, and both
basket screens block on such a day inside the window or the 31 days before it. The archive republished October on
2026-11-11 and the cache's October klines were replaced on 2026-12-04 (Thomas: "예, 바꾸기"); 866 of the 876 files
held gained the day. §10's line about the cache describes the state before that. The hole check sits inside `run`,
so whether today's cache passes it shows at the official run, and BLOCKED is not a verdict.

**Operation.** Nothing was run on the real cache for this change. After the merge: the monthly refresh once more
for 2026-09 and 2026-10 (neither has an asked-again record, which exists only since the 2026-12-04 change), the
late run for 2026-11, step 6 with the new window, `plan`, then M04's official run, once. The momentum basket waits
for its window to end and for January's klines to be asked again; with the runs already queued the earliest
official run is 2027-02-09. Reminders outside the repo still follow the old windows; moving them is Thomas's.

**Tests.** The pinned values moved with the windows, and the synthetic markets start as far before the window as
they did at registration (153 and 181 days). One test was added to the metrics screen: on a synthetic market with
a coin that is a September member only, the daily returns are identical with and without September in the table,
the screen is judged without that coin's first-week funding, and the old table would have asked for three days of
it. A first-of-month window still gets `basket_search`'s table.
