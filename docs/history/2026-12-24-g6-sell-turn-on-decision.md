# G6-sell is to be turned on, without a policy version bump (2026-12-24)

Thomas switched H6c on 2026-12-24 (`docs/history/2026-12-23-h6c-unit-authority.md`), which was the condition SQ5 set for
G6-sell. Asked whether to turn it on, Thomas answered "켜기 준비". Documents only; nothing here sets the env value.

- **No policy version bump.** `governance/GOVERNANCE_POLICY.yaml` stays at 1.7.0, as it did for G6-buy (#1329) and for the
  G6-sell build (#1437), which left the question open for Thomas.
- **Thomas sets the value.** `MVP_TOSS_ORDERS` goes from `buy_only` to `buy_sell` in `.env`, and scheduler-maint alone is
  recreated. Claude never sets it.
- **The month's check is due at once.** A closed gate writes no month verdict, so the current month is still unchecked
  whenever the gate opens. Turned on mid-month, the first fire on a trading day runs that month's check. The question
  put to Thomas named the first trading day of January instead; the packet records the correction (§4a, step 3).
- **H6c's status lines caught up.** The packet and `REMAINING_WORK.md` still said the switch was to come.

Still unknown until the first real sell: the codes a SELL is refused with, and whether tax is withheld in the fill.
