# 2026-12-08 — M04's screen is judged once, on Thomas's Mac: SCREEN_DROP, and M04 is closed

The "결과 (2026-12-08)" section and status line of `METRICS_BASKET_SCREEN_V0.1`, one dated line in
`STRATEGY_SCREEN_GATE_V0.1`, the M04 rows of the research map and of `SEARCH_CANDIDATE_SURVEY_V0.1`, and the
regenerated `docs/proposals/STATUS.md`. Documents only; no code changed.

**The verdict.** `status` JUDGED, **SCREEN_DROP**: mean daily net return -5.838 bps over the
57 days of 2026-10-05..2026-11-30 (sum -3.3277%, price -4.7109%, funding
2.4499%, cost 1.0667%). The rule is the sign of that mean. M04 is closed: no stage 2, no changed
definition on the same window, no run on a later window or another machine.

**Why it ran on a Mac.** The official run in the server sandbox (`20261208T115352Z-1634476`) was killed at the sandbox's 700M memory
cap with exit 137 and no output. A run that dies before the verdict line is not a measurement, so the one verdict
was still unspent. The cap was not raised and the screen was not changed. Thomas's words, relayed by another
session: "아니면 맥에서 돌릴 수 있게 해줘". He then ran the check and the official run himself on his Mac and sent the
result folder back.

**What was the same and what was not.** Same commit (`a0e35065`, a `git archive` verified by sha256), same
command, a copy of exactly the files the screen reads (each verified by sha256), network off through the same site
hook. Different: no memory cap, macOS arm64 with Python 3.12.16 against the server's 3.12.13, a
driver outside the repo that refuses a second start, and no lake snapshot name in the report (the screen reads no
snapshot). Before the run an input fingerprint (bars, funding, daily metrics, contract types, universe hash,
judgement fingerprint, the coverage plan) was computed on both machines and matched line by line; the report's
universe hash and judgement fingerprint equal it. Returns were never compared across machines: that would be a
second read of a closed window.

**Shown only.** The random baskets' mean, the long/short and settlements-per-day splits and the funding
concentration are in the result section. They are not judged and are no ground for a variant. The side and
settlement splits count only rows with a non-zero weight, so their nets do not add to the total: the cost booked on
zero-weight rows (0.38 of the 1.07% total) sits in the total alone.

**What stays open.** Nothing in the code refuses a second run of this screen (the confirm span has `CONFIRM_SPENT`;
the screen has no such latch); the record is what holds, and changing the script needs Thomas's word. The reminder
outside the repo for the old window (2027-07-04) has nothing left to remind of. Whether the momentum basket's
official run fits under the same cap is unknown.

The turn-by-turn record (the re-asked months, the four pre-run reads, the killed run, the registration of the Mac
procedure, the fingerprints) is `STRATEGY_DISCOVERY_LOOP_V0.1` §280–§284 on the research-record branch.
