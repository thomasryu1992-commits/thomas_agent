# 2026-12-13 — A third way Toss information reaches Claude: a registered research summary, and its first run, the bar count (no call made yet)

**What.** One rule line and one script.
- `CLAUDE.md` gains a line right after the holdings paragraph. It names a registered research summary as one more
  surface, beside the holdings table and the read door's `holdings_status`. The letters are the ones Thomas
  approved on 2026-12-13 ("예, 이 글자로").
- `scripts/equity_perp_toss.py` is the one entry the line names. This PR gives it its first run, `count`. The
  pull, the door and the return read are added to the same file by later PRs, each registered here first.
- `tests/test_equity_perp_toss.py` drives the run against a fake transport.

**This PR calls nothing.** No Toss request was made to write it, and Claude cannot make one: the key lives in
`thomas-scheduler-maint`, and Claude has no docker access. The first call is Thomas's, after the merge, and the
merge is its own word.

## The answers it carries (Thomas)

| Date | Answer | What it fixed |
|---|---|---|
| 2026-12-11 | "토스 시세도 열기", "숫자와 진단 표까지" | Toss quotes may be read for this research. What leaves is pooled numbers and diagnostic tables only |
| 2026-12-11 | "주식과 ETF" | The cross-section: the deployer's documented US stocks and ADS (71) and US-listed ETFs (20) |
| 2026-12-13 | "예, 그렇게 읽기" | Using Toss information for this paper-stage research is within "본인의 매매 목적", **while nothing from it goes to a channel, a blog or anything sold** |
| 2026-12-13 | "예, 초안대로" | The rule line exists. A symbol's name with one Toss fact is a per-symbol line. The summary's numbers are not written into this public repository |
| 2026-12-13 | "예, 초안대로" | The bar count is a run of its own, with the scope below |
| 2026-12-13 | "예, 초안대로" | Later pulls may keep the point-end-minute bars and daily bars on the server disk. Not used by this run, which writes nothing |
| 2026-12-13 | "예, 이 글자로" | The line's letters, its place, this script's path, this file's name, and no market-calendar request |

None of these is a permission to call Toss on a given day, and none is a merge. The research record is
`STRATEGY_DISCOVERY_LOOP_V0.1.md` §327–§334 and §358–§362 (PR #1474, kept unmerged).

## Registration: the bar count

Fixed before the run. A different question is a new registration, not a rerun.

| | |
|---|---|
| Question | For how many of the 91 names does Toss return stock info and daily bars? It answers the door's "symbols with no Toss bars" cell and tells whether the symbol pairs are right before the large pull |
| Names | `SYMBOLS` in the script: 71 + 20. Cash ticker = perp symbol, except `PURRDAT` → `PURR` (the deployer's page). The beta benchmark is not in this run |
| Requests | The feed's two existing reads: stock info for all 91 at once, then `daily_candles(count=200)` for each. **92**, or **183** when the batch is refused with 404 `stock-not-found` and each name is asked alone. All 91 daily reads are sent whether or not a name was found, so the count of requests tells nothing about names |
| Not asked | No account request, no price, no calendar, no minute bar, no new feed read. Nothing under the holdings state is read. Nothing is written to disk |
| Period | The newest 200 daily bars. Bars of trading days after **2026-12-11** (the last US regular session before this registration) are dropped. A daily bar's trading day is the UTC date of its `timestamp` (Toss stamps New York midnight in Korean time) |
| Prices | Never read. Only each bar's date and the number of bars |
| Pace | Two requests a second. A run that has used 300 s stops |
| "Absent" | 404 `stock-not-found` and nothing else |
| Stops | Every other refusal (401, 403, 429, 400, another 404, 5xx), a transport failure, a bar without a readable date, the spent budget. Nothing is retried |
| Token | One. A second issue is refused in the process, so a 401 after the lane took its token back stops the run |
| When | Saturday 02:00 UTC to Sunday 20:00 UTC, outside 07:30–09:00 UTC, with no holdings fire in flight and the next one at least 600 s away. The script refuses otherwise, before any token. It also refuses when it cannot read the schedule or finds no enabled holdings fire on it: with the gate open that fire must exist, so not finding it means this is not the live state |
| Run once | A run that completed is not run again: another count is a new registration. A refused or stopped run printed no cell and may be run again |

**The six cells** (standard output). A name count prints `<=7`, the number (8–83) or `>=84`.

1. Names stock info did not return.
2. Returned, but not an active plain US listing: `market` outside NYSE, NASDAQ, AMEX, US_ETC; `status` not ACTIVE;
   or `securityType` outside STOCK, FOREIGN_STOCK, DEPOSITARY_RECEIPT, ETF, FOREIGN_ETF.
3. Names with no daily bar through the end date.
4. Names for which fewer than 200 daily bars were **received**.
5. Names whose newest kept bar is not on the date most names share.
6. Requests sent (92 or 183) and elapsed seconds rounded up to 10. A stopped run prints `stopped: <NAME>` and no
   cell.

**Everything standard output can print.** Nothing else leaves.

| Line | When | Carries |
|---|---|---|
| `run`, `mode`, `names`, `end_date` | always | constants of this registration (`count`; `preflight` or `run`; 91; 2026-12-11) |
| `holdings_fire_in_seconds` | always | seconds to the next holdings fire as read from the schedule, or `unknown`. Operational state, not a Toss fact |
| `refused: <NAME,...>` | the run may not start | `NOT_CONFIGURED`, `FEED_SHAPE_UNEXPECTED`, `NOT_WEEKEND_WINDOW`, `FACTORY_WINDOW`, `SCHEDULE_UNREADABLE`, `NO_HOLDINGS_SCHEDULE`, `HOLDINGS_FIRE_IN_FLIGHT`, `HOLDINGS_FIRE_SOON`. No request was made |
| `preflight: OK (...)` | without `--run`, nothing refused | the planned request counts, 92 and 183 |
| `cell1_…` to `cell5_…` | a completed run | one masked name count each |
| `cell6_requests`, `cell6_elapsed_seconds_rounded_up_to_10` | a completed run | 92 or 183; the time |
| `next: DOOR_REGISTRATION` or `next: TELL_THOMAS_FIRST` | a completed run | the line set in advance, below |
| `stopped: <NAME>` | a stopped run, in place of every cell | the failure's reason code, with the HTTP status when there is one, or `TOKEN_REISSUE_REFUSED`, `RUN_BUDGET_SPENT`, `MALFORMED_CANDLE_TIMESTAMP`, `UNEXPECTED`. Never which request or which name |

**The line set in advance.** If cell 1 or cell 3 is not `<=7`, the summary says `next: TELL_THOMAS_FIRST`: the
pair table is wrong or Toss does not carry these names, and the door is not registered until Thomas has seen it.
Fixing a pair is Thomas's hand or word, because which name is missing never reaches Claude.

**What the count cannot say.** A name with daily bars and no minute bars. Whether minute bars cover the sessions
outside regular hours. Whether the 30-session window before the archive's start is filled (200 bars do not reach
it). Those are the door's.

## Picks made here, not in the answers above

- **Cell 4 counts bars received, before the end-date drop.** Counted after it, a run a week later would put all
  91 names in the cell. The cell's purpose is names newly listed on the cash side.
- **Cell 3 counts names with no bar through the end date.** The approved wording was "no daily bar returned".
  With the end-date drop the two differ for a name first listed after 2026-12-11: it has bars and none of them
  counts. Such a name also shows in cell 4.
- **`<=7` and `>=84` are printed in ASCII.** The rule is the one decided; only the glyphs differ.
- **The weekend window and the margins.** 02:00 UTC Saturday is after the US Friday after-hours; 20:00 UTC Sunday
  is before the Korean Monday pre-market and the US Sunday-evening session. 600 s = the 300 s budget plus 300 s of
  quiet before the fire. A holdings fire took about five seconds on a Sunday (two fires read on 2026-12-13); a
  weekday fire was not read.
- **Cell 2's values.** The market, status and type values come from the listing endpoint's parameter enums. The
  docs do not say the stock-info response uses the same ones, nor where a Cboe-listed ETF lands. A value outside
  the sets is counted in cell 2 and shown on the terminal.
- **Without `--run` the script is a preflight.** It reads the gate and the schedule, asks Toss for nothing and
  issues no token. Thomas can test the handed form for free.
- **How the one token is held.** The feed reissues by itself on a token 401 and that cannot be switched off from
  outside. The script replaces the feed instance's token issuer with one that allows a single issue. The feed's
  reads are called as they are, so its gate check on every request is untouched, and no holdings-lane code is
  changed. The two routes considered before (calling the feed's single-GET function directly, or adding a switch
  to the feed) either skip that gate check or change lane code that only a deploy would bring into the container.

## How it is run (Thomas's terminal; never Claude)

The merged file is fed on standard input to the running maintenance container, so nothing is built or deployed.
This departs from the one-off form in `CLAUDE.md` (a throwaway `tool-<PR#>` image): that form would create a
second container holding the Toss key.

```
git -C /root/thomas_agent fetch -q origin main
[ "$(git -C /root/thomas_agent rev-parse origin/main:scripts/equity_perp_toss.py)" = "1df93d7628ca91588b651ca490b6f5f825e61a42" ] && git -C /root/thomas_agent show origin/main:scripts/equity_perp_toss.py | docker exec -i -w /app thomas-scheduler-maint python - count; echo "exit=${PIPESTATUS[*]}"
```

That is the preflight. When it prints `preflight: OK`, the run:

```
[ "$(git -C /root/thomas_agent rev-parse origin/main:scripts/equity_perp_toss.py)" = "1df93d7628ca91588b651ca490b6f5f825e61a42" ] && git -C /root/thomas_agent show origin/main:scripts/equity_perp_toss.py | docker exec -i -w /app thomas-scheduler-maint python - count --run > /home/claude/research/handoff/ept-bar-count/summary.txt; echo "exit=${PIPESTATUS[*]}"
```

- `1df93d7628ca91588b651ca490b6f5f825e61a42` is the git blob id of the script as this PR merges it. If a later PR changed the file the check
  fails and nothing runs; read that PR's registration first. `exit=` shows two numbers, git's and the script's
  (0 done, 3 refused, 4 stopped), or one number when the id check failed.
- Standard output is the summary and goes to the one file Claude reads; the folder exists
  (`/home/claude/research/handoff/ept-bar-count/`). Standard error (exact counts, one line a name) stays on the
  terminal. Never add `-t`: a terminal merges the two streams.
- `-w /app` is the image's `WORKDIR`, and its `USER` is the service account, so no file ownership changes. The
  script's imports resolve the state root from the image's own `runtime/` package, not from the working
  directory.
- **Not run by Claude, and it cannot be.** The stdin form is tested on the host with the gate closed. Whether the
  running image has the reads and the schedule helpers the script imports is an estimate (they have been on `main`
  for months). If one is missing the script fails on import, before any token, and the summary file is empty. A
  failure after the start prints `stopped: <NAME>`, so an empty summary means the script died before it asked
  Toss anything, unless it was killed from outside.

## Why it is shaped this way, and what that gives up

- **A rule line, not the env-only gate.** `test_the_env_only_gate_has_exactly_the_capabilities_thomas_named` scans
  `runtime/`; a script that calls the already-gated feed is not a new capability there. So the line is what binds
  this path: which requests, who runs it, what may leave. Given up: the path is not revoked by unsetting a
  variable of its own. It stops with `MVP_TOSS_ACCOUNT`, which also stops the holdings lane.
- **Top-level `scripts/`, not `scripts/research/`.** The research folder is for keyless scripts the `claude`
  account runs. This one runs beside the Toss key, like the candidate screening report, and like it is terminal
  only. Given up: `.claude/hooks/guard-local-only.sh` does not know this script's name. The hook is Thomas's.
- **The running container, by standard input.** No second key holder and no build. Given up: only code already
  in the running image can be used, so a later run that needs a new feed read needs a deploy first.
- **Stops instead of retries.** The run shares a token and an IP with the order path. A wrong guess costs a
  rerun on another weekend, which is cheap; a retry loop on a revoked token is not.

## What it deliberately does not do

- It does not call Toss in this PR, in CI, or from Claude's account.
- It does not add a feed read, touch the holdings lane, or write under `.runtime_governance_state/`. Selecting
  the feed and its per-request gate check write nothing either (no write in either function).
- It does not print a price, a per-symbol line or an exact small count to standard output.
- It does not record the result here. After the run this repository gets the state words (ran or stopped, which
  line, `next`) and nothing else. A completed run's summary-file hash goes into one file in the handoff folder,
  never into this repository (the repository is public; loop record §369). The numbers stay in the handed file.

## Open, for later PRs

- The door's pull (minute bars, daily bars further back), its pieces and its registration; the stored folder's
  name and delete date; how the funding files reach the container. Each needs Thomas's word first.
- PR #1479's sentence that stock research does not read raw Toss quotes no longer matches the rule line.
- The holdings paragraph of `CLAUDE.md` still says Claude runs as root. Claude's account is uid 2101 and cannot
  read `/root`. Left as it is: that paragraph is Thomas's.
