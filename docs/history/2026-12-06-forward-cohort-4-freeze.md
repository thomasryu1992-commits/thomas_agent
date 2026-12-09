# The fourth forward cohort was frozen four days late: 29 lineages and their twins, closing 2027-06-04

- **What happened:** `FORWARD_COHORT_EXPANSION_V0.1.md` N2 sets a hand freeze every 28 days. After cohort 3
  (2026-11-04), the next round was due 2026-12-02. A daily reminder line was in place this time, and the
  round still ran on 2026-12-06. Nothing schedules these dates.
- **Dry run (2026-12-06):** `freeze` without `--apply` listed 29 members over 7 contexts, with a largest
  context of K = 9.
  - By family name, 13 of the 29 are price-structure lineages (`structure_follow_*`,
    `order_block_return_*`, `fvg_return_*`). They enter by the standing rule (Thomas 2026-11-26): a
    structure lineage that clears the entry bar joins the next freeze and is not picked out.
  - Timeframes: 18 at 1h, 9 at 1d, 2 at 4h. Holdout status: 25 UNDERPOWERED, 4 INSUFFICIENT.
  - The selecting rows run from 2026-11-07 to 2026-12-06, so the oldest 1h row is well inside the
    ~200-day walk limit (`MAX_WALK_BARS`).
- **Applied by Thomas, in his terminal:**
  - `freeze --apply` → `FROZEN fwd_cohort_b7141fd29649ce4ccb4c at 2026-12-06T22:52:25Z`, 29 members.
  - `freeze-nulls --apply` → 29 twins.
- **Its close:** freeze + 180 days, 2027-06-04T22:52:25Z. Under `RESEARCH_EPOCH_V0.1.md` (boundary at each
  cohort's close), that is also an epoch boundary.
- **What the delay cost:** no verdict date moves, because each member's clock starts at its selecting row,
  not at the freeze. Lineages that became eligible between 12-02 and 12-06 join this cohort instead of the
  next one.
- **Numbering:** this is the fourth recorded freeze (2026-09-23, 2026-10-01, 2026-11-04, 2026-12-06). That
  no freeze ran between 11-04 and 12-06 is inferred, not read from the state: the dry run still listed
  lineages selected before 12-02, which an earlier freeze would have held. The counts above were read off
  the terminal output Thomas sent. The state files were not read for this entry.
- **Next round:** 28 days from this freeze, 2027-01-03. Cohort 5 then closes 180 days after its own freeze.
- **This PR changes:** this entry only. No code, schedule or state changed in the repository. The freeze
  itself is per-machine state.
