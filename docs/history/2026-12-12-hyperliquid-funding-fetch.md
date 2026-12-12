# 2026-12-12 — Hyperliquid funding history, fetched on the research side (no call made yet)

**What.** A keyless, paced fetch of Hyperliquid's public `fundingHistory` into the research cache, and the count that
reports what was fetched. Added:
- `scripts/research/fetch_hyperliquid_funding.py` — host-side, as the `claude` account, into
  `~/research/cache/hyperliquid/funding/`. `--count` makes no request.
- `tests/test_research_fetch_hyperliquid_funding.py` — fakes for the venue, the read door, the clock and the sleep.
- `RESEARCH_SANDBOX_V0.1.md` §4.2 names the source and its rules; §6 names the risk.

**This PR calls nothing.** No Hyperliquid endpoint was called to write it, not even to learn the page size. The first
call happens after the merge, and it meets every surprise by stopping.

**The two answers it carries (Thomas).**
- 2026-12-11, "133개 전부": the funding history is taken for all 133 symbols the candle archive held that day, not
  only the 91 the equity-perp book uses. The book stays 91. The span starts 2026-01-08 (UTC).
- 2026-12-12, "예, 연구 쪽": the read is taken on the research side, and after this PR merges Claude calls the venue
  with this script (the first run, resumes after a stop, top-ups to the day the book is read). Nothing outside the 133
  symbols and the span. The answer did not fix the pace and stop lines, the cache location or the count's text: those
  are set here, and the merge of this PR is its own word.
- The research record is `STRATEGY_DISCOVERY_LOOP_V0.1.md` §345–§347 (PR #1474, kept unmerged).

**Why not the env-only gate, and what that gives up.**
- `CLAUDE.md` says a new network read goes through the env-only gate, and the 2026-10-06 record says the same. The
  operations-side form (a `funding_history` on the collector, run by Thomas in a container) was offered and passed over.
- The Deribit precedent's reason ("the runtime never reads it") does not carry whole. The runtime's code never reads
  this cache, but the door and return scripts of the equity-perp research will run in Thomas's container (the Toss
  quotes exist only there) with this folder mounted read-only. The closer precedent is `fetch_public`: one venue read
  on both sides, the research side under a pace rule.
- Given up: the read cannot be revoked by unsetting a variable; it is revoked by not running a script that has no
  schedule. The values sit on a disk the `claude` account can read and write, so "not read before registration" and
  "not altered" hold by rule, not by a wall. The hash lines below are what make an alteration visible.
- `safety_gate`, its call-site enumeration and the collector are unchanged. The script constructs no collector.

**Pace and stop lines, and where each comes from.**

| Line | Value | Source |
|---|---|---|
| Weight per minute | 300 | A quarter of the venue's published 1,200 per IP. The ratio is `fetch_public`'s; chosen, not measured. A request is reserved before its answer by the largest answer seen (never under 500 rows), so the first answer larger than any seen overshoots once, and one answer above about 5,600 rows cannot be held to 300 at all |
| Weight of a request | 20, plus 1 per 20 rows returned (rounded up) | The venue's rate-limit page |
| Between requests | at least 1.1 s | `candle_archive.ARCHIVE_REQUEST_INTERVAL_SECONDS`, the pace this venue was seen to answer |
| Retry | never | §4.2 |
| Stop | any status but 200, no answer, an answer that is not a list, a row that is not the four documented keys for the asked coin, rows not oldest-first inside the asked window | §4.2, and the shape on the venue's info page |
| Factory window | no request 08:00–09:00 UTC | §4.2. It is Binance's factory hour; kept so one rule covers every fetcher on this host. Costs an hour a day |
| Candle archive | no request from 120 s before a fire is due until 600 s after the fire's recorded tick time | New here; see below |
| A symbol the venue answers with an error | the run stops and no file is made for it; the next run passes it with `--skip`, and the count shows it as `not-asked` | New here |

**The candle archive has the right of way.**
- One archive pass asks for up to 100 books 1.1 s apart: about 55 requests a minute at weight 20 each, which is about
  1,090 of the 1,200 the venue allows this IP, for about two minutes. Any request beside it risks a 429, and a 429
  ends the archive's pass. So this is not a shared budget: around a fire the fetch asks for nothing.
- One fire was watched through the read door while this PR was written (2026-12-12): due 09:59:39Z, claimed by
  the tick of 10:00:08Z, `duration_ms` 121,264. At each of three reads during the pass the door showed "claimed,
  `last_run_at` still the hour before", which is the state the script waits on. One fire is one observation, not a
  bound.
- The script does not rely on the fire's minute. It reads `candle_archive`'s `next_run_at` and `last_run_at` from
  Claude's read door: the scheduler moves `next_run_at` when it claims a fire and writes `last_run_at` (the claiming
  tick's time) only after the fire ends. The due time sat at :59:39 on both 2026-12-11 and 2026-12-12; that a
  re-registered schedule would move it is a reading of the code, not something seen.
- 600 s after the tick time assumes a pass of at most nine minutes plus the venue's own minute. A longer pass is one
  the venue is barely answering.
- A door that does not answer, shows no single enabled archive schedule, or shows a fire that has not settled in
  45 minutes stops the run.
- Weaker than the Binance rule: this venue documents no used-weight header, so the script cannot see what else this IP
  has spent. Whether any other program on this host calls the venue is not known.

**What is not known until the first call.**
- The page size and how far back the history goes. The info page states neither. The venue's "Historical data" page
  lists bulk files in a requester-pays store only; that is a different, paid source and is not used.
- Whether `fundingHistory` accepts `dex:ticker` names (the page shows such a response, not a sentence saying so),
  and what an ended market (`xyz:OURA`) answers.
- The order of rows. Oldest-first is assumed; newest-first stops the run. If the venue answers with only the newest
  rows of a window, forward paging would end early without an error: the count would show it as late first times and
  equal row counts across symbols. That is then fixed by a PR, not by rerunning under other flags.
- Whether `premium` can be absent or null. Either stops the run.

**The venue's terms (read 2026-12-12, one page, in full).** The "Terms of Use" at the app's `/terms`, published by
Hyperliquid Corp., last updated 2026-06-15. The privacy policy it links was not read.
- They are terms for the web interface. The API is not named, and no clause covers storing or reusing market data.
- Clause 3.1.8 forbids automated use of the interface that exceeds reasonable usage or bypasses rate limits.
- Clause 1.6 closes the interface to persons located in listed places. Whether a keyless API read counts as use of the
  interface is not stated; this host's location against that clause is Thomas's to judge.

**What the count reports — registered here, before any pull.** `--count` prints one line per listed symbol and
appends the same table to `COUNTS.jsonl` beside the files:

| Column | Definition |
|---|---|
| `rows` | lines in the symbol's file. `not-asked` when no answer for the symbol has been kept (never asked, skipped, or its first request stopped the run); `0` when the venue answered and nothing came |
| `first`, `last` | the smallest and largest `time`, as UTC stamps |
| `hours` | distinct whole UTC hours that hold at least one row |
| `missing_hours` | hours between the first and the last that hold no row |
| `largest_gap_hours` | the longest run of such hours |
| `rows_beyond_one_an_hour` | `rows` minus `hours` |
| `sha256` | of the file's bytes as they stand at the count (the first 16 characters are printed, the whole is logged) |

- Pooled: symbols listed, asked, with rows; rows; missing hours; the earliest first and the latest last; a combined
  hash over every asked file's hash.
- Each run also prints its requests, the rows written, the largest answer in rows (the page size, once seen), the
  seconds held for the archive, and the reason when it stopped.
- **Which state a hash covers.** Top-ups append, so every count is a new line and a new combined hash. The state the
  book's registration cites is the last count line before the door script runs; that script prints the hash of each
  file it reads, and they must equal that line. Each count also re-hashes the rows the previous count covered and
  names any symbol whose earlier rows are no longer the same bytes; that list must be empty.
- **What is not reported or read.** No `fundingRate` and no `premium` value is printed, summarised or opened by Claude
  before the book's door is registered. The count reads the files' bytes for the hashes and `time` for the counts.
- **What the count decides.** Nothing about the strategy. It reports an input. It can show that the fetch was wrong
  (see above), and it supplies the depth the venue actually served.

**Order of the first runs (stated before any of them).**
1. One symbol, `--symbol xyz:SP500`. It listed 2026-03-18 and the archive holds 6,423 of its 1h bars
   (2026-03-18T13:00Z to 2026-12-11T03:00Z), so a whole history is known in size.
2. It passes when the first row is no later than 2026-03-25 and the rows are at least 5,800 (nine tenths of the
   hours from the listing to the run). Then every symbol, then `--count`.
3. A first row later than 2026-03-25 means the venue serves less than the listing's history, or only the newest
   rows. Fewer rows with the first row on time means holes (the count's `missing_hours` and `largest_gap_hours` for
   that one symbol say where the hours went). In both cases nothing else is asked until Thomas has seen it. The one
   file stays as it is and is named in the report (the cache is append-only; Claude does not delete or rewrite it),
   and a change to the fetch is a PR.
4. An error status for the name itself is the other outcome: the read as built does not work for `dex:ticker`
   names, and nothing else is asked.

- Same script, same rules, no value printed at any step.
- Run from a detached worktree of `origin/main` at the merge commit, named in the report; not from the feature
  worktree and not from the primary checkout.
- Each check of the archive's fire is one read of Claude's read door, which logs every read on its side: about
  twelve an hour, more while a fire is settling.
- An estimate, not a measurement: about 618,000 rows if every archived hour has one; at an assumed 500 rows a page
  that is about 1,400 requests and about 59,000 weight, so about three and a third hours of asking and a little over
  four with the archive's holds.

**Tests.** 38, none touching the network or the door: the 133-name scope and the refusal of anything else; the span
floor; paging with no page size assumed; resume without rewriting; every stop above; a failed symbol staying
`not-asked`; the minute budget across symbols and the request spacing; no request around an archive fire over a run that crosses several; a run started before, during
and just after a fire; a silent door; no value in any output; the count's columns; a later count catching an altered
earlier row.
