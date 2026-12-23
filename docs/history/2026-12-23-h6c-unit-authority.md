# H6c: the drawdown can be judged by NAV per unit, once Thomas switches it (2026-12-23)

Thomas answered "기본값대로" to HQ1–HQ7 of `docs/proposals/H6C_UNIT_AUTHORITY_V0.1.md`, all as recommended, with a daily
reminder added to HQ5. The raw drawdown reads a withdrawal as a loss and a deposit as a recovery; the unit shadow had run
45 days with 3 deposits and 10 withdrawals applied and nothing held.

- **What shipped.** `holdings/unit_authority.py` and the terminal-only `--unit-authority`. The command writes one
  `unit_authority_set` line, once, only while the shadow is askable at that moment under the ledger's locks. From the next
  fire the verdict, the −20% alert and the allocation's Q1 notices come from the NAV per unit; the raw figure stays on the
  board as display.
- **Merging and deploying change nothing.** The same nine fires (deposit, withdrawal, breach, reset, incomplete NAV, hold)
  on `main` and on the branch left byte-identical state files, boards and alerts.
- **Never the raw verdict as a fallback.** Held, broken, or no point this fire means no verdict. The switch is witnessed in two
  chained logs, so a ledger that lost the line (an older copy put back) withholds the verdict instead of quietly returning to
  the raw one.
- **No unit peak file.** The design named one. The path is recomputed every fire, so its peak is too, and a stored copy could
  only disagree. A peak reset is therefore a line in the baseline log that the path honours at its next point.
- **`units_changed` lines are the record, not the input.** Each says what one flow issued or burned as first applied. The units
  themselves always come from the replay, so a flow closed again as another kind corrects the verdict without editing a line.
- **The reminder also covers a path that could not be computed**, beyond HQ5's hold, because that silences the −20% alert as well.
- **Each baseline reads its own lines.** The raw peak's reset request and baseline id skip the unit scope's lines, and the
  reverse, so neither answers for the other.

Not done here: the switch itself, any change to the limit, the door contract or what leaves the process, and turning G6-sell on.
