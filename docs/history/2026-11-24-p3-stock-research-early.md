# P3's research stage opens ahead of the gate

- **What (Thomas 2026-11-24):** of P3's six stages, research alone (paper design on past data) no longer waits for a
  crypto FORWARD_CONFIRMED. Stock design starts at step 1 of the same seven-step order the crypto redesign uses.
- **Why:** the crypto redesign's steps 2, 4, 5 and 7 wait on a candidate, and the first one can arrive in early 2027-04
  at the soonest (the B-POS screen). A first FORWARD_CONFIRMED needs a 12-month confirmation window after that, so
  estimated late 2027 to 2028. Research on past data moves no money, so it was the one stage worth separating.
- **What this approves:** nothing operational. The architecture, paper (forward simulated trading), broker
  verification, order approval and limited live stages keep every P3 condition. No data source is opened (each
  source and fetch scope is Thomas's word, and a new network read goes through the env-only gate). No `stocks/`
  package (2026-10-11 Q2). No order adapter. The Toss order path and G6-buy are untouched, and stock research reads
  neither the holdings lane nor Toss raw market data. The crypto targets are not carried over; stock step 1 sets its own.
- Addendum (Thomas 2026-12-11, 2026-12-13): for equity-perp research, Toss information now reaches Claude through one
  more surface, the registered research summary (the line on main's CLAUDE.md). `scripts/equity_perp_toss.py` runs
  only in Thomas's terminal and reads Toss stock info and bars there; only the one summary file handed over reaches
  Claude, never a Toss price. The holdings lane's local files and the rebalance candidate report stay unread, as
  written above.
- **Edited:** `MULTI_ASSET_EXPANSION_V0.1.md` (status line, the §5 P3 row, a decision section), `CLAUDE.md` (one
  clause under the 2026-10-20 gate bullet), `docs/proposals/STATUS.md` (regenerated).
- **Not edited:** `PORTFOLIO_AND_STOCK_TRADING_PLAN_AUDIT_V0.1.md`, a dated record whose Q1 reading (stock research
  starts after the P3 gate) the new decision section names and narrows.
