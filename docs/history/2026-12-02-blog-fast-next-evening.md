# 2026-12-02 — Blog: the fast post goes out the evening after it is written

**Why.** On 2026-11-11 Thomas set the fast post to start from the evening it is written ("당일 저녁부터 순차적으로",
`2026-11-11-blog-fast-same-evening.md`). That worked while the Mac ran its morning routines at about 10:40 KST.
On 11-28 the Mac's clock moved to KST, so its launchd routine now runs at 08:00 KST. That is two minutes before the
drafting cron (`2 23 * * *` UTC = 08:02 KST), and the fast draft lands after 08:08. Thomas kept the Mac times as they
are ("그대로 둠", 11-28). A fast draft is therefore saved and reserved by the Mac only on the next morning, by
which time its same-evening slot has passed. On 12-01 the first real fast post (278편, 12-01 19:10) was skipped at
reservation ("이미 지났거나 20분 안"). Thomas decided on 12-02: "다음 날로 바꿔".

**What.** Vault `d88d9233`/`4c40685f` changed `tools/naver_slot.py`:
- `next_fast` starts from the day after the writing day. It then moves to the next free 19:10–19:50 evening in order.
- `FAST_LAST_HOUR` is gone. The same-evening start it guarded no longer exists.
- A given `today` is still taken as the writing day. The shadow passes the draft's `created`.

The port is regenerated, and `blog/slot.py`'s description of the fast comparison is updated to match.

The regeneration also brings in `tistory_queue`'s `NEW_PER_DAY` 1 → 3. Thomas decided that on 11-30 ("3편으로
되돌리기", vault `2570b3ed`). Without it, the slot shadow would check Tistory slots against the 1-a-day cap.

The other two stale ports, `kw_pipeline` and `affiliate_link`, are left out. They belong to the pending P4a
regeneration.

The Tistory fast slot is unchanged. The Mac's Tistory routine runs after the drafting cron, so the same evening is
still reachable there.

**Verified.**
- The slot tests: 32 pass. Two were rewritten: the same evening is now a disagreement, and a taken next evening
  moves the draft to the one after.
- With the same-evening start put back into the port, 2 tests fail.
- `-k "blog or vendor or domain_isolation"`: 248 pass.
- The vault's own `naver_slot.test.py` passes. It has a new N4e, which checks that the writing day's evening is never
  given. With the old start put back, 5 of its checks fail.

**Deploy.** The slot shadow runs in the scheduler image. Until this is deployed, it reports every new fast draft as
disagreeing with the rule (and Tistory slots past the first new post of a day as over the cap). No production path
reads it.
