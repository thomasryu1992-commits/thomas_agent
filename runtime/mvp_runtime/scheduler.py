"""R6 Scheduler — recurring tasks bound to the kill switch.

The scheduler runs a stored task **template** (a request string or a maintenance action — never
a shell command, per `scheduler_plan_review.v0.1`) on a fixed interval cadence. It is a thin
live MVP scheduler, not an activation of the deferred review-only scheduler schema.

Governance and safety:
- **Kill-switch bound** (`governance/GOVERNANCE_POLICY.yaml` `kill_switch.kill_blocks:
  scheduler_execution`): before each fire, the runtime control state is checked; while PAUSED or
  KILLED a due schedule is **skipped, never run** — and its next run advances so a kill drops the
  occurrence rather than queueing a burst for resume.
- **Overlap-safe**, and not because the runtime is single-process — it is not. The shipped
  deployment runs an `operator` service alongside this one on the same state volume, and the
  compose contract is "at most ONE scheduler per volume" precisely because that is a deployment
  guarantee rather than a code one. What actually prevents a schedule overlapping itself is
  `claim_due`: the find-and-claim happens inside one cross-process lock acquisition and
  advances `next_run_at` before the fire, so a second claimant finds nothing due. Saying
  "single-process" instead named a premise that had stopped being true — the same stale premise
  let `reconcile_stale_running` abandon this service's live runs from the operator's startup.
- Each scheduled task runs through the **full pipeline** — same intake, planning, permission,
  budget, and audit as an operator request; the scheduler grants no new authority. Since the
  credential plane separation Phase 2 it runs that pipeline in the `pipeline-worker` service
  rather than in this process (`delegate_analysis_task`), so this service holds no model or
  search key; see that function for what the delegation does and does not change.
- Maintenance kinds do only what their module already allows unattended: `memory_prune`
  deletes expired working-memory candidates (R5 retention), `ledger_rotate` archives ledger
  rows and can delete nothing at all (LEDGER_RETENTION_V0.1).
- Every fire (or kill-skip) is recorded to the durable ledger.

State is local, per-machine, gitignored (like the ledger, control state, and working memory):
schedules live in `.runtime_governance_state/schedules.jsonl`.
"""

from __future__ import annotations

import json
import re
import multiprocessing
import os
import stat
import sys
import time
from collections import deque
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from runtime.read_only_kernel import integrity

from . import jsonl, memory, retention, socket_door, task_registry, timeutil
from .events import stamped_event
from .control import ControlStore
from .errors import MvpRuntimeError, SchedulerBlocked, ToolBlocked
from .filelock import locked
from .paths import repo_root as _repo_root
from .store import LedgerStore
from .working_memory import WorkingMemoryStore

SCHEDULES_REL = ".runtime_governance_state/schedules.jsonl"
SCHEDULER_EVENT_TYPE = "scheduler_event.v0"
RECORD_TYPE = "schedule.v0"

# The status prefix a raised fire records (L3a). Also the recovery signal: a fire that
# succeeds while the PREVIOUS status carried this prefix is a schedule coming back.
FAILED_PREFIX = "failed:"

# Run lifecycle on the scheduler event stream. A fire writes ``started`` BEFORE it runs
# and exactly one terminal event after, both carrying the same ``schedule_run_id``.
# ``abandoned`` is the terminal a fire killed mid-flight never got to write — supplied by
# the next startup, which is the only vantage point that can see it.
ACTION_STARTED = "started"
ACTION_ABANDONED = "abandoned"
TERMINAL_ACTIONS = frozenset({"fired", "failed", ACTION_ABANDONED})

# A due schedule the maintenance budget declined to START this pass (`MAINTENANCE_PASS_BUDGET_
# SECONDS`). Deliberately NOT in `TERMINAL_ACTIONS`: nothing was claimed, so there is no run for
# it to terminate — it is the record of an occurrence that has not happened yet, which is why it
# also carries no `schedule_run_id`. A test pins both.
ACTION_DEFERRED = "deferred"

# Mutations of the schedule SET, as opposed to the run lifecycle above. ``created`` was the
# only one recorded until 2026-08-04, so a schedule turned off left no trace anywhere: the
# store keeps no history (a disable rewrites `enabled` in place), the ledger held nothing,
# and `schedules.jsonl` is per-machine, so the repo had none either. Six disabled
# `crypto_factory` schedules could be explained only by reading the REPLACEMENT schedules'
# `reason` text and inferring from a gap in fire timestamps — an answer reconstructed from
# circumstance, in a runtime whose whole posture is that authority is recorded, not inferred.
#
# These carry no ``schedule_run_id``: they are not runs, and `find_abandoned_runs` pairs
# starts to terminals by that field alone, so a mutation event cannot be mistaken for either.
ACTION_CREATED = "created"
ACTION_ENABLED = "enabled"
ACTION_DISABLED = "disabled"
ACTION_REMOVED = "removed"
# P09: a delegated schedule carries `expires_at`; the tick disables it at that moment and records
# it as `expired` — a mutation of the set, like an operator's disable, with the cause on record.
ACTION_EXPIRED = "expired"
MUTATION_ACTIONS = frozenset({ACTION_CREATED, ACTION_ENABLED, ACTION_DISABLED, ACTION_REMOVED, ACTION_EXPIRED})
# P09: a change the assistant asked for outside its delegated scope is recorded and NOT applied —
# the record is the proposal Thomas reads (`schedule_delegation.proposal_event`). Not a mutation.
ACTION_PROPOSED = "proposed"
# The post-mutation state each action leaves behind. ``created`` is deliberately absent: it
# can leave EITHER state (`add --disabled`), so its status comes from the schedule itself.
_MUTATION_STATUS = {
    ACTION_ENABLED: "enabled",
    ACTION_DISABLED: "disabled",
    ACTION_REMOVED: "removed",
    ACTION_EXPIRED: "disabled",
}

# Schedule kinds. A task template is a request string (analysis_task), a maintenance action
# (memory_prune), or a governed crypto cycle (crypto_pipeline) — never a shell command.
KIND_TASK = "analysis_task"
KIND_PRUNE = "memory_prune"
KIND_CRYPTO = "crypto_pipeline"
KIND_FACTORY = "crypto_factory"


def parse_factory_request(request: str) -> tuple[list[str], str]:
    """``"<symbol>[,<symbol>...] [<timeframe>]"`` → (symbols, timeframe).

    **A comma names a COHORT, and that is the whole of the pooled opt-in.**
    `factory.run_factory` mints one hypothesis across every leg it is handed at a timeframe in
    `factory.POOLED_TIMEFRAMES` (F9 shape B). What decides WHICH symbols is per-machine state
    rather than a constant in this file, and it has to be: `CROSS_SECTION_UNIVERSE` names six
    symbols and only five are mined, so a constant here would be a guess about the operator's
    schedules. The schedule already carries the symbol; a list is the same field saying more.

    **Nothing changes until `schedules.jsonl` does.** A request with no comma returns a
    one-symbol list and takes exactly today's path, so the migration F9 describes — five
    `(symbol, timeframe)` schedules becoming one per timeframe — is an edit to that file and is
    reversible by editing it back.

    Defaults match what the branch used before this existed, so an empty or malformed request
    fires the same BTCUSDT 1d run it always did rather than raising inside a scheduled tick.
    """
    parts = request.split()
    symbols = [s for s in (parts[0].split(",") if parts and parts[0] else []) if s]
    return (symbols or ["BTCUSDT"], parts[1] if len(parts) >= 2 else "1d")
KIND_REPORT = "crypto_report"
KIND_PROPOSER = "crypto_propose"
KIND_DATA_REVIEW = "crypto_data_review"
# Ledger retention (LEDGER_RETENTION_V0.1). Safe to run unattended for one reason only:
# rotation ARCHIVES, it never deletes — a scheduled job that can only move bytes between
# files cannot conceal anything, and the audit chain and control-event ledger are refused
# by the retention module itself, not by this caller remembering to skip them.
KIND_ROTATE = "ledger_rotate"
# A `pm_scan` kind lived here — PM1's prediction-market observation scan, two cadences under
# one kind. Removed 2026-08-02: prediction-market trading is not a lane this project may
# operate under Korean domestic regulation, so the capability is deleted rather than
# disabled (`docs/BUILD_HISTORY.md` records why, and the PM1 window's outcome).
# A stored schedule naming a kind this set no longer contains still LOADS — `_from_record`
# reads `kind` as a string and does not check it against `KINDS` — and is then refused at
# dispatch, which is the fail-closed direction. The two live rows were removed from the
# store in the same change rather than left for a fire that can no longer run.
# The C4 breaker's transition watch. Distinct from KIND_REPORT rather than folded into it
# because the two answer different questions: the report renders the current LEVEL every day,
# this fires on the EDGE. "Is it blocked right now" is one line in a daily digest; "it released
# at 04:00 on Monday" is the fact an operator is actually waiting for, and a level reported
# daily buries the day it flipped among the days it did not. It speaks only on a change, so a
# quiet run is the normal run — see `crypto/breaker_watch.py`.
KIND_BREAKER_WATCH = "crypto_breaker_watch"
# The live route's incident watch. Distinct from KIND_BREAKER_WATCH for the reason that one is
# distinct from KIND_REPORT: they answer different questions, and folding them together would
# make an operator read the headline twice to learn which fact moved. The breaker watch reports
# whether the live ENTRY GATE is open; this reports whether the runtime can still ACCOUNT for
# the money it already committed, and 2026-08-06 showed those are not the same state — the
# breaker read PASS for ten hours while ETHUSDT sat in an unaccountable book.
KIND_ROUTE_WATCH = "crypto_route_watch"
# Keeps candles the equity venue will stop serving. Its own kind rather than a leg of
# `crypto_pipeline`, because it reads a DIFFERENT venue on a different cadence, and a per-book
# failure has to cost that book alone — losing one symbol must not cost the other eighty-seven.
#
# **It is NOT exempt from the kill switch, and the comment here used to say it was.** `run_due`
# skips every due schedule while PAUSED/KILLED and *drops* the occurrence rather than queueing
# it; there is no per-kind exemption and this kind does not have one. The original rationale —
# "must keep running when the pipeline is paused, because the data it races is lost by the
# clock" — described a property nothing implements, which is worse than not claiming it: an
# operator reading it would issue a halt believing archiving continued.
#
# What is true is that the exposure is BOUNDED by the same ceiling the archive exists for. A
# refresh sizes its request from the newest bar it holds and may ask for up to
# `VENUE_CANDLE_CEILING`, so a halt shorter than that window costs nothing — the next fire
# refills it, which is `candle_archive`'s own "a gap shorter than the ceiling self-heals". Only
# a halt outlasting **52 days at 15m or 208 at 1h** loses bars permanently.
#
# Exempting it would be a change to `run_due` and a different safety claim — a kill switch with
# an exception is not a kill switch — so it is argued there or not at all. A test pins that this
# kind stops with everything else, so the exemption cannot arrive by comment.
KIND_CANDLE_ARCHIVE = "candle_archive"
# Does a selected strategy's entry beat a coin flip through the same exits? Scheduled rather
# than run once because the only bars that are honestly out of sample for a spec are the ones
# after it was minted, and on the day this lands the newest cohort is one day old. Every fire
# re-reads the store and every spec's evaluable window is a day longer. See
# `crypto/null_control.py` for the measurement that made a one-shot version untrustworthy.
KIND_NULL_CONTROL = "crypto_null_control"
# `content_ideation` was the runtime blog lane's weekly package until that lane was retired whole
# (Thomas 2026-10-26, BLOG_DEPARTMENT_V0.1.md §2): blog production is the vault path's.
# `workflow_plan` and `dispatch_spend_watch` were kinds until the assistant's doors were retired
# (2026-10-25): the first submitted to the workflow manager, the second summed the assistant's
# dispatch spend. A row of either left in a store is refused by name at its fire (UNKNOWN_KIND).
# The forward cohort's walk (`crypto/forward_cohort.py`; Thomas 2026-09-23, Phase 1 under option
# A). One fire advances every frozen cohort's members to the newest closed bar, writing only the
# cohort's own store. Maintenance, not risk: it is a measurement, "no pool, no orders", and a day
# that fires late costs freshness — the walker catches up over every bar it missed. Financial for
# delegation by its `crypto_` prefix, so the assistant can never change it.
KIND_FORWARD_COHORT = "crypto_forward_cohort"
# The holdings board's refresh (P1-b of `docs/proposals/MULTI_ASSET_EXPANSION_V0.1.md`, Thomas
# 2026-10-02): read the broker account (Toss since 2026-10-07) once and store the aggregate the doors render. Maintenance, not
# risk: a late fire costs freshness, never money, and Thomas put the broker key on scheduler-maint for
# exactly that reason. Not `crypto_`-prefixed, so `schedule_delegation` names it as financial itself.
KIND_HOLDINGS = "holdings_refresh"
# The weekly management report (WEEKLY_MANAGEMENT_REPORT_V0.1.md, Thomas 2026-10-25, WMR-1): lane
# summary, pending approvals, failing schedules and feedback counts, one message on the CONTROL bot
# (`operator.select_control_channel`), not the notification bot the lanes' alerts use. Maintenance,
# not risk: a late report costs freshness, never money.
KIND_MANAGEMENT_REPORT = "management_report"
# The blog department's verification (BLOG_DEPARTMENT v0.2 P2, Thomas 2026-10-26): once a day, re-check the drafts
# the outsourced drafting cron reported, with the vault's own rules generated into ``blog/``, and record whether the
# verdicts agree. Maintenance, not risk: it reads the vault read-only and writes one ledger record per run report.
KIND_BLOG_VERIFY = "blog_verify"
# The blog department's analysis (BLOG_DEPARTMENT v0.2 P3, Thomas 2026-10-26): once a day, read the week's statistics
# the Mac collected into the vault and record them, with the weekly review's own numbers beside the system's.
# Maintenance, not risk: it reads the vault read-only and writes one ledger record per week (again when a late
# file changes what it read).
KIND_BLOG_ANALYZE = "blog_analyze"
# The keyword pipeline's replay shadow (BLOG_DEPARTMENT v0.2 P4a, Thomas 2026-10-27 "재생 그림자 먼저"): once a day,
# re-run each recorded run of the vault's keyword pipeline offline with the generated port and record whether it wrote
# the same thing. Maintenance, not risk: it reads a read-only bundle folder and opens no URL.
KIND_BLOG_KW_REPLAY = "blog_kw_replay"
# The keyword-priority feedback shadow (BLOG_DEPARTMENT v0.2 P5): once a day, judge each Naver cluster's posts on the
# latest recorded statistics week under #1183's evidence floor and record how the resulting guideline would re-rank
# the production keyword run's candidates. Maintenance, not risk: it reads the ledger and the vault read-only, and
# nothing reads its record yet.
KIND_BLOG_FEEDBACK = "blog_feedback"
# The keyword pipeline's direct shadow (BLOG_DEPARTMENT v0.2 P4b, Thomas 2026-11-03): in the afternoon, run the day's
# recorded bundle again with the Naver and Google requests made from here, behind MVP_BLOG_WEB_READ and
# MVP_BLOG_OWN_READ, and record whether the top candidates per lane are the same. Maintenance, not risk: it reads the
# read-only bundle folder and writes one record a day; with either opt-in unset it reads nothing.
KIND_BLOG_KW_DIRECT = "blog_kw_direct"
# The Naver slot shadow (BLOG_DEPARTMENT v0.2 P7, Thomas 2026-11-03): once a day, recompute each reported Naver
# draft's slot with the vault's rule on the vault as it stood when the draft was written, and record whether it is the
# reported one. Maintenance, not risk: it reads the vault read-only and writes one record per run report.
KIND_BLOG_SLOT = "blog_slot"
# The instruction shadow (BLOG_DEPARTMENT v0.2 P6 built ahead, Thomas 2026-11-03): in the morning gap between the
# production keyword run and the drafting cron, record the instruction the system would give; once the day's run report
# arrives, record where each draft sits in it. Maintenance, not risk: it reads the vault read-only, opens no URL and
# writes one instruction and one check a day. It fires every few minutes so one fire lands in the gap; outside it, a
# fire with nothing to check returns without reading.
KIND_BLOG_INSTRUCTION = "blog_instruction"
# The outsourced-side watch (BLOG_DEPARTMENT v0.2 P6 prerequisite, Thomas 2026-11-05): judge the drafting cron's run
# report, the Mac routines, the trend seeds and the weekly snapshot from the vault mounted read-only, and record when a
# state changes or once a day. Maintenance, not risk: it reads a few vault files and notifies nobody (shadow until P6).
KIND_BLOG_WATCH = "blog_watch"
KINDS = frozenset({KIND_TASK, KIND_PRUNE, KIND_CRYPTO, KIND_FACTORY, KIND_REPORT,
                   KIND_PROPOSER, KIND_DATA_REVIEW, KIND_ROTATE,
                   KIND_BREAKER_WATCH, KIND_ROUTE_WATCH, KIND_CANDLE_ARCHIVE,
                   KIND_NULL_CONTROL,
                   KIND_FORWARD_COHORT, KIND_HOLDINGS, KIND_MANAGEMENT_REPORT, KIND_BLOG_VERIFY,
                   KIND_BLOG_ANALYZE, KIND_BLOG_KW_REPLAY, KIND_BLOG_FEEDBACK, KIND_BLOG_KW_DIRECT,
                   KIND_BLOG_SLOT, KIND_BLOG_INSTRUCTION, KIND_BLOG_WATCH})

# The kinds whose lateness costs money rather than freshness.
#
# **Why the distinction has to live in the loop rather than in schedule order.** `run_due` is one
# sequential pass in one process: a fire holds it until it returns, and the next tick cannot begin
# until the pass ends. So the kinds sharing a *due time* are not the only ones that can be
# delayed — a long pass delays whatever falls due *during* it, which lands in a later tick and is
# therefore invisible to any same-tick reading. That is why this went unseen: measured on this
# machine's ledger (2026-08-05), no `crypto_pipeline` fire has ever shared a pass with another
# kind, and it was still late.
#
# The measurement, recorded so a future reader can re-run it rather than trust it: fifteen
# `crypto_factory` schedules share a due time every morning at ~08:09Z and occupied a single pass
# for 600-664s — 74% of a pipeline period. On the three mornings where the pipeline's own
# occurrence fell inside that window it fired **116s, 240s and 349s late**: gaps of
# 1016/1140/1249s against a 900s cadence.
#
# `crypto_pipeline` carries position settlement, the protective-order re-assert, the holding-time
# exit and reconciliation. `crypto_breaker_watch` carries the C4 transition edge. Neither is
# exempt from the kill switch and neither becomes exempt here — this orders and budgets fires
# that are already permitted; it permits nothing.
#
# **What lateness does NOT cost, stated so this is not read as bigger than it is.** An open
# position is protected by exchange-resting orders whether this process runs or not: the stop is a
# `closePosition STOP_MARKET` and the target a `reduceOnly LIMIT` (`crypto/live_leg.py`). A late
# pass costs the holding-time exit, reconciliation, and the entry decision — real and bounded, and
# not the same thing as an unprotected position.
# `KIND_ROUTE_WATCH` belongs here for the same reason the breaker watch does, and arguably
# more: it is the only thing that reports a book the runtime cannot reconcile, and a report
# delayed behind an archive pass is a report about a state that has already lasted longer.
RISK_KINDS: frozenset[str] = frozenset({KIND_CRYPTO, KIND_BREAKER_WATCH, KIND_ROUTE_WATCH})

# How long one risk fire may run before it counts as stuck (`docs/proposals/RISK_LANE_WATCHDOG_V0.1.md`
# §3.1, values approved by Thomas 2026-09-29). A verdict of "stuck", not a performance target:
# measured over the whole ledger to 2026-09-29, crypto_pipeline peaked at 122.5 s (n=851, 900 s
# cadence), breaker_watch at 3.2 s, route_watch at 0.8 s. The pipeline's value stays under its
# cadence so a stuck fire ends before the next one is due. Only these kinds are marked BUSY on the
# heartbeat; maintenance kinds keep the plain pass-age rule, which already notices a hang at 300 s.
RISK_FIRE_DEADLINE_SECONDS: Mapping[str, float] = {
    KIND_CRYPTO: 600.0,
    KIND_BREAKER_WATCH: 120.0,
    KIND_ROUTE_WATCH: 120.0,
}

# The other half, named rather than inferred — and naming it is the point.
#
# **The gap this closes.** The budget used to ask `kind not in RISK_KINDS`, so a kind was
# deferrable by *default*: adding one to `KINDS` and forgetting this line made it deferrable
# silently, and if that kind touched the money path its lateness was the cost the budget exists
# to prevent, now caused by it. Nothing failed, nothing warned — a whitelist with a permissive
# complement asks a question only of the person who remembers there is one. Found 2026-08-09
# after `crypto_null_control` (#557) arrived and landed on the non-risk side by default. It
# belongs there — it is a backtest measurement, "no candidates, no orders", and 11 of its
# occurrences were deferred through the 04:36Z pass while `crypto_pipeline` held its cadence at
# 900/906/900/903/900 — but nobody decided that, which is the defect even when the default is
# right.
#
# **Why membership here rather than absence there.** The runtime test is now
# `kind in MAINTENANCE_KINDS`, which flips what an unclassified kind gets. It used to be
# "deferrable", the direction that costs money if the kind was a money kind. It is now "never
# deferred" — the budget under-applies, which costs a risk kind some latency and can never
# delay one *because of* the omission. Under-applying a latency bound is recoverable; deferring
# a settlement pass is not.
#
# A test asserts these two sets partition `KINDS` exactly, so an unclassified kind is a red
# suite rather than a silent default in either direction. That is where the judgement is
# forced; this constant is only where the answer is written down.
MAINTENANCE_KINDS: frozenset[str] = frozenset({
    KIND_TASK, KIND_PRUNE, KIND_FACTORY, KIND_REPORT, KIND_PROPOSER,
    KIND_DATA_REVIEW, KIND_ROTATE, KIND_CANDLE_ARCHIVE, KIND_NULL_CONTROL,
    KIND_FORWARD_COHORT,
    KIND_HOLDINGS, KIND_MANAGEMENT_REPORT, KIND_BLOG_VERIFY, KIND_BLOG_ANALYZE,
    KIND_BLOG_KW_REPLAY, KIND_BLOG_FEEDBACK, KIND_BLOG_KW_DIRECT, KIND_BLOG_SLOT,
    KIND_BLOG_INSTRUCTION, KIND_BLOG_WATCH,
})

# How much of one pass the non-risk kinds may spend before it stops STARTING more of them.
#
# Not a timeout, and that difference is the whole design: a fire already running is never
# interrupted. Cutting a factory or an archive mid-write would trade a latency problem for a torn
# record, and this loop's at-most-once contract rests on a claimed occurrence either completing or
# being recorded as failed — not on being halved. So the guarantee is bounded rather than
# absolute: **at most one maintenance fire can stand between a due risk kind and its execution**,
# where before it was every maintenance fire that shared the pass.
#
# 60s is two tick intervals. Factory median is 24s, so the morning burst of fifteen now spreads
# over ~6 passes with the loop free between them instead of one 11-minute block. Cheap kinds
# (`ledger_rotate` at 0.2s, `crypto_report` at 2.2s) still batch normally — the budget only bites
# where the cost is, which is why it is a time budget and not a per-pass count.
#
# Whether 60 is still right is a ledger question rather than a guess: every deferral writes an
# `ACTION_DEFERRED` event carrying the pass spend and the budget then in effect, so
# `read_scheduler_events()` filtered to that action is the evidence — how often it binds, and
# whether the spend clusters at the boundary or far past it. See the deferral branch in `run_due`.
MAINTENANCE_PASS_BUDGET_SECONDS = 60.0

# --- lanes: the tick loop can run one side of the partition -----------------------------------
#
# `docs/proposals/SCHEDULER_LANE_SPLIT_V0.1.md`, approved Thomas 2026-08-19 (D1–D3). The
# factory-child separation above fixed the one fire that had been measured holding the pass;
# the week after it was approved, `crypto_null_control` fires of ~4 minutes produced the same
# late `crypto_pipeline` by the same mechanism (2026-08-17 04:48Z, three of them back to
# back). Any kind can grow a long fire, so the durable fix is the class one: a deployment may
# run TWO tick processes, one per side of the partition, and then no fire of any kind can
# stand in front of a due risk kind.
#
# The lane boundary is the partition above — reused, not restated. A kind's budget
# classification IS its lane assignment, so the forcing tests that keep every kind classified
# (`test_every_kind_is_classified_as_risk_or_maintenance` and its siblings) already keep every
# kind laned, and a new kind cannot land in no lane or in two.
#
# `LANE_ALL` is the single-process deployment and the default everywhere: a caller that names
# no lane gets exactly the behavior this module had before lanes existed.
LANE_RISK = "risk"
LANE_MAINTENANCE = "maintenance"
LANE_ALL = "all"
LANES = frozenset({LANE_RISK, LANE_MAINTENANCE, LANE_ALL})


def lane_kinds(lane: str) -> frozenset[str] | None:
    """The kind set a lane fires; ``None`` means every kind (the single-process deployment).

    Fail-closed on an unknown lane: a typo'd ``--lane`` must refuse to tick rather than
    quietly run everything — a lane that silently widened would put a 6-minute fire back in
    front of the money path with nothing recording that it had."""
    if lane == LANE_ALL:
        return None
    if lane == LANE_RISK:
        return RISK_KINDS
    if lane == LANE_MAINTENANCE:
        return MAINTENANCE_KINDS
    raise SchedulerBlocked(
        "SCHEDULER_UNKNOWN_LANE",
        f"{lane!r} is not a lane; expected one of {sorted(LANES)}",
    )

# Guard against runaway cadences; a scheduled analysis task is not a tight loop.
MIN_INTERVAL_SECONDS = 60

# Scheduled factory fires also cross the best-scoring durable lineages (factory
# fusion, Thomas 2026-07-25): up to this many parent pairs per fire. The fusion
# machinery shipped with `run_factory(fusion_pairs=...)` but every scheduled call
# left the default 0, so no fused child was ever minted (0/109 candidates carried
# a parent). Children are backtested on their own evidence, refused when they
# close no trades, and de-duplicated by rule hash — so the steady-state output is
# small and re-fusing the same top parents is a no-op, not a pile-up.
#
# Raised 2 -> 4 on 2026-07-31, on the store's own record. Across the 594 candidates
# carrying a derivation, crossover beat the seeded rotation on every measure that
# gates promotion:
#
#   seeded_template  n=440  median expectancy -0.133  p90 +0.136  ROBUST  24 (5.5%)
#   crossover        n=154  median expectancy -0.042  p90 +0.268  ROBUST  21 (13.6%)
#
# and the highest-expectancy lineages in the store are all fusions of a price family
# with a feed family (`htf_pullback_long+oi_squeeze_long` +2.71R,
# `bollinger_breakout+oi_squeeze_long` +1.15R). Read with the bias stated: parents come
# from `rank_fusion_parents`, i.e. the top-scoring lineages, so a child starts from
# better rules than a fresh seed does. That is a reason the mechanism works, not a
# reason the comparison is fake — children are scored on their own backtest and inherit
# no parent evidence.
#
# 4 rather than higher because a batch is `DEFAULT_BATCH_SIZE` seeded specs and this many
# fused ones, so 4 makes the fire half-crossover; past that the seeded rotation — the only
# path by which a NEWLY ADDED family ever enters the store — starts losing its share of
# each fire. Supply is not the binding constraint: `FUSION_PARENT_POOL` is 6 per bucket,
# so `combinations` offers 15 distinct pairs per bucket before a second bucket is touched.
FACTORY_FUSION_PAIRS = 4

# The one timestamp form `next_run_at <= now` is a correct time comparison for —
# single authority in timeutil (anchor rationale documented there).
_TIMESTAMP_PATTERN = timeutil.FIXED_UTC_PATTERN


@dataclass(frozen=True)
class Schedule:
    """One recurring schedule. Immutable; a tick produces an updated copy."""

    schedule_id: str
    kind: str
    request: str
    interval_seconds: int
    enabled: bool
    created_by: str
    created_at: str
    next_run_at: str
    reason: str = ""
    last_run_at: str | None = None
    last_status: str | None = None
    expires_at: str | None = None        # P09: a delegated schedule ends itself; None = no end

    def as_record(self) -> dict[str, Any]:
        record = {
            "record_type": RECORD_TYPE,
            "schedule_id": self.schedule_id,
            "kind": self.kind,
            "request": self.request,
            "interval_seconds": self.interval_seconds,
            "enabled": self.enabled,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "next_run_at": self.next_run_at,
            "reason": self.reason,
            "last_run_at": self.last_run_at,
            "last_status": self.last_status,
        }
        if self.expires_at is not None:
            record["expires_at"] = self.expires_at
        return record

    @classmethod
    def from_record(cls, r: Mapping[str, Any]) -> "Schedule":
        """Rebuild a Schedule from its stored row, or fail closed with a typed error.

        Two failure modes this guards, both from a hand-edited or partially-written
        schedules file. A missing/garbage field used to escape as a raw KeyError/ValueError,
        past scheduler_cli's ``except MvpRuntimeError``, so the CLI died with a traceback
        instead of a BLOCK. Worse, ``next_run_at: null`` became the string ``"None"``,
        which sorts ABOVE every real timestamp — so ``next_run_at <= now`` was never true
        and the schedule silently never fired, with no error anywhere. A dormant schedule
        that looks healthy is the worst of the two; both are refused here."""
        try:
            schedule_id = str(r["schedule_id"])
            kind = str(r["kind"])
            interval_seconds = int(r["interval_seconds"])
            next_run_at = r["next_run_at"]
        except (KeyError, TypeError, ValueError) as exc:
            raise SchedulerBlocked(
                "SCHEDULE_RECORD_INVALID",
                f"stored schedule is missing or has a malformed required field: {exc}",
            ) from exc
        if not (isinstance(next_run_at, str) and _TIMESTAMP_PATTERN.match(next_run_at)):
            raise SchedulerBlocked(
                "SCHEDULE_RECORD_INVALID",
                f"schedule {schedule_id} has next_run_at={next_run_at!r}; it must be the "
                "fixed UTC form YYYY-MM-DDThh:mm:ssZ, which is the only form the due "
                "comparison is correct for",
            )
        expires_at = r.get("expires_at")
        if expires_at is not None and not (isinstance(expires_at, str) and _TIMESTAMP_PATTERN.match(expires_at)):
            raise SchedulerBlocked(
                "SCHEDULE_RECORD_INVALID",
                f"schedule {schedule_id} has expires_at={expires_at!r}; it must be the fixed UTC form or absent",
            )
        return cls(
            schedule_id=schedule_id, kind=kind, request=str(r.get("request", "")),
            interval_seconds=interval_seconds, enabled=bool(r.get("enabled", True)),
            created_by=str(r.get("created_by", "unknown")), created_at=str(r.get("created_at", "")),
            next_run_at=next_run_at, reason=str(r.get("reason", "")),
            last_run_at=r.get("last_run_at"), last_status=r.get("last_status"), expires_at=expires_at,
        )


def next_occurrence(due_at: str, interval_seconds: int, *, now: str) -> str:
    """The next occurrence after ``due_at``, on the schedule's own grid, strictly after ``now``.

    Advancing from ``due_at`` rather than from the claim time is what keeps a cadence a
    cadence. The claim happens at the first tick at or after the due time, which is always
    a little late — the loop polls, and a fire that runs long pushes the poll after it. When
    the next occurrence was computed as ``claim_time + interval`` that lateness became the
    new anchor and **compounded on every cycle**: the `pm_scan` kind, registered at 120s,
    settled at a steady measured 140s (p50 over 2,264 fires) because its ~20s scan pushed
    each claim past the tick grid and the grid then became the cadence. A 17% shortfall in
    the sample rate of a measurement window whose exit artifact divided by the readings.
    That kind was removed the same day for reasons of its own (see the note above `KINDS`);
    the measurement is kept because it is the evidence this function exists on, and it
    applies to every kind that outlives it — `crypto_pipeline` runs the same 900s/30s shape.

    Anchoring to ``due_at`` makes the lateness per-occurrence jitter (bounded by the tick
    interval) instead of accumulated drift, so the long-run rate is the registered one.

    Whole intervals are stepped over, never partial ones, so the grid stays the one the
    schedule was created on. And the result is strictly after ``now``, which preserves the
    two properties the rest of this module builds on:

    - **at-most-once, no catch-up burst.** A scheduler down for a day does not owe 720
      occurrences of a 2-minute schedule; it advances past ``now`` in one claim and fires
      once. The same "a kill drops the occurrence rather than queueing a burst" rule the
      kill path states.
    - **a claim always advances past ``now``**, so a second claimant finds nothing due
      (``claim_due``'s overlap guarantee) and ``schedule_run_id`` cannot collide.

    Integer arithmetic, not a loop: a schedule left behind by a long outage would otherwise
    step one interval at a time over an unbounded gap.
    """
    anchor = timeutil.parse_iso(due_at)
    behind = (timeutil.parse_iso(now) - anchor).total_seconds()
    # Strictly after `now`: `floor(behind/interval) + 1` steps, which is >= 1 even when the
    # claim is exactly on time (behind == 0) or somehow early (a negative behind floors to
    # -1 and yields 0 steps -- so clamp, rather than hand back a due time already passed).
    steps = max(1, int(behind // interval_seconds) + 1)
    return timeutil.format_iso(anchor + timedelta(seconds=steps * interval_seconds))


def build_schedule(
    *, kind: str, request: str, interval_seconds: int, created_by: str, now: str,
    reason: str = "", enabled: bool = True, expires_at: str | None = None,
) -> Schedule:
    """Validate inputs and build a new Schedule (deterministic id). Fail-closed."""
    if kind not in KINDS:
        raise SchedulerBlocked("UNKNOWN_KIND", f"schedule kind must be one of {sorted(KINDS)}")
    if isinstance(interval_seconds, bool) or not (isinstance(interval_seconds, int) and interval_seconds >= MIN_INTERVAL_SECONDS):
        raise SchedulerBlocked("INVALID_INTERVAL", f"interval_seconds must be an int >= {MIN_INTERVAL_SECONDS}")
    request = request.strip() if isinstance(request, str) else ""
    if kind == KIND_TASK and not request:
        raise SchedulerBlocked("MISSING_REQUEST", "an analysis_task schedule requires a non-empty request")
    if expires_at is not None and not (isinstance(expires_at, str) and _TIMESTAMP_PATTERN.match(expires_at)):
        raise SchedulerBlocked("INVALID_EXPIRY", "expires_at must be the fixed UTC form YYYY-MM-DDThh:mm:ssZ")
    if not (isinstance(created_by, str) and created_by.strip()):
        raise SchedulerBlocked("MISSING_CREATOR", "a schedule requires a created_by identity")
    schedule_id = integrity.short_id(
        "schedule", {"kind": kind, "request": request, "interval": interval_seconds,
                     "created_by": created_by, "created_at": now}
    )
    return Schedule(
        schedule_id=schedule_id, kind=kind, request=request, interval_seconds=interval_seconds,
        enabled=enabled, created_by=created_by.strip(), created_at=now,
        next_run_at=timeutil.plus_seconds(now, interval_seconds), reason=reason, expires_at=expires_at,
    )


class ScheduleStore:
    """Local JSONL store of schedules. Mutations rewrite the file atomically (small N).

    Every read-modify-write runs under a cross-process sidecar lock: the tick loop and a
    ``docker exec`` operator command (disable/remove) share this file, and an unlocked
    full-file rewrite silently reverted whichever of them wrote first — an operator's
    disable could vanish mid-batch and the schedule kept firing with no trace."""

    def __init__(self, root: Path):
        self._path = Path(root) / SCHEDULES_REL

    @classmethod
    def default(cls, root: Path | None = None) -> "ScheduleStore":
        return cls((root if root is not None else _repo_root()))

    @property
    def path(self) -> Path:
        return self._path

    def list(self) -> list[Schedule]:
        rows = jsonl.read_objects(self._path, read_code="SCHEDULES_UNREADABLE", label="the schedule store")
        return [Schedule.from_record(r) for r in rows]

    def _lock(self):
        return locked(self._path.with_name(".schedules.lock"),
                      code="SCHEDULES_WRITE_FAILED", label="the schedule store")

    def _save(self, schedules: list[Schedule]) -> None:
        jsonl.write_objects(self._path, [s.as_record() for s in schedules],
                            write_code="SCHEDULES_WRITE_FAILED", label="the schedule store")

    def add(self, schedule: Schedule) -> None:
        with self._lock():
            self._save([*self.list(), schedule])

    def add_checked(self, schedule: Schedule, check: Callable[[list[Schedule]], list[str]]) -> list[str]:
        """Add ``schedule`` only if ``check`` (run on the current rows, under the same lock that
        writes) returns no reasons; returns the reasons. The count-then-add of a ceiling is one
        atomic step here, so two concurrent requests cannot both pass it (review of P09)."""
        with self._lock():
            rows = self.list()
            reasons = list(check(rows))
            if not reasons:
                self._save([*rows, schedule])
            return reasons

    def set_enabled_checked(self, schedule_id: str, enabled: bool,
                            check: Callable[[list[Schedule]], list[str]]) -> tuple[Schedule | None, list[str]]:
        """`set_enabled` behind a ``check`` run under the writing lock: ``(pre-state, reasons)``;
        nothing changes when there are reasons or the schedule is gone."""
        with self._lock():
            rows = self.list()
            previous = next((r for r in rows if r.schedule_id == schedule_id), None)
            if previous is None:
                return None, []
            reasons = list(check(rows))
            if not reasons:
                self._save([replace(r, enabled=enabled) if r.schedule_id == schedule_id else r for r in rows])
            return previous, reasons

    def remove(self, schedule_id: str) -> Schedule | None:
        """Remove one schedule. Returns it as it was, or None if there was nothing to remove.

        Returns the record rather than a bool so the caller can audit what it destroyed —
        after the rewrite the only copy is gone, and an event naming just the id could not
        say what kind it was or whether it had ever run."""
        with self._lock():
            schedules = self.list()
            removed = next((s for s in schedules if s.schedule_id == schedule_id), None)
            if removed is None:
                return None
            self._save([s for s in schedules if s.schedule_id != schedule_id])
            return removed

    def set_enabled(self, schedule_id: str, enabled: bool) -> Schedule | None:
        """Flip one schedule's ``enabled``. Returns its state BEFORE the change, else None.

        The pre-state is read under the same lock that writes the new one, which is what
        makes it auditable: read outside the lock, the "was it already off?" an event
        records is a guess that the tick loop or a concurrent ``docker exec`` can have
        invalidated between the read and the write. A no-op (already in the target state)
        still returns the record — the caller decides whether that is worth recording,
        because refusing here would make an operator's repeated ``disable`` look like a
        missing schedule."""
        with self._lock():
            schedules = self.list()
            previous: Schedule | None = None
            updated: list[Schedule] = []
            for s in schedules:
                if s.schedule_id == schedule_id:
                    previous = s
                    updated.append(replace(s, enabled=enabled))
                else:
                    updated.append(s)
            if previous is not None:
                self._save(updated)
            return previous

    def claim_due(self, schedule_id: str, *, now: str) -> Schedule | None:
        """Atomically re-check and claim one due occurrence.

        Under the store lock: re-read the schedule's CURRENT state; only if it still
        exists, is enabled, and is due does its ``next_run_at`` advance. Returns the
        claimed (pre-advance) schedule, else None — a concurrent operator disable/remove,
        or another process's claim, wins instead of being reverted by a stale batch
        rewrite. This is the per-schedule replacement for the old whole-list
        ``replace_all`` the tick loop used to blind-write mid-batch.

        The advance is ``next_occurrence`` — the schedule's own grid, stepped past ``now``
        — and not ``now + interval``, which re-anchored the cadence to whenever the claim
        happened to land and let a late tick become a permanently slower schedule."""
        with self._lock():
            schedules = self.list()
            for index, s in enumerate(schedules):
                if s.schedule_id != schedule_id:
                    continue
                if not (s.enabled and s.next_run_at <= now):
                    return None
                schedules[index] = replace(
                    s, next_run_at=next_occurrence(s.next_run_at, s.interval_seconds, now=now))
                self._save(schedules)
                return s
            return None

    def record_result(self, schedule_id: str, *, last_run_at: str, last_status: str) -> None:
        """Record a fire's outcome on the schedule's CURRENT state (no-op if removed).

        Touches only ``last_run_at``/``last_status`` — never ``enabled`` or
        ``next_run_at`` — so it cannot revert a concurrent operator action."""
        with self._lock():
            schedules = self.list()
            for index, s in enumerate(schedules):
                if s.schedule_id == schedule_id:
                    schedules[index] = replace(s, last_run_at=last_run_at, last_status=last_status)
                    self._save(schedules)
                    return


# A chat message is not a host console. `scheduler_cli list` prints each schedule's full
# last_status, which for a crypto pipeline fire is a multi-line dump of every evaluated
# context — unreadable in Telegram and past its send limit. This renders the same
# schedules for the other audience: grouped by kind, one line each, status truncated.
# Two renderers for two audiences, not two authorities: both read the same store.
_SUMMARY_STATUS_CHARS = 60
_SUMMARY_MAX_PER_KIND = 3


def render_schedule_summary(schedules: list[Schedule], *, now: str) -> str:
    """A compact, chat-sized report of what is scheduled and when it next runs."""
    if not schedules:
        return "등록된 스케줄이 없습니다."
    enabled = [s for s in schedules if s.enabled]
    disabled = len(schedules) - len(enabled)
    by_kind: dict[str, list[Schedule]] = {}
    for schedule in sorted(enabled, key=lambda s: (s.kind, s.next_run_at)):
        by_kind.setdefault(schedule.kind, []).append(schedule)

    lines = [f"스케줄 {len(enabled)}개 실행 중" + (f" (비활성 {disabled}개)" if disabled else "")]
    for kind, group in by_kind.items():
        count = f" ×{len(group)}" if len(group) > 1 else ""
        interval = group[0].interval_seconds
        cadence = (f"{interval // 3600}시간" if interval >= 3600
                   else f"{interval // 60}분" if interval >= 60 else f"{interval}초")
        lines.append(f"\n• {kind}{count} — {cadence}마다")
        for schedule in group[:_SUMMARY_MAX_PER_KIND]:
            status = " ".join(str(schedule.last_status or "").split())
            if len(status) > _SUMMARY_STATUS_CHARS:
                status = status[:_SUMMARY_STATUS_CHARS] + "…"
            overdue = " ⚠ 지연" if schedule.next_run_at <= now else ""
            lines.append(f"  다음 {schedule.next_run_at}{overdue}")
            if status:
                lines.append(f"  마지막: {status}")
        if len(group) > _SUMMARY_MAX_PER_KIND:
            lines.append(f"  …외 {len(group) - _SUMMARY_MAX_PER_KIND}개")
    return "\n".join(lines)


def overdue_schedules(schedules: list[Schedule], *, now: str) -> list[tuple[Schedule, int]]:
    """Enabled schedules whose due time is more than one full interval in the past.

    A running tick loop advances ``next_run_at`` at every claim, so a schedule can only
    fall a whole interval behind if the scheduler itself was NOT RUNNING — process dead,
    Docker daemon down, host asleep. That is the one failure the loop cannot report while
    it is happening: it reports it on the way back up. Returns ``(schedule,
    seconds_overdue)``, most overdue first. Timestamps are the store's validated canonical
    form (``SCHEDULE_RECORD_INVALID`` rejects anything else), so parsing cannot surprise us.
    """
    late: list[tuple[Schedule, int]] = []
    current = timeutil.parse_iso(now)
    for schedule in schedules:
        if not schedule.enabled:
            continue
        overdue = int((current - timeutil.parse_iso(schedule.next_run_at)).total_seconds())
        if overdue > schedule.interval_seconds:
            late.append((schedule, overdue))
    late.sort(key=lambda item: item[1], reverse=True)
    return late


def _notify_status_change(
    notifier: Callable[[str, str], None],
    schedule: Schedule,
    *,
    previous_status: str | None,
    status: str,
    failed: bool,
    now: str,
) -> None:
    """Tell the operator when a schedule STARTS failing, or recovers. Best-effort.

    Only transitions are worth a message: a steady green schedule says nothing, and the
    de-dup lives in the notifier so a schedule failing every interval does not spam the
    control channel. The ledger event is the record of truth — this is an extra delivery
    attempt on top of it, which is why a broken notifier is swallowed here rather than
    allowed to take down the scheduling it was only supposed to report on."""
    if failed:
        text = (
            f"[스케줄 실패] {schedule.kind}\n"
            f"schedule_id: {schedule.schedule_id}\n"
            f"status: {status}\n"
            f"시각: {now}\n"
            f"이 회차는 유실됐습니다(at-most-once). "
            # `schedule` is the pre-advance claim, so its `next_run_at` is the occurrence
            # that just failed — the same anchor `claim_due` advanced from. Recomputing it
            # the store's way keeps the operator's "다음 실행" and the stored one identical;
            # `now + interval` was a second opinion, and after the grid-anchored advance it
            # would have been the wrong one.
            f"다음 실행: {next_occurrence(schedule.next_run_at, schedule.interval_seconds, now=now)}"
        )
    elif (previous_status or "").startswith(FAILED_PREFIX):
        text = (
            f"[스케줄 복구] {schedule.kind}\n"
            f"schedule_id: {schedule.schedule_id}\n"
            f"직전 실패: {previous_status}\n"
            f"현재 status: {status}\n"
            f"시각: {now}"
        )
    else:
        return
    try:
        notifier(schedule.schedule_id, text)
    except Exception:  # noqa: BLE001 — last-resort guard; the notifier reports its own failures
        pass


def schedule_run_id(schedule: Schedule, *, claimed_at: str) -> str:
    """The id linking one occurrence's ``started`` event to its terminal one.

    Derived from (schedule_id, claim time), so it needs no counter and cannot collide:
    a claim advances ``next_run_at`` past ``now``, so one schedule cannot be claimed
    twice at the same instant."""
    return integrity.short_id("srun", {"schedule_id": schedule.schedule_id, "claimed_at": claimed_at})


def _scheduler_event(
    action: str, schedule: Schedule, *, now: str, status: str,
    run_id: str | None = None, **extra: Any,
) -> dict[str, Any]:
    # actions: started | fired | failed | abandoned | skipped | deferred | gap_detected (run
    # lifecycle), created | enabled | disabled | removed (`MUTATION_ACTIONS`, the schedule set
    # changing). `deferred` is the one that records a NON-event — a due occurrence the budget
    # did not start and did not consume — so it carries no run id (see `ACTION_DEFERRED`).
    # run_id/extra are omitted when absent so non-run events keep their original shape.
    fields = dict(extra)
    if run_id is not None:
        fields["schedule_run_id"] = run_id
    return stamped_event(
        SCHEDULER_EVENT_TYPE, action=action,
        schedule_id=schedule.schedule_id, kind=schedule.kind, status=status, created_at=now,
        **fields,
    )


def mutation_event(
    action: str, schedule: Schedule, *, now: str, previously_enabled: bool | None = None,
) -> dict[str, Any]:
    """One ``MUTATION_ACTIONS`` event: the schedule SET changed, and what it was before.

    ``status`` is the state the schedule is in AFTER the mutation, which is the same
    convention the run events use. ``previously_enabled`` is carried alongside rather than
    folded into it, because only the pair distinguishes a real transition from an operator
    re-issuing a command that was already in effect — and a record that cannot tell those
    apart invites the reader to infer, which is the failure this event exists to end.

    ``request`` and ``reason`` ride along on every mutation because they are what actually
    identifies a schedule to a human: ``crypto_factory`` alone does not separate
    ``BTCUSDT 15m`` from the generic factory it replaced. For ``removed`` the last run is
    carried too — after the rewrite this event is the only surviving copy of that record.
    """
    if action not in MUTATION_ACTIONS:
        raise SchedulerBlocked(
            "SCHEDULER_EVENT_INVALID",
            f"{action!r} is not a schedule-set mutation; expected one of {sorted(MUTATION_ACTIONS)}",
        )
    status = _MUTATION_STATUS.get(action) or ("enabled" if schedule.enabled else "disabled")
    extra: dict[str, Any] = {"request": schedule.request, "reason": schedule.reason}
    if previously_enabled is not None:
        extra["previously_enabled"] = previously_enabled
    if action == ACTION_REMOVED:
        extra["last_run_at"] = schedule.last_run_at
        extra["last_status"] = schedule.last_status
    return _scheduler_event(action, schedule, now=now, status=status, **extra)


def abandoned_event(started: Mapping[str, Any], *, now: str) -> dict[str, Any]:
    """The terminal event a fire killed mid-flight never wrote, supplied on the way back up.

    Built from the orphaned ``started`` event rather than a live Schedule: the schedule
    may have been removed or disabled while the runtime was down, and the run still
    deserves an honest ending."""
    return stamped_event(
        SCHEDULER_EVENT_TYPE, action=ACTION_ABANDONED,
        schedule_id=started.get("schedule_id"), kind=started.get("kind"),
        status="abandoned_mid_run", created_at=now,
        schedule_run_id=started.get("schedule_run_id"), started_at=started.get("created_at"),
    )


def find_abandoned_runs(events: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``started`` events that never got a terminal one — fires that died mid-flight.

    The one outcome no in-process guard can record: L3a catches a fire that RAISES, but a
    process killed between the claim and the outcome writes nothing at all, so the
    occurrence simply vanishes — ``next_run_at`` already advanced and no event explains
    why nothing happened. Pairing starts against terminals across the stream recovers
    exactly those. ``abandoned`` counts as terminal, so a run is reported once and a later
    scan stays quiet. Returns the orphaned ``started`` events in append order."""
    terminal: set[str] = set()
    started: dict[str, dict[str, Any]] = {}
    for event in events:
        run_id = event.get("schedule_run_id")
        if not (isinstance(run_id, str) and run_id):
            continue
        action = event.get("action")
        if action == ACTION_STARTED:
            started.setdefault(run_id, dict(event))
        elif action in TERMINAL_ACTIONS:
            terminal.add(run_id)
    return [event for run_id, event in started.items() if run_id not in terminal]


# How long a delegated fire waits for the worker's answer. A real analysis on the shared
# free-tier chain is minute-plus, and a scheduled fire has no client timeout behind it — the
# tick is the only thing waiting. Generous rather than tight for that reason: a deadline that
# expires mid-run abandons a task that still completes and lands in the ledger, which is the
# confusing half of a timeout rather than the useful half.
WORKER_DEADLINE_SECONDS = 900.0

# The kind a scheduled `analysis_task` runs as. `run_task(request_kind=None)` and
# `request_kind="analysis"` resolve to the SAME capabilities and therefore the same Role
# (`planner.classify_task` returns the analysis set for both), so naming it explicitly here
# changes no routing — it is what lets the request cross a socket whose kind set is closed.
# A schedule wanting a different Role is a new schedule kind, not a field on this one.
DELEGATED_REQUEST_KIND = "analysis"


def delegate_analysis_task(
    request_text: str,
    *,
    source_ref: str,
    now: str | None = None,
    repo_root: Path | None = None,
    **_unused: Any,
) -> dict[str, Any]:
    """Run one scheduled analysis in the pipeline worker and answer in ``run_task``'s shape.

    The default ``executor`` for `run_due`. It keeps that seam's signature — including the
    ``provider``/``search_tool``/store arguments it now ignores — so every test that injects a
    fake executor keeps working, and so the KIND_TASK branch below reads the same as before.
    The ignored arguments are the point of the change rather than an oversight: this service no
    longer selects a provider or a search tool, because it no longer holds the keys for either
    (`docs/proposals/CREDENTIAL_PLANE_SEPARATION_PHASE2_V0.1.md`). The worker selects both,
    through the same Safety-Flag Gate, from the same per-machine grants.

    **What does not change.** The run is still the full pipeline at the same P3 ceiling, still
    attributed ``mvp.scheduler`` with ``source_ref = scheduler:<schedule_id>`` (the worker
    stamps it from this call's own ``source_ref``, verbatim), and still synchronous — the fire
    holds the tick for its duration exactly as an in-process run did, so the pass budget,
    deferral, and at-most-once semantics are untouched.

    **No fallback, deliberately.** A worker that cannot be reached raises, which `run_due`
    records as a failed fire. Falling back to an in-process run would need this service to hold
    a provider key again — and with no key it would silently run the deterministic mock and
    report COMPLETED, which is the "reads as configured, does nothing" failure this deployment
    has closed twice (#512, #650).
    """
    from . import pipeline_worker

    reply = socket_door.call_door(
        pipeline_worker.socket_path(repo_root),
        {
            "request": request_text,
            "kind": DELEGATED_REQUEST_KIND,
            "reason": source_ref,
            "actor_profile": pipeline_worker.SCHEDULER_PROFILE,
        },
        deadline_seconds=WORKER_DEADLINE_SECONDS,
    )
    if not isinstance(reply, dict):
        raise SchedulerBlocked(
            "WORKER_UNAVAILABLE", "the pipeline worker's reply was not an object",
        )
    if "kind" not in reply and not reply.get("ok"):
        # A refusal envelope, not a run — the worker's own kill-switch or shape re-check, or
        # the transport's BRIDGE_BUSY. Nothing ran, so this is a failed fire rather than a
        # BLOCKED result: the distinction is the same one the dispatch door draws, and it is
        # what keeps "the runtime refused this work" separate from "the work never started".
        raise SchedulerBlocked(
            str(reply.get("reason_code") or "WORKER_UNAVAILABLE"),
            str(reply.get("reason") or "the pipeline worker refused this fire"),
        )
    # Answer in the shape the caller reads: status plus the identity it closes its
    # task-registry entry with. Deliberately not the whole `run_task` result — the report is
    # in the ledger, and copying it back through a socket to be discarded is the payload a
    # bridge reply should never carry.
    identity = {"task_id": reply.get("task_id"), "trace_id": reply.get("trace_id")}
    if reply.get("ok"):
        return {"status": "COMPLETED", "records": {"received_task": {"identity": identity}}}
    return {
        "status": "BLOCKED",
        "records": {"received_task": {"identity": identity}},
        "block": {
            "reason_code": reply.get("reason_code", "BLOCKED"),
            "message": reply.get("reason", ""),
        },
    }


def delegate_data_review(
    inventory: dict[str, Any], *, now: str | None, repo_root: Path | None,
) -> dict[str, Any]:
    """Run the data-gap review's model call in the pipeline worker and return its record.

    The narrowest possible cut, and the reason it is narrow: everything this fire does EXCEPT
    the model call needs no credentials and belongs where it already is. The inventory is
    built from the ledger and the pool here; the record is appended, rendered and judged here.
    Only the one step that needs a provider key crosses, which is what takes an LLM response
    out of the process holding the Binance account and order keys.

    **This removes no credential**, and saying so is the honest accounting: `crypto_propose`
    still calls a model in this process, so `MVP_VALIDATOR_PROVIDER` and its key stay on the
    scheduler either way. What it buys is one fewer model response parsed beside them
    (`docs/proposals/CREDENTIAL_PLANE_SEPARATION_PHASE2_V0.1.md` §7, D5).

    Fail-closed with no fallback, exactly as `delegate_analysis_task`: an unreachable worker
    raises and `run_due` records a failed fire. The in-process fallback that used to stand
    here — a `MockDataReviewProvider` when no provider was authorized — now lives in the
    worker, so a degraded review is still a real record and an absent worker is still a
    visible failure. Those two must not collapse into each other.
    """
    from . import pipeline_worker

    reply = socket_door.call_door(
        pipeline_worker.socket_path(repo_root),
        {"job": pipeline_worker.JOB_DATA_REVIEW, "inventory": inventory,
         "reason": "scheduler:crypto_data_review"},
        deadline_seconds=WORKER_DEADLINE_SECONDS,
    )
    if not isinstance(reply, dict) or not reply.get("ok"):
        raise SchedulerBlocked(
            str((reply or {}).get("reason_code") or "WORKER_UNAVAILABLE")
            if isinstance(reply, dict) else "WORKER_UNAVAILABLE",
            str((reply or {}).get("reason") or "the pipeline worker did not run the data review")
            if isinstance(reply, dict) else "the pipeline worker's reply was not an object",
        )
    record = reply.get("record")
    if not isinstance(record, dict) or not record.get("review_id"):
        # A reply that is "ok" but carries no usable record would otherwise be appended to the
        # ledger as evidence of a review that did not happen.
        raise SchedulerBlocked(
            "WORKER_UNAVAILABLE",
            "the pipeline worker returned no data-review record; nothing was appended",
        )
    return record


def delegate_proposal_generation(
    *, existing_families: Sequence[str], focus: str | None, repo_root: Path | None,
    timeframe: str | None = None, recent_refusals: Sequence[Mapping[str, Any]] = (),
    atr_bps: float | None = None,
) -> dict[str, Any]:
    """Run the family proposer's model call in the pipeline worker and return its output.

    The last model call this service made. With it delegated, nothing here selects a provider
    any more — which is what lets the scheduler drop `MVP_VALIDATOR_PROVIDER` and its key and
    hold no model credential at all beside the Binance ones.

    Only the model half crosses. The proposals are judged here by `assemble_proposal_record`,
    against the market snapshot this process collected, so the "one feature source" rule is
    untouched: the frame never leaves, and no second collector exists to disagree with it.

    Fail-closed with no fallback, like the other two delegations: the `MockProposerProvider`
    that used to stand in when no provider was authorized now lives in the worker, so a
    degraded proposal is still a real record while an unreachable worker is a failed fire.
    """
    from . import pipeline_worker

    reply = socket_door.call_door(
        pipeline_worker.socket_path(repo_root),
        {"job": pipeline_worker.JOB_CRYPTO_PROPOSE,
         "proposal_inputs": {"existing_families": list(existing_families), "focus": focus,
                             **({"timeframe": timeframe} if timeframe is not None else {}),
                             # Only when there is one, so a fire with nothing refused sends the
                             # frame it always sent.
                             **({"recent_refusals": [dict(r) for r in recent_refusals]}
                                if recent_refusals else {}),
                             # One number from the frame, never the frame: its typical ATR
                             # as a share of price (prompt v3's cost arithmetic).
                             **({"atr_bps": atr_bps} if atr_bps is not None else {})},
         "reason": "scheduler:crypto_propose"},
        deadline_seconds=WORKER_DEADLINE_SECONDS,
    )
    if not isinstance(reply, dict) or not reply.get("ok"):
        raise SchedulerBlocked(
            str(reply.get("reason_code") or "WORKER_UNAVAILABLE")
            if isinstance(reply, dict) else "WORKER_UNAVAILABLE",
            str(reply.get("reason") or "the pipeline worker did not run the proposer")
            if isinstance(reply, dict) else "the pipeline worker's reply was not an object",
        )
    generation = reply.get("generation")
    if not isinstance(generation, dict) or "raw" not in generation:
        raise SchedulerBlocked(
            "WORKER_UNAVAILABLE",
            "the pipeline worker returned no proposer output; nothing was judged",
        )
    return generation


def _execute(
    schedule: Schedule, *, now: str, ledger: Any, working_memory: Any, programization: Any,
    repo_root: Path | None, executor: Callable[..., dict[str, Any]],
    registry: Any = None, run_id: str | None = None,
) -> str:
    """Execute one due schedule and return a short status string.

    ``registry`` (F1, opt-in) records an ``analysis_task`` fire as a coordination entry, so
    an unattended scheduled run is visible to ``/tasks`` and ``/history`` like an operator's
    own request. Only that kind is recorded — the maintenance and crypto kinds are not
    task-shaped and have their own scheduler events — and the recording is best-effort, so
    bookkeeping can never fail a fire."""
    if schedule.kind == KIND_PRUNE:
        if working_memory is None:
            return "skipped_no_memory_store"
        summary = memory.prune_working_memory(working_memory, ledger, now=now, reason=f"scheduled:{schedule.schedule_id}")
        return f"pruned:{summary['removed_count']}"
    if schedule.kind == KIND_ROTATE:
        if ledger is None:
            return "skipped_no_ledger"
        # `request` optionally carries the row limit ("500"); anything unparseable falls
        # back to the module default rather than guessing a smaller, lossier number.
        keep = retention.DEFAULT_KEEP_ROWS
        raw = schedule.request.split()
        if raw:
            try:
                keep = int(raw[0])
            except ValueError:
                pass
        summary = retention.rotate_all(ledger, keep_rows=keep, now=now)
        detail = f"rotated={summary['rotated_rows']} keep={keep}"
        if summary.get("event_error"):
            detail += f" unrecorded={summary['event_error']}"
        if summary["failures"]:
            # A FAILED fire, not a fired one carrying "failed=" in its text: a ledger that
            # could not be rotated keeps growing, and the operator is told only on a failed
            # transition (`_notify_status_change`). A file left root-owned by a host CLI run
            # used to grow here unbounded behind a green status. The rows that did move stay
            # moved, and which files failed is on the retention event `rotate_all` wrote.
            raise SchedulerBlocked(
                "ROTATION_PARTIAL",
                detail + " failed=" + ",".join(
                    f"{f['filename']}({f['reason_code']})" for f in summary["failures"]),
            )
        return detail
    if schedule.kind == KIND_NULL_CONTROL:
        # ALLOW-tier read: collects the same fed frame the factory mines, replays each stored
        # spec on the bars minted AFTER it against seeded null entries, and appends one record.
        # Touches no pool, no candidates, no orders.
        from .crypto import feed_assembly as crypto_feed_assembly
        from .crypto import null_control
        from .crypto.market_data import (
            collect_market_data,
            factory_candle_target,
            select_liquidation_feed,
            select_market_data_collector,
        )
        from .crypto.strategy import SpecParseError, StrategySpec
        from .crypto import factory as crypto_factory
        from .crypto import pool as crypto_pool

        parts = schedule.request.split()
        symbol = parts[0] if parts and parts[0] else "BTCUSDT"
        timeframe = parts[1] if len(parts) >= 2 else "4h"

        # The store first, the venue second. `too_young` is decidable from the mint stamp
        # alone, and until the oldest eligible spec has lived `MIN_POST_MINT_DAYS` this fire
        # paid a factory-depth collection to measure nothing — 99.1% of the kind's ledger
        # spend (4,901s of 4,945s to 2026-08-16), one 259s fire of which made a RISK_KIND
        # neighbour 1,057s late on 2026-08-12. The filters here are the measure loop's own,
        # minus the spec parse: a record that would fail to parse is a superset entry, and a
        # superset can only forfeit a skip, never claim a wrong one.
        eligible: list[tuple[dict[str, Any], Mapping[str, Any]]] = []
        for record in crypto_pool.read_candidates(repo_root):
            spec_dict = record.get("strategy_spec")
            if not isinstance(spec_dict, Mapping):
                continue
            if str(spec_dict.get("timeframe")) != timeframe:
                continue
            if symbol not in (spec_dict.get("symbol_scope") or []):
                continue
            # Selected strategies only. The store keeps every mint and roughly three quarters of
            # them were negative in their own scored window, so an unfiltered sample answers a
            # much weaker question — "does an arbitrary rule beat an arbitrary rule" — and that
            # is the error the first run of this measurement made.
            if float((record.get("backtest_evidence") or {}).get("expectancy") or 0.0) <= 0:
                continue
            # The factory's selection is what this measures. A hypothesis trial was not selected
            # by it, and it carries its own null twin on its own track.
            if crypto_factory.is_trial(record):
                continue
            eligible.append((record, spec_dict))

        # Skip the collection only when the calendar PROVES the answer for every eligible
        # spec — an unprovable stamp collects as before, and an EMPTY cell collects as
        # before (a fresh machine's "no specs" record should come from the ordinary path,
        # which is also the path the five-leg frame test pins). The record still lands:
        # "no spec was old enough" is a fact the accumulating series must keep, and
        # `too_young_calendar` keeps it distinct from a frame-measured `too_young`.
        floor_bars = null_control.min_post_mint_bars(timeframe)
        bounds = [
            null_control.calendar_bars_bound(
                str(record.get("created_at_utc") or ""), timeframe=timeframe, now=now)
            for record, _ in eligible
        ]
        if eligible and all(bound is not None and bound < floor_bars for bound in bounds):
            result = null_control.build_record(
                [{
                    "symbol": symbol, "timeframe": timeframe,
                    "measurements": [
                        {
                            "candidate_id": record.get("candidate_id"),
                            "strategy_family": spec_dict.get("strategy_family"),
                            "status": "too_young_calendar",
                            "post_mint_bars_bound": bound,
                        }
                        for (record, spec_dict), bound in zip(eligible, bounds)
                    ],
                }],
                now=now, symbol=symbol, timeframe=timeframe,
            )
            if ledger is not None:
                ledger.append_records(
                    f"NULLCTL-{integrity.short_id('null_control', {'at': now, 's': symbol, 't': timeframe})}",
                    {null_control.LEDGER_KIND: result},
                )
            return null_control.status_line(result)

        collector = select_market_data_collector(now=now, root=repo_root)
        try:
            snapshot, _ = collect_market_data(
                symbol, timeframe, collector=collector, now=now,
                limit=factory_candle_target(timeframe),
            )
        except ToolBlocked as exc:
            if exc.reason_code == "TOOL_ERROR":
                return "skipped_market_data_degraded"
            raise
        # All five legs, because the frame replayed here has to be the frame the spec was MINED
        # on. #601 established that inline; it now goes through `attach_mining_legs` with the
        # factory and the proposer, so the next caller cannot get four of five by copying.
        # What #601 measured, kept because it is the cost of NOT doing this: with `attach_feeds`
        # alone every htf_*, ref_*/rel_strength_*, xs_* and positioning_* column is None down the
        # whole window, so `measure_spec` answers `unsuppliable` permanently — 65 of the 798
        # selected specs (8.1%) read at least one such column, and they are the non-price
        # families the pool most needs judged. Invisible because `too_young` is checked first
        # and is still the answer for every cell; earliest measurable date ~2026-08-23.
        crypto_feed_assembly.attach_mining_legs(
            snapshot, collector=collector, timeframe=timeframe, now=now, root=repo_root,
            liquidation_feed=select_liquidation_feed(now=now, root=repo_root),
            candle_target=factory_candle_target,
        )
        frame = crypto_factory.build_replay_frame(snapshot)
        # The seed is the window's own content hash, so a recorded fire replays identically —
        # the factory's rule, for the same reason.
        seed = int(integrity.sha256_record(
            {"candles": snapshot.get("candles") or []}).split(":", 1)[1][:8], 16)

        measurements: list[dict[str, Any]] = []
        for record, spec_dict in eligible:
            try:
                spec = StrategySpec.from_dict(dict(spec_dict))
            except SpecParseError:
                continue
            outcome = null_control.measure_spec(
                spec, snapshot, frame,
                created_at_utc=str(record.get("created_at_utc") or ""), seed=seed,
                timeframe=timeframe,
            )
            if outcome is None:
                continue
            measurements.append({
                "candidate_id": record.get("candidate_id"),
                "strategy_family": spec.strategy_family,
                **outcome,
            })

        result = null_control.build_record(
            [{"symbol": symbol, "timeframe": timeframe, "measurements": measurements}],
            now=now, symbol=symbol, timeframe=timeframe,
        )
        if ledger is not None:
            ledger.append_records(
                f"NULLCTL-{integrity.short_id('null_control', {'at': now, 's': symbol, 't': timeframe})}",
                {null_control.LEDGER_KIND: result},
            )
        return null_control.status_line(result)

    if schedule.kind == KIND_ROUTE_WATCH:
        # Same delivery posture as the breaker watch below, including the part that matters
        # most: an undelivered announcement does NOT persist its marker, so the next fire
        # retries rather than going quiet about an incident nobody was told about. For this
        # watch that property is the whole point — the failure it exists to end was ten hours
        # of a runtime knowing something and saying nothing.
        from . import operator as operator_mod
        from .crypto import route_watch

        try:
            result = route_watch.run_route_watch(repo_root, now=now, persist=False)
        except MvpRuntimeError as exc:
            # An unreadable cycle ledger is exactly the state this watch must not swallow: it
            # cannot tell "no incident" from "cannot see", and reporting the second as the
            # first is the silence this module exists to prevent.
            return f"route_watch_unavailable:{exc.reason_code}"
        if not result["changed"]:
            return route_watch.status_line(result)
        try:
            channel = operator_mod.select_operator_channel(now=now, root=repo_root)
            operator_mod.notify_operator(channel, result["text"], repo_root=repo_root)
        except MvpRuntimeError as exc:
            return f"route_incident_not_sent:{exc.reason_code}"
        except Exception as exc:  # noqa: BLE001 — transport must not stop scheduling
            return f"route_incident_not_sent:{type(exc).__name__}"
        route_watch.write_mark(result["state"], root=repo_root)
        return f"route_watch_announced:{len(result['state'].get('in_incident') or [])}"

    if schedule.kind == KIND_BREAKER_WATCH:
        # Read the C4 breaker the way the cycle reads it and speak only when the verdict
        # changed. Same delivery posture as KIND_REPORT below — channel selected at fire time,
        # transport failure reported never raised — with one addition: an undelivered
        # announcement does NOT persist its marker, so the next fire retries it instead of
        # going quiet about a transition nobody was told about.
        from . import operator as operator_mod
        from .crypto import breaker_watch

        try:
            result = breaker_watch.run_breaker_watch(repo_root, now=now, persist=False)
        except MvpRuntimeError as exc:
            # An unusable risk-limits record is exactly the state the cycle refuses entries in,
            # so it is reported rather than swallowed into a comfortable "unchanged".
            return f"breaker_watch_unavailable:{exc.reason_code}"
        if not result["changed"]:
            return breaker_watch.status_line(result)
        try:
            channel = operator_mod.select_operator_channel(now=now, root=repo_root)
            operator_mod.notify_operator(channel, result["text"], repo_root=repo_root)
        except MvpRuntimeError as exc:
            return f"breaker_changed_not_sent:{exc.reason_code}"
        except Exception as exc:  # noqa: BLE001 — transport must not stop scheduling
            return f"breaker_changed_not_sent:{type(exc).__name__}"
        breaker_watch.write_mark(result["state"], root=repo_root)
        return breaker_watch.status_line(result)
    if schedule.kind == KIND_HOLDINGS:
        # A read of the broker account through the holdings lane's own gate; writes the aggregate
        # snapshot and nothing else. `refresh_snapshot` never raises, so a broker outage is a status
        # line, never a failed fire: the last good figure stays and the board shows its age.
        # P2 (Thomas 2026-10-07): the same fire combines the Binance snapshot file and judges the
        # drawdown from peak — alert only. An edge is told once on the operator channel (outbound, the
        # lane already holds it); the told state moves only after delivery, so an undelivered message
        # is offered again next fire, and a transport failure is a status line, never a failed fire.
        from . import operator as operator_mod
        from .holdings import store as holdings_store

        result = holdings_store.refresh(now=now, root=repo_root)
        status = result["status"]

        def _tell(text: str) -> str | None:
            """Deliver one message; the reason it was not sent, or None."""
            try:
                channel = operator_mod.select_operator_channel(now=now, root=repo_root)
                operator_mod.notify_operator(channel, text, repo_root=repo_root)
            except MvpRuntimeError as exc:
                return exc.reason_code
            except Exception as exc:  # noqa: BLE001 — transport must not stop scheduling
                return type(exc).__name__
            return None

        if result["alert"] is not None:
            state, text = result["alert"]
            failure = _tell(text)
            if failure:
                status = f"{status}; drawdown {state} not sent:{failure}"
            else:
                holdings_store.mark_told(state, now=now, root=repo_root)
                status = f"{status}; drawdown {state} told"
        # H6c (Thomas 2026-12-23): the NAV-per-unit verdict's notices, none before Thomas's switch. Each is its
        # own message with its own mark, so one that fails is offered again without repeating the others.
        for token, text in result.get("unit_notices") or ():
            failure = _tell(text)
            if failure:
                status = f"{status}; unit {token.partition('=')[0]} not sent:{failure}"
            else:
                holdings_store.mark_unit_told(token, now=now, root=repo_root)
                status = f"{status}; unit {token.partition('=')[0]} told"
        # H6 readiness (Thomas 2026-10-09): told once, when the evidence first suffices; enables nothing.
        if result.get("readiness_alert"):
            failure = _tell(result["readiness_alert"])
            if failure:
                status = f"{status}; h6 readiness not sent:{failure}"
            else:
                holdings_store.mark_readiness_told(now=now, root=repo_root)
                status = f"{status}; h6 readiness told"
        # H6 exceptions (Thomas 2026-10-09; by exception since H6d-min): told once each; the token names
        # the set the message covers and is recorded only once the message was delivered.
        if result.get("exception_alert"):
            token, text = result["exception_alert"]
            failure = _tell(text)
            if failure:
                status = f"{status}; h6 exceptions not sent:{failure}"
            else:
                holdings_store.mark_exceptions_told(token, now=now, root=repo_root)
                status = f"{status}; h6 exceptions told"
        # Toss flows the quiet-window rule classified (Thomas 2026-10-26, F2): direction and count, told once.
        if result.get("rule_flow_alert"):
            token, text = result["rule_flow_alert"]
            failure = _tell(text)
            if failure:
                status = f"{status}; h6 rule flows not sent:{failure}"
            else:
                holdings_store.mark_rule_flows_told(token, now=now, root=repo_root)
                status = f"{status}; h6 rule flows told"
        # RB5 (Thomas 2026-10-26): the monthly band check, a count only, told once a month after delivery.
        if result.get("band_alert"):
            month, text = result["band_alert"]
            failure = _tell(text)
            if failure:
                status = f"{status}; band notice not sent:{failure}"
            else:
                holdings_store.mark_band_told(month, now=now, root=repo_root)
                status = f"{status}; band notice told"
        # G6-buy (Thomas 2026-10-26): Thomas's approved buy scenario, a step of its own after a refresh that
        # landed. It never raises into the fire; its notice is told after delivery like every holdings notice.
        sell_word: str | None = None          # what the month's sell check answered; None: not reached
        sell_error: str | None = None
        if status.startswith("holdings snapshot: refreshed"):
            try:
                invest = holdings_store.run_autoinvest(now=now, root=repo_root)
                if invest.get("status") not in ("none", "no_feed", "outside_session", "done_today", "waiting"):
                    status = f"{status}; autoinvest {invest['status']}"
                if invest.get("alert"):
                    token, text = invest["alert"]
                    failure = _tell(text)
                    if failure:
                        status = f"{status}; autoinvest not sent:{failure}"
                    else:
                        holdings_store.mark_autoinvest_told(token, now=now, root=repo_root)
                        status = f"{status}; autoinvest told"
            except Exception as exc:  # noqa: BLE001 — an order step must not stop scheduling
                status = f"{status}; autoinvest error:{getattr(exc, 'reason_code', type(exc).__name__)}"
            # G6 §2e (Thomas 2026-10-27): today's drafted scenario for Thomas to confirm. It orders nothing.
            try:
                draft = holdings_store.refresh_autoinvest_proposal(now=now, root=repo_root)
                if draft.get("status") == "drafted":
                    status = f"{status}; autoinvest proposal drafted"
                if draft.get("alert"):
                    token, text = draft["alert"]
                    failure = _tell(text)
                    if failure:
                        status = f"{status}; autoinvest proposal not sent:{failure}"
                    else:
                        holdings_store.mark_proposal_told(token, now=now, root=repo_root)
                        status = f"{status}; autoinvest proposal told"
            except Exception as exc:  # noqa: BLE001 — a draft must not stop scheduling
                status = f"{status}; autoinvest proposal error:{getattr(exc, 'reason_code', type(exc).__name__)}"
            # G6-sell (Thomas 2026-11-11): Thomas's confirmed sell scenario, then this month's draft. Both are
            # inert unless MVP_TOSS_ORDERS=buy_sell; neither raises into the fire.
            try:
                sell = holdings_store.run_autosell(now=now, root=repo_root)
                if sell.get("status") not in ("off", "none", "no_feed", "outside_session", "done_today", "waiting"):
                    status = f"{status}; autosell {sell['status']}"
                if sell.get("alert"):
                    token, text = sell["alert"]
                    failure = _tell(text)
                    if failure:
                        status = f"{status}; autosell not sent:{failure}"
                    else:
                        holdings_store.mark_autosell_told(token, now=now, root=repo_root)
                        status = f"{status}; autosell told"
            except Exception as exc:  # noqa: BLE001 — an order step must not stop scheduling
                status = f"{status}; autosell error:{getattr(exc, 'reason_code', type(exc).__name__)}"
            try:
                sell_draft = holdings_store.refresh_autosell_proposal(now=now, root=repo_root)
                sell_word = sell_draft.get("status")
                if sell_draft.get("status") == "drafted":
                    status = f"{status}; autosell proposal drafted"
                if sell_draft.get("alert"):
                    token, text = sell_draft["alert"]
                    failure = _tell(text)
                    if failure:
                        status = f"{status}; autosell proposal not sent:{failure}"
                    else:
                        holdings_store.mark_sell_proposal_told(token, now=now, root=repo_root)
                        status = f"{status}; autosell proposal told"
            except Exception as exc:  # noqa: BLE001 — a draft must not stop scheduling
                code = getattr(exc, "reason_code", type(exc).__name__)
                sell_error = None if sell_word is not None else code      # a later mark's failure is not the check's
                status = f"{status}; autosell proposal error:{code}"
        # The month's sell check, watched on every fire (Thomas 2026-12-28): one blocked past a trading day is told
        # once, with its reason. A fire whose refresh failed never reached the check, so this sits outside it.
        try:
            watched = holdings_store.watch_autosell_check(word=sell_word, error=sell_error, now=now, root=repo_root)
            if watched["blocked"]:
                status = f"{status}; autosell check blocked:{watched['blocked']}"
            if watched["alert"]:
                month, text = watched["alert"]
                failure = _tell(text)
                if failure:
                    status = f"{status}; autosell check not sent:{failure}"
                else:
                    holdings_store.mark_autosell_check_told(month, root=repo_root)
                    status = f"{status}; autosell check told"
        except Exception as exc:  # noqa: BLE001 — a watcher must not stop scheduling
            status = f"{status}; autosell check unwatched:{getattr(exc, 'reason_code', type(exc).__name__)}"
        # RB2'' (Thomas 2026-10-26): a new automatic candidate pick, or a manual one that stopped trading — counts.
        if result.get("candidate_alert"):
            token, text = result["candidate_alert"]
            failure = _tell(text)
            if failure:
                status = f"{status}; candidates not sent:{failure}"
            else:
                holdings_store.mark_candidates_told(token, now=now, root=repo_root)
                status = f"{status}; candidates told"
        # C7 PR-D (HOLDINGS_LEDGER_CHECKPOINT_V0.1.md §6): a ledger or state every writer refuses is judged
        # on its own, read-only, whatever refresh returned above — an early return still reaches this. Told
        # once per failure and once when it clears; the told file moves only after delivery, and a told
        # record that could not be written is said so, never counted as written.
        blocked = holdings_store.blocked_check(now=now, root=repo_root)
        if blocked.get("note"):
            status = f"{status}; h6 blocked {blocked['note']}"
        if blocked.get("alert") is not None:
            token, text = blocked["alert"]
            failure = _tell(text)
            if failure:
                status = f"{status}; h6 blocked not sent:{failure}"
            else:
                try:
                    if holdings_store.mark_blocked_told(token, now=now, root=repo_root):
                        status = f"{status}; h6 blocked told"
                    else:  # a later fire's record stands: this one is not written, the next fire re-judges
                        status = f"{status}; h6 blocked told not recorded:stale"
                except Exception as exc:  # noqa: BLE001 — the message went; the next fire offers it again
                    status = f"{status}; h6 blocked told not recorded:{type(exc).__name__}"
        return status
    if schedule.kind == KIND_FORWARD_COHORT:
        # ALLOW-tier venue read, and writes to the cohort's own store alone: no pool, no forward
        # book, no candidates, no orders. A context that fails costs that context (named in the
        # status line); a walk in which EVERY context failed fails the fire, so the failure
        # notifier says so once instead of a quiet line saying nothing moved.
        from .crypto import forward_cohort, forward_cohort_null, forward_trial

        frame_for = forward_cohort.memoized_frames(forward_cohort.collector_frames(repo_root, now=now))
        summary = forward_cohort.run_cohort_walk(repo_root, now=now, frame_for=frame_for)
        if summary["contexts"] and not summary["walked"]:
            raise SchedulerBlocked(
                "FORWARD_COHORT_WALK_FAILED",
                "no cohort context could be fetched: " + "; ".join(summary["failed"]),
            )
        line = forward_cohort.status_line(summary)
        # The null arm (2026-09-24) walks after the members, on the frames they fetched; its twins sit
        # in the same contexts. It measures the judge and moves nothing, so its failure is named on
        # the line and never fails the fire.
        parts = [line]
        try:
            nulls = forward_cohort_null.run_null_walk(repo_root, now=now, frame_for=frame_for)
        except MvpRuntimeError as exc:
            parts.append(f"nulls failed={exc.reason_code}")
        else:
            if nulls["members"]:
                parts.append(forward_cohort_null.status_line(nulls))
        # The hypothesis trials and their twins (HYPOTHESIS_TRIAL_V0.1, option C, PR3) walk last,
        # on the same memoized frames. Research like the null arm: a failure is named on the line
        # and never fails the fire, and the cohort's walk above never waits on them.
        # Two guards, so a damaged twin book is named as the twins' and never as the trials'.
        trials = nulls_of_trials = None
        try:
            trials = forward_trial.walk_trials(repo_root, now=now, frame_for=frame_for)
        except MvpRuntimeError as exc:
            parts.append(f"trials failed={exc.reason_code}")
        try:
            nulls_of_trials = forward_trial.walk_trial_nulls(repo_root, now=now, frame_for=frame_for)
        except MvpRuntimeError as exc:
            parts.append(f"trial_nulls failed={exc.reason_code}")
        if trials is not None and trials["members"]:
            parts.append(forward_trial.status_line(
                {"trials": trials, "nulls": nulls_of_trials or {}}))
        return " | ".join(parts)
    if schedule.kind == KIND_REPORT:
        # C13: render the read-only dashboard and push it to the ONE registered
        # operator chat. Pure reads + one notify — no gate of its own beyond the
        # channel's (selected at fire time, so a revoked telegram grant silently
        # degrades this to "rendered, not sent" rather than breaking the tick).
        # Delivery failure is reported in the status, never raised: a report that
        # cannot be sent must not stop the schedules behind it.
        from . import operator as operator_mod
        from .crypto.dashboard import build_status, render_status_text

        status = build_status(repo_root, now=now)
        text = render_status_text(status)
        try:
            channel = operator_mod.select_operator_channel(now=now, root=repo_root)
            operator_mod.notify_operator(channel, text, repo_root=repo_root)
        except MvpRuntimeError as exc:
            return f"report_rendered_not_sent:{exc.reason_code}"
        except Exception as exc:  # noqa: BLE001 — transport must not stop scheduling
            return f"report_rendered_not_sent:{type(exc).__name__}"
        warned = len(status.get("warnings") or [])
        return f"report_sent cycles={status.get('cycles_seen')} warnings={warned}"
    if schedule.kind == KIND_BLOG_VERIFY:
        # The lane is reached here and only here, by a function-local import (the core loads no domain module).
        from .blog import verify as blog_verify

        return blog_verify.fire(ledger, now=now)
    if schedule.kind == KIND_BLOG_ANALYZE:
        from .blog import analysis as blog_analysis

        return blog_analysis.fire(ledger, now=now)
    if schedule.kind == KIND_BLOG_KW_REPLAY:
        from .blog import kw_replay as blog_kw_replay

        return blog_kw_replay.fire(ledger, now=now)
    if schedule.kind == KIND_BLOG_FEEDBACK:
        from .blog import feedback as blog_feedback

        return blog_feedback.fire(ledger, now=now)
    if schedule.kind == KIND_BLOG_KW_DIRECT:
        from .blog import kw_direct as blog_kw_direct

        return blog_kw_direct.fire(ledger, now=now)
    if schedule.kind == KIND_BLOG_SLOT:
        from .blog import slot as blog_slot

        return blog_slot.fire(ledger, now=now)
    if schedule.kind == KIND_BLOG_INSTRUCTION:
        from .blog import instruction as blog_instruction

        return blog_instruction.fire(ledger, now=now)
    if schedule.kind == KIND_BLOG_WATCH:
        from .blog import watch as blog_watch

        return blog_watch.fire(ledger, now=now)
    if schedule.kind == KIND_MANAGEMENT_REPORT:
        # WMR-1: read the four sections (each fails on its own) and send them on the control bot.
        # Unlike KIND_REPORT, a send that fails RAISES: a weekly report that vanished quietly is
        # the gap this kind exists to close, so the failure goes to the existing failure alert.
        from . import management_report
        from . import operator as operator_mod
        from .approval_store import ApprovalStore
        from .control import ControlStore
        from .crypto.dashboard import build_status

        try:
            control_state = ControlStore.default(repo_root).load()
        except MvpRuntimeError:
            control_state = None
        from . import blog_department

        report = management_report.collect(
            now=now, ledger=ledger, schedules=ScheduleStore.default(repo_root),
            approval_store=ApprovalStore.default(repo_root), control_state=control_state,
            crypto_status=lambda: build_status(repo_root, now=now),
            blog=lambda: {**blog_department.observe(now=now),
                          "verification": blog_department.verification_summary(ledger, now=now),
                          "analysis": blog_department.analysis_summary(ledger, now=now),
                          "stages": blog_department.stages(ledger, now=now)},
        )
        # Stage 2: the department's week on the ledger, whether or not the message then goes out —
        # the observation is the evidence (D8), the message is its delivery. A record that cannot be
        # built or appended is named on the status line and costs the report nothing.
        blog_note = ""
        if report.get("blog") is not None and report["blog"]["ok"]:
            try:
                record = blog_department.build_record(report["blog"]["data"], now=now)
                ledger.append_records(record["observation_id"], {blog_department.RECORD_KIND: record})
                blog_note = f" blog_recorded={record['observation_id']}"
            except Exception as exc:  # noqa: BLE001 — a schema miss is not an MvpRuntimeError; neither may stop the report
                blog_note = f" blog_not_recorded:{getattr(exc, 'reason_code', None) or type(exc).__name__}"
        text = management_report.render(report)
        try:
            channel = operator_mod.select_control_channel()
            operator_mod.notify_operator(channel, text, repo_root=repo_root)
        except MvpRuntimeError as exc:
            raise SchedulerBlocked("MANAGEMENT_REPORT_NOT_SENT", f"the weekly report was not sent: {exc.reason_code}") from exc
        unread = sorted(k for k in ("lanes", "crypto", "approvals", "schedules", "feedback", "blog")
                        if report.get(k) is not None and not report[k]["ok"])
        return "management_report_sent" + (f" unreadable={','.join(unread)}" if unread else "") + blog_note
    if schedule.kind == KIND_CRYPTO:
        # Governed crypto cycles (C7). The collector and paper store are selected at
        # fire time through their Safety-Flag chokepoints, so a deleted grant is a
        # live revocation here exactly as everywhere else.
        #
        # The optional request field is "SYMBOL [TIMEFRAME]". With a symbol named, it
        # is an explicit operator override: one cycle for exactly that context. With
        # the request empty, the fire fans OUT over every context the pool trades (+
        # every open position) so no strategy is symbol-starved — the default that
        # actually covers the pool. Each sub-cycle rides the ledger on its own id.
        # The account snapshot the read door serves. Here and not in a maintenance kind
        # because this lane is the one holding the venue credentials — `scheduler-maint`
        # carries no `MVP_ACCOUNT_FEED` or `BINANCE_ACCOUNT_*`, so a snapshot written there
        # would be `configured: false` forever. Placed before the stall check on both paths:
        # a pipeline that has degraded twice running is precisely when an operator wants to
        # know the balance, and raising first would skip the refresh on exactly those fires.
        # `refresh_snapshot` never raises and is a no-op when not due.
        def _refresh_funds(line: str) -> str:
            from .crypto import account_store

            if not account_store.is_due(account_store.read_refresh_mark(repo_root), now):
                return line
            return f"{line} {account_store.refresh_snapshot(now=now, root=repo_root)}"

        # The venue contract sentinel (PR4a, Thomas decisions 43-44): about hourly (every fire while
        # the decided record refuses entries the next ask can let through: a FAIL, another contract
        # version, a budget symbol it does not name), asks the exchange whether what this runtime
        # assumes about it still holds. Here for the account refresh's reason — this lane holds the
        # venue keys — and after it, so the leverage check reads the snapshot as fresh as this lane
        # keeps it; after the cycles, so no entry, settlement or protective re-assert of this fire
        # waits on it. Handed the fire's own collector, so a fire the venue already rate limited asks
        # it nothing more. Never raises; a no-op when not due.
        def _refresh_venue_contract(line: str) -> str:
            from .crypto import venue_contract

            if not venue_contract.refresh_due(repo_root, now):
                return line
            return f"{line} {venue_contract.refresh_verification(collector=collector, now=now, root=repo_root)}"

        # The venue contract notice (PR4b-2): the doors refuse on the record quietly, so the fire tells
        # the operator once, on the edge — after this fire's own ask, so it says what the doors read
        # from here on. The breaker watch's posture: channel selected at fire time, a transport failure
        # reported and never raised, the told reading moved only once the message is delivered, and one
        # the channel did not take kept on the mark as undelivered, so the next message says it even when
        # the reading has returned by then.
        def _announce_venue_contract(line: str) -> str:
            result: dict[str, Any] = {}
            try:
                from . import operator as operator_mod
                from .crypto import venue_contract

                result = venue_contract.notice(repo_root, now=now)
                if not result["changed"]:
                    return line
                channel = operator_mod.select_operator_channel(now=now, root=repo_root)
                operator_mod.notify_operator(channel, result["text"], repo_root=repo_root)
            except Exception as exc:  # noqa: BLE001 — a notice must not stop the fire
                why = exc.reason_code if isinstance(exc, MvpRuntimeError) else type(exc).__name__
                if result.get("changed"):
                    try:
                        venue_contract.note_undelivered(result, root=repo_root)
                    except Exception as kept:  # noqa: BLE001 — told again only while the reading differs
                        return f"{line} venue contract notice not sent ({why}), not kept ({type(kept).__name__})"
                return f"{line} venue contract notice not sent ({why})"
            reading = (result.get("state") or {}).get("reading")
            try:
                venue_contract.write_notice_mark(result["state"], root=repo_root)
            except Exception as exc:  # noqa: BLE001 — sent; sent again every fire until it is marked
                return f"{line} venue contract notice sent ({reading}), mark not written ({type(exc).__name__})"
            return f"{line} venue contract notice sent ({reading})"

        from .crypto.cycle import (
            PIPELINE_STALLED,
            cycle_is_stalled,
            cycle_status_line,
            pool_cycle_is_stalled,
            pool_cycle_status_line,
            run_crypto_cycle,
            run_pool_cycle,
        )
        from .crypto.market_data import (
            PerRunFeedCache,
            select_liquidation_feed,
            select_market_data_collector,
        )
        from .crypto.paper import select_paper_store
        from .crypto.cooldown import CooldownMarkStore
        from .crypto.routing_marks import RoutingMarkStore

        # Wrapped for the length of THIS fire only. A fan-out asks the venue the same
        # symbol-scoped questions once per timeframe; the memo makes one cadence cost one
        # request without making any cycle read older data. Dropped when the fire ends.
        collector = PerRunFeedCache(select_market_data_collector(now=now, root=repo_root))
        store = select_paper_store(now=now, root=repo_root)
        liquidation_feed = PerRunFeedCache(select_liquidation_feed(now=now, root=repo_root))
        # Freshness marks — local per-machine bookkeeping (no gate of its own): a new
        # entry is evaluated at most once per closed candle per context, so one 15-min
        # fan-out schedule covers 15m/1h/4h/1d without re-entering coarse timeframes
        # every tick. Marks persist only when the paper store is live (dry run keeps
        # none), so this changes nothing for a dry-run cycle.
        routing_marks = RoutingMarkStore(repo_root)
        cooldown_marks = CooldownMarkStore(repo_root)

        parts = schedule.request.split()
        if parts and parts[0]:
            kwargs: dict[str, Any] = {"symbol": parts[0]}
            if len(parts) >= 2:
                kwargs["timeframe"] = parts[1]
            record = run_crypto_cycle(
                collector=collector, store=store, liquidation_feed=liquidation_feed,
                now=now, root=repo_root, routing_marks=routing_marks,
                cooldown_marks=cooldown_marks, **kwargs,
            )
            if ledger is not None:
                ledger.append_records(record["cycle_id"], {"crypto_cycle": record})
            status = _announce_venue_contract(_refresh_venue_contract(_refresh_funds(cycle_status_line(record))))
            if cycle_is_stalled(record, schedule.last_status):
                raise SchedulerBlocked(PIPELINE_STALLED, (
                    f"crypto pipeline has degraded for two consecutive fires; "
                    f"this one: {record.get('reason_codes')}. "
                    f"Previous status: {schedule.last_status!r}. {status}"
                ))
            return status

        summary = run_pool_cycle(
            collector=collector, store=store, liquidation_feed=liquidation_feed,
            now=now, root=repo_root, routing_marks=routing_marks,
            cooldown_marks=cooldown_marks,
        )
        if ledger is not None:
            for record in summary["cycles"]:
                ledger.append_records(record["cycle_id"], {"crypto_cycle": record})
        status = _announce_venue_contract(_refresh_venue_contract(_refresh_funds(pool_cycle_status_line(summary))))
        if pool_cycle_is_stalled(summary, schedule.last_status):
            raise SchedulerBlocked(PIPELINE_STALLED, (
                f"crypto pipeline has degraded across all contexts for two consecutive fires; "
                f"Previous status: {schedule.last_status!r}. {status}"
            ))
        return status
    if schedule.kind == KIND_FACTORY:
        # One factory run (C8): generate + backtest candidates over a deep candle
        # window, append them to the candidates store. ALLOW-tier record creation —
        # the factory can never touch the active pool (promotion is the operator
        # door). A degraded backend simply skips the run: candidates mined from no
        # data would be evidence-free noise. So would candidates mined from bars nobody
        # traded (Thomas 2026-11-26): a machine without the market-data opt-in is handed the
        # mock collector, a candidate record carries no data-source field, and no promotion
        # or cohort gate asks. The fire is the one place that still knows.
        from .crypto import feed_assembly as crypto_feed_assembly
        from .crypto import pool as crypto_pool
        from .crypto import positioning_store
        from .crypto.factory import run_factory
        from .crypto.market_data import (
            PeerCandleCache,
            collect_market_data,
            factory_candle_target,
            select_liquidation_feed,
            select_market_data_collector,
        )

        # **A comma in the symbol field names a COHORT** — see `parse_factory_request`.
        symbols, timeframe = parse_factory_request(schedule.request)
        symbol = symbols[0]
        collector = select_market_data_collector(now=now, root=repo_root)
        liquidation_feed = select_liquidation_feed(now=now, root=repo_root)
        # One cache for the fire, the same contract `run_pool_cycle` has always used: a pooled
        # mint is a fan-out, and its two context legs read series that do not depend on which
        # leg is asking. `attach_reference` reads the constant proxy once per leg — five asks
        # for one answer on a five-symbol cohort — and `attach_cross_section` pages the same
        # universe for every leg. Both at `factory_candle_target`, the deepest window this
        # runtime reads, which is why it is worth caching here and not merely tidy. Built here
        # and dropped when the fire ends, so no later fire can be served a stale bar.
        candle_cache = PeerCandleCache(collector)

        def _not_known_real(leg: Mapping[str, Any]) -> bool:
            # Anything but an explicit False skips: a snapshot that does not say is not real.
            return leg.get("is_synthetic") is not False

        def _mining_snapshot(for_symbol: str):
            """One fully-attached leg. Returns None when the venue is degraded for it.

            A leg whose bars are not known to be real comes back BARE: the caller skips the
            fire, and that leg's feeds are never read nor its vendor rows kept. One collector
            serves every leg, so in practice a skipped fire reads no feed at all; a cohort that
            mixed real and synthetic legs would have attached the real ones before it reached
            the synthetic one.
            """
            try:
                built, _ = collect_market_data(
                    for_symbol, timeframe, collector=collector, now=now,
                    limit=factory_candle_target(timeframe),
                )
            except ToolBlocked as exc:
                if exc.reason_code == "TOOL_ERROR":
                    return None
                raise
            if _not_known_real(built):
                return built
            # C9: the factory backtests on the same feed-enriched frame the router evaluates —
            # one feature source for backtest and live (the source rule). All five legs go
            # through `attach_mining_legs`, which is where that rule lives.
            crypto_feed_assembly.attach_mining_legs(
                built, collector=collector, timeframe=timeframe, now=now, root=repo_root,
                liquidation_feed=liquidation_feed, candle_target=factory_candle_target,
                candle_cache=candle_cache,
                # RESEARCH_SANDBOX step 3: the factory keeps the daily vendor rows it fetched.
                record_vendor_daily=True,
            )
            return built

        snapshot = _mining_snapshot(symbol)
        if snapshot is None:
            return "skipped_market_data_degraded"
        if _not_known_real(snapshot):
            return "skipped_market_data_synthetic"
        # **A leg that cannot be fetched cancels the pooled fire rather than shrinking it.** A
        # four-leg pool reporting `symbols: 5` is the wrong-number failure this file's guards
        # exist for, and a cohort that silently changes size between fires is not one context.
        cohort = []
        for other in symbols[1:]:
            leg = _mining_snapshot(other)
            if leg is None:
                return f"skipped_cohort_leg_degraded:{other}"
            if _not_known_real(leg):
                return "skipped_market_data_synthetic"
            cohort.append(leg)
        # The store's own answer to "can you cover the window the factory replays". Read here
        # rather than inside the factory because `run_factory` is pure. A store that cannot be
        # read at all reports not-eligible, which is the safe direction: no data, no family.
        # Every mined leg, not just the primary: a family gated on positioning must be
        # suppliable everywhere the pooled spec claims to trade, and `coverage_summary` already
        # takes the list.
        # Since 2026-10-03 coverage is necessary and not sufficient: `mint_eligible` also needs the
        # explicit decision (`positioning_store.MINTING_DECIDED`, R2 of the archive backfill), so a
        # backfilled store cannot mint a family by itself.
        positioning_eligible = positioning_store.mint_eligible(repo_root, symbols=symbols or [symbol])
        # The fetch above stayed in this process; the ~400s of pure compute leaves it (#705
        # remedy — see the factory-child section above `run_due`). The reads passed as inputs
        # (active pool, existing candidates) happen HERE, parent-side, so the child receives a
        # frozen view and touches no store. The occurrence's bracket stays open: `run_due`
        # sees :data:`STATUS_FACTORY_SPAWNED` and leaves the terminal event to
        # `_collect_factory_child` on the pass that finds the result.
        if run_id is None:
            raise SchedulerBlocked("FACTORY_RUN_ID_MISSING",
                                   "a factory fire needs its schedule_run_id to spool")
        existing_candidates = crypto_pool.read_candidates(repo_root)
        # Hypothesis trials (HYPOTHESIS_TRIAL_V0.1, option C): a COHORT fire also screens the
        # proposer's unscreened acceptances for its timeframe. Read here for the reason the store
        # is — the child is pure. A single-symbol fire is not asked (None), because a trial is
        # scored across the cohort and that fire has one leg. An unreadable ledger degrades to an
        # empty queue: trials are research, and a factory fire must not fail on them.
        trial_proposals = None
        closed_trials: frozenset[str] = frozenset()
        if cohort:
            from .crypto import factory as crypto_factory
            from .crypto import forward_trial
            from .crypto import proposer as crypto_proposer

            # Thomas's closes. They gate nothing since the cap on open trials went (2026-11-12);
            # the fire's trial block reports how many are open, and unreadable reads as none closed.
            try:
                closed_trials = forward_trial.closed_trial_ids(repo_root)
            except MvpRuntimeError:
                closed_trials = frozenset()
            trial_proposals = []
            if ledger is not None:
                window_start = timeutil.plus_minutes(
                    now, -abs(crypto_proposer.BACKLOG_WINDOW_DAYS) * 24 * 60)
                try:
                    trial_proposals = crypto_proposer.pending_trial_proposals(
                        ledger.iter_records_with_archive(
                            appended_since=window_start,
                            kinds=[crypto_proposer.PROPOSAL_LEDGER_KIND,
                                   crypto_proposer.FACTORY_LEDGER_KIND],
                        ),
                        timeframe=timeframe, now=now,
                        exclude_rule_hashes=crypto_factory.trial_source_hashes(existing_candidates),
                    )
                except MvpRuntimeError:
                    trial_proposals = []
        return _spawn_factory_child(
            run_factory,
            (snapshot,),
            dict(
                active_pool=crypto_pool.load_active_pool(repo_root),
                existing_candidates=existing_candidates,
                now=now,
                fusion_pairs=FACTORY_FUSION_PAIRS,
                positioning_eligible=positioning_eligible,
                cohort_snapshots=cohort or None,
                trial_proposals=trial_proposals,
                closed_trial_ids=closed_trials,
            ),
            run_id=run_id, schedule=schedule, repo_root=repo_root, now=now,
        )
    if schedule.kind == KIND_PROPOSER:
        # M4b: the LLM strategy-family proposer on a schedule — reversing the "manual CLI
        # only" decision, so it is gated on the unreviewed-backlog cap. Once too many
        # distinct accepted-but-uninstalled families are already waiting, a fire SKIPS
        # (audited via the returned status) instead of piling on more the reviewer cannot
        # keep up with; installing a family (Thomas's code change) clears it, and old
        # proposals age out of the window on their own. The per-run proposal cap
        # (MAX_PROPOSALS_PER_RUN) already bounds one fire. Two gated reads reuse existing
        # chokepoints (market data + the validator provider); a degraded backend skips the
        # fire rather than proposing over no candles. ALLOW-tier: the record installs nothing.
        from .crypto import feed_assembly as crypto_feed_assembly
        from .crypto import factory as crypto_factory
        from .crypto import proposer as crypto_proposer
        from .crypto.market_data import (
            collect_market_data,
            select_liquidation_feed,
            select_market_data_collector,
        )

        installed = [t.family for t in crypto_factory.TEMPLATES]
        # Archives included, because `BACKLOG_WINDOW_DAYS` is a SPAN and the active ledger's
        # horizon is a ROW COUNT. `iter_records` sees only the active file, so rotation was
        # silently deciding the window: measured 2026-08-08 on the live host, the documented
        # 30 days could see nine, four in-window proposal records having already rotated out,
        # and the backlog fell 15 -> 11 between 08-05 and 08-06 for that reason alone — a drop
        # that reads as families being installed and was the ledger being tidied. The error
        # direction is the bad one for a throttle: fewer counted, cap not reached, fires
        # proceed that the design meant to skip.
        window_start = timeutil.plus_minutes(
            now, -abs(crypto_proposer.BACKLOG_WINDOW_DAYS) * 24 * 60)
        # A malformed ledger must not stop the scheduler: an unreadable record stream
        # degrades to "backlog unknown = 0" (the fire proceeds) rather than failing closed —
        # the backlog cap is a courtesy throttle, not a safety gate. It says so on the status
        # line, though: a throttle that silently opened reads exactly like an empty backlog.
        #
        # `kinds=` names the only two kinds `_in_window_acceptances` reads. Unfiltered, this
        # parsed 30 days of every record kind under the records lock — measured 1,107 ms
        # against 164 ms filtered, with a concurrent risk-lane append waiting the difference.
        backlog_note = ""
        # One pass, used twice: the backlog count, and what the trial screens refused in the same
        # window — which the prompt is now told (prompt v2), so the model stops re-proposing a
        # family a screen already turned down. An unreadable ledger leaves that list empty, the
        # same degraded direction as the count: the fire proceeds, the prompt just says less.
        refused_seen: list[dict[str, Any]] = []
        try:
            backlog = crypto_proposer.count_unreviewed_backlog(
                crypto_proposer.noting_screen_refusals(
                    ledger.iter_records_with_archive(
                        appended_since=window_start,
                        kinds=[crypto_proposer.PROPOSAL_LEDGER_KIND,
                               crypto_proposer.FACTORY_LEDGER_KIND],
                    ) if ledger is not None else [],
                    refused_seen,
                ),
                installed, now=now,
            )
        except MvpRuntimeError as exc:
            backlog = 0
            backlog_note = f" backlog_unreadable={exc.reason_code}"
            refused_seen = []
        recent_refusals = crypto_proposer.clean_refusals(refused_seen)
        if backlog >= crypto_proposer.MAX_UNREVIEWED_BACKLOG:
            return f"skipped_backlog_full:{backlog}"

        parts = schedule.request.split()
        symbol = parts[0] if parts and parts[0] else "BTCUSDT"
        timeframe = parts[1] if len(parts) >= 2 else "1h"
        focus = parts[2] if len(parts) >= 3 else None
        collector = select_market_data_collector(now=now, root=repo_root)
        try:
            snapshot, _ = collect_market_data(symbol, timeframe, collector=collector, now=now)
        except ToolBlocked as exc:
            if exc.reason_code == "TOOL_ERROR":
                return "skipped_market_data_degraded"
            raise
        # The frame a proposal is JUDGED on has to be the frame a minted spec would be judged
        # on, and until now it was `collect_market_data` alone — OHLCV, nothing else. Measured
        # 2026-08-08 on a bare snapshot of this exact shape: **25 of the 56 mintable numeric
        # columns are None**, which is every funding, liquidation, open-interest, HTF, premium,
        # reference, cross-section and positioning column in the vocabulary.
        #
        # **NOT the taker columns**, and the exception is worth carrying because getting it
        # wrong is the easy mistake: `taker_buy_base` rides the same klines call as the candles,
        # so `taker_buy_ratio` / `taker_flow_*` are supplied on a bare frame. #621's first draft
        # measured a candle-archive snapshot, where that field is null because the DEX does not
        # send it, and concluded the taker families were starved. They are not —
        # `test_mvp_runtime_crypto_mining_frame` asserts it so the premise cannot be re-derived
        # from the wrong venue. Re-measured 2026-08-09 on the live collector: 0 of the 4 taker
        # columns are None on a bare Binance frame.
        #
        # `proposer.py`'s own docstring states the invariant this broke — the validator's
        # vocabulary "is a strict subset of the live feature row, so anything it accepts the row
        # can supply." True of the row the FACTORY builds; false of the one this block was
        # building. So the validator admitted a proposal naming `funding_zscore`, the backtest
        # scored it over a window where that column was None on every bar, and the proposal was
        # accepted with `closed_count: 0` and `expectancy: 0.0` — evidence that reads as "this
        # premise does not trade" when the truth is "this runtime did not supply the column."
        #
        # It is not a small share of the record: of the 26 accepted-but-uninstalled families in
        # the backlog, **22 score exactly zero trades, and 18 of those 22 name a column this
        # block did not supply.** The four that traded read price columns only. The four
        # zero-trade families starved by nothing — `macd_divergence_short`,
        # `taker_flow_mean_reversion`, `taker_flow_momentum`,
        # `volatility_expansion_breakout_long` — simply have tight or malformed conditions, and
        # two of them are taker families, which is the same draft error as above showing up in
        # the count. 18 of 22 is the correlation; 22 of 22 was never measured.
        #
        # `candle_target` is left None — the LIVE depths — because this block's base frame is
        # `collect_market_data`'s default window, not the factory's replay span. Legs pulled at
        # factory depth over a 120-bar frame would page data that the bar alignment then throws
        # away. That the proposal's backtest is therefore judged over a short window is a real
        # and separate question about the proposer's evidence depth; it is not this fix, and
        # widening it here would multiply the fire's request count for a reason nobody measured.
        crypto_feed_assembly.attach_mining_legs(
            snapshot, collector=collector, timeframe=timeframe, now=now, root=repo_root,
            liquidation_feed=select_liquidation_feed(now=now, root=repo_root),
        )
        # The model call runs in `pipeline-worker` (Phase 2 D6); the verdicts stay here,
        # beside the market frame they are computed from. What crosses is the family list and
        # the focus — `build_proposal_prompt` never read the snapshot, which is why this
        # needed neither a second market-data path nor a serialized frame.
        # The frame's timeframe, so the model is asked only for proposals this fire can score
        # (`evaluate_proposal` refuses any other since D-0).
        generation = delegate_proposal_generation(
            existing_families=installed, focus=focus, repo_root=repo_root,
            timeframe=snapshot.get("timeframe"), recent_refusals=recent_refusals,
            atr_bps=crypto_proposer.typical_atr_bps(snapshot),
        )
        record = crypto_proposer.assemble_proposal_record(
            snapshot, generation=generation, focus=focus, now=now,
        )
        if ledger is not None:
            ledger.append_records(record["proposal_id"], {crypto_proposer.PROPOSAL_LEDGER_KIND: record})
        return (f"proposed={record['accepted_count']}/{record['proposed_count']} "
                f"backlog={backlog} prop={record['proposal_id']}{backlog_note}")
    if schedule.kind == KIND_DATA_REVIEW:
        # Loop ① of the three review loops: a periodic, budgeted review of the pipeline's
        # DATA inputs (the M4b proposer posture applied one layer down). Deterministic
        # inventory — sources, mintable vocabulary, live feed status, per-timeframe paper
        # performance — plus one budgeted model call suggesting additional data worth
        # collecting. ALLOW-tier: the record installs and collects nothing; adding a
        # source stays a Thomas decision + a gated code change. The sheet is pushed to
        # the operator best-effort (the crypto_report delivery posture — a failed send
        # never fails the fire), and the record rides the ledger either way.
        from . import operator as operator_mod
        from .crypto import data_review as crypto_data_review
        from .crypto import pool as crypto_pool
        from .crypto.cycle import pool_cycle_contexts
        from .crypto.paper import read_outcomes

        try:
            # A bounded window over a stream, not a filtered copy of the whole ledger.
            # This is the shape `crypto/dashboard.py` was rewritten into after materializing
            # this same file OOM-killed the board; it needs 40 rows and the ledger is ~23 MB.
            window: deque[dict[str, Any]] = deque(maxlen=40)
            for row in (ledger.iter_records() if ledger is not None else []):
                if row.get("kind") == "crypto_cycle":
                    window.append(row)
            cycle_rows = list(window)
        except MvpRuntimeError:
            cycle_rows = []  # a malformed ledger degrades the inventory, never the fire
        try:
            outcomes = read_outcomes(repo_root)
        except MvpRuntimeError:
            outcomes = []
        inventory = crypto_data_review.build_data_inventory(
            cycle_rows, outcomes, contexts=pool_cycle_contexts(repo_root),
        )
        # The model call runs in `pipeline-worker`, not here (Phase 2 D5). Everything around
        # it stays: this process builds the inventory (pure state reads), appends the record,
        # sends the operator's sheet, and judges the stall. What crosses is one frame of
        # ~3 KB and what comes back is the record — so an LLM response is parsed in a process
        # that holds no venue key. See `delegate_data_review` for the failure posture.
        record = delegate_data_review(inventory, now=now, repo_root=repo_root)
        if ledger is not None:
            ledger.append_records(
                record["review_id"], {crypto_data_review.DATA_REVIEW_LEDGER_KIND: record})
        delivery = ""
        try:
            channel = operator_mod.select_operator_channel(now=now, root=repo_root)
            operator_mod.notify_operator(
                channel, crypto_data_review.format_review_report(record), repo_root=repo_root)
        except MvpRuntimeError as exc:
            delivery = f" sheet_not_sent:{exc.reason_code}"
        except Exception as exc:  # noqa: BLE001 — transport must not stop scheduling
            delivery = f" sheet_not_sent:{type(exc).__name__}"
        status = (f"data_review={record['accepted_count']}/{record['suggested_count']} "
                  f"review={record['review_id']}{delivery}")
        # After the ledger append and after the sheet, never before: the record is the
        # evidence and the sheet is the operator's copy, and raising first would cost both to
        # report the same failure less usefully.
        if crypto_data_review.review_loop_is_stalled(record, schedule.last_status):
            raise SchedulerBlocked(crypto_data_review.DATA_REVIEW_STALLED, (
                f"the data-gap review has produced nothing for two consecutive fires; "
                f"this one: {record.get('degraded_reason')}. Previous status: "
                f"{schedule.last_status!r}. {status}"
            ))
        return status
    if schedule.kind == KIND_CANDLE_ARCHIVE:
        # Read-only, and the archive feeds nothing — so this fire cannot change what the
        # runtime trades. What it can do is fail to keep a bar that will not be offered
        # again: at 15m the venue's window is 52 days deep and moving, so a pass that does
        # not run is a hole no later pass can fill.
        #
        # Off unless the archive's own env names the venue (`select_env_gated` — the second
        # env-only exception, argued where it is written). Not opted in, the selector returns
        # the inert collector — deliberately not the Mock, whose synthetic bars would be
        # indistinguishable from real ones a year later.
        #
        # **OFF and BROKEN are reported differently, and that distinction is the point.**
        # `_notify_status_change` alerts on a FAILED fire and on recovery from one; a summary
        # string is a COMPLETED fire and reaches nobody. Returning "blocked" for both states —
        # which this did until 2026-08-04 — meant an archive that stopped working announced it
        # only inside a completion nobody is told about, while the window it races kept
        # rolling. Off on purpose is quiet; on and not working RAISES, so the existing failure
        # alert carries it within one cadence.
        from .crypto import candle_archive
        from .crypto.market_data import HYPERLIQUID, select_candle_archive_collector

        collector = select_candle_archive_collector(now=now, root=repo_root)
        summary = candle_archive.run_candle_archive(
            collector, venue=HYPERLIQUID, now_ms=int(time.time() * 1000), root=repo_root,
        )
        if summary["blocked"]:
            if summary["reason_code"] == candle_archive.NOT_ENABLED_REASON:
                return "candle_archive=off"  # the normal disabled state, not an incident
            raise SchedulerBlocked("ARCHIVE_UNIVERSE_UNREADABLE", (
                f"candle archiving is on but could not read the universe: {summary['reason_code']}"
            ))
        if summary["books"] and summary["degraded"] == summary["books"]:
            # Enabled, the universe answered, and not one book did. That is an outage rather
            # than a slow day, and a silent one would cost exactly what this store exists to
            # prevent.
            raise SchedulerBlocked("ARCHIVE_ALL_BOOKS_DEGRADED", (
                f"candle archiving reached no book of {summary['books']}: "
                f"{', '.join(summary['degraded_sample'])}"
            ))
        if summary.get("rate_limited"):
            # A pass the venue cut short. This is NOT covered by the all-degraded check above
            # and that gap is the whole reason this branch exists: on 2026-08-04 the first real
            # pass lost 282 of 352 books to rate limiting and reported COMPLETED, because 282 is
            # not 352. A summary string reaches nobody, so an 80% loss announced itself only to
            # a log line — while the window it races kept rolling. Raising puts it on the
            # existing failure alert within one cadence, which is what "on and not working"
            # is supposed to do here.
            raise SchedulerBlocked("ARCHIVE_RATE_LIMITED", (
                f"candle archiving was rate limited after {summary['books']} books; "
                f"{summary['skipped']} not attempted, kept={summary['written']}"
            ))
        return (f"candle_archive symbols={summary['symbols']} books={summary['books']} "
                f"kept={summary['written']} degraded={summary['degraded']} "
                f"deferred={summary.get('deferred', 0)}")
    if schedule.kind != KIND_TASK:
        # Every branch above tests one kind, and this used to be a bare fall-through: a
        # schedule of ANY unrecognised kind ran the analysis pipeline below — a real model
        # call — with its `request` text as the prompt. `build_schedule` guards `KINDS` at
        # registration, so nothing could reach here while the code that wrote the store and
        # the code that read it were the same version. **Removing a kind is exactly when
        # they stop being.** The two live `pm_scan` rows were deleted with this change, but
        # a machine restored from an older state directory still has them, and on this code
        # the 2-minute one would have billed an LLM analysis of the string "watch" — quietly,
        # and reported as a normal COMPLETED fire. Refused by name instead: an unknown kind
        # is the fail-closed case this repo's own rule already covers.
        raise SchedulerBlocked(
            "UNKNOWN_KIND",
            f"schedule {schedule.schedule_id} names kind {schedule.kind!r}, which this "
            f"runtime does not execute; registrable kinds are {sorted(KINDS)}",
        )
    # KIND_TASK: run the request through the full pipeline as a scheduler-initiated task.
    entry = task_registry.record_submission(
        registry, request_text=schedule.request, origin="SCHEDULER",
        requester_id=f"mvp.scheduler:{schedule.schedule_id}", now=now,
    )
    result = executor(
        schedule.request, working_memory=working_memory,
        programization=programization,
        now=now, store=ledger, repo_root=repo_root, channel="scheduler", requester_type="scheduler",
        requester_id="mvp.scheduler", authenticated=True, source_ref=f"scheduler:{schedule.schedule_id}",
    )
    status = str(result.get("status", "UNKNOWN"))
    identity = result.get("records", {}).get("received_task", {}).get("identity", {})
    trace_id = identity.get("trace_id")
    # A scheduled run has no operator waiting on a send, so COMPLETED *is* its terminal:
    # the deliverable exists in the ledger and /result can re-render it on demand.
    task_registry.close_entry(
        registry, entry,
        status=task_registry.DELIVERED if status == "COMPLETED" else task_registry.BLOCKED,
        now=now, task_id=identity.get("task_id"), trace_id=trace_id,
        result_ref=f"ledger:{trace_id}" if trace_id else None,
        reason_code=None if status == "COMPLETED" else (result.get("block") or {}).get("reason_code", "BLOCKED"),
    )
    return status


# --- the factory fire leaves the pass (#705 remedy: process separation) ----------------------
#
# Approved Thomas 2026-08-17, as proposed (`docs/proposals/FACTORY_FIRE_PROCESS_SEPARATION_V0.1.md`
# §3): boundary = the parent keeps the fetch and stays the single writer; concurrency = 1;
# timeout = 900s; scope = `crypto_factory` only. The measured exposure: a ~400s lattice-era
# factory fire ran INSIDE the pass loop, so a RISK_KIND due mid-fire waited to the second the
# fire ended — four of the six days before this shipped, ~4 minutes each.
#
# Shape: the KIND_FACTORY handler still fetches (seconds) and then hands the pure
# `run_factory` call to a forked child that writes ONE result file and nothing else. The pass
# continues; every later pass first calls `_collect_factory_child`, which closes the occurrence
# bracket — the `started` event was written at claim, and the terminal `fired`/`failed` event
# is written here, same `schedule_run_id`, with the child's whole wall-time as `duration_ms`.
#
# Fail direction, all closed: a child that dies, times out (killed), or writes an unreadable
# result becomes a terminal `failed` with its reason; a scheduler restart finds the leftover
# spool meta with no registered child and fails it (`FACTORY_CHILD_ORPHANED`) — a spooled run
# is never resumed, because the parent that could vouch for it is gone. Candidates are appended
# only from a complete, well-formed result, so a partial child leaves no partial store.
#
# Where fork is unavailable (Windows CI — production is Linux), the child runs INLINE and the
# orchestration is identical; the pass-blocking remedy is simply not delivered there, which is
# the platform the exposure never existed on.
#
# The timeout lives here, not in `crypto/tunables.py`: that index is the crypto lane's own
# constants, and this one is core scheduler policy (§3-3 resolved this way on approval).
FACTORY_CHILD_TIMEOUT_SECONDS = 900.0
#: Spool under the per-machine state dir: `<run_id>.meta.json` (parent, at spawn) and
#: `<run_id>.result.json` (child, atomically). The meta file is the restart-survivable claim.
FACTORY_SPOOL_REL = ".runtime_governance_state/factory_spool"

# Where a factory child's failure MESSAGE goes (D-11 e2, plus review E-02..E-04).
# Why: docs/history/2026-10-16-factory-child-failure-type-only.md. Thomas confirmed e2 and those three on
# 2026-10-16 as a repository security implementation only — not an operational approval; under the crypto
# research pause it is the security-bug-fix exemption and changes no judgement. The child reports
# `"<type>: <message>"`, and the message is whatever the computation raised — a path, a value, a symbol.
# The failed status, which reaches the ledger, `last_status`, the operator alert, the service log and
# every door that reads them, carries the exception TYPE only (or UNKNOWN); the message is kept for the
# operator in one private file and nowhere else. No door's read serves it, and the operator reads it on
# the host only (E-01: an operator-only procedure, never through Claude, a door or an alert). Rows already
# in the ledger keep what they recorded (append-only, hashed per row): not rewritten.
FACTORY_CHILD_ERRORS_REL = ".runtime_governance_state/diagnostics/factory_child_errors.jsonl"
FACTORY_CHILD_ERROR_KEEP_CHARS = 2000
#: The fixed code the service log carries when the diagnostics row could not be written. It names the
#: occurrence, never the message; the occurrence's own status is unaffected (still failed).
FACTORY_CHILD_DIAGNOSTICS_UNAVAILABLE = "FACTORY_CHILD_DIAGNOSTICS_UNAVAILABLE"
#: The one failure string the PARENT writes itself (an unreadable result file). Every other failure string
#: comes from the child as `"<type>: <message>"`.
FACTORY_CHILD_CORRUPT_RESULT = "CORRUPT_RESULT"
# A Python class name as the child's `type(exc).__name__` writes it: ASCII, starts with a letter, at most
# 64 characters, and `\Z` so a trailing newline cannot ride along.
_EXCEPTION_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}\Z")


def factory_child_failure_status(error: object) -> str:
    """`failed:FACTORY_CHILD:<exception type>` from a child's `"<type>: <message>"`, else `…:UNKNOWN`.

    Only the text before the first `": "` can become the type, and only when it is a plain class name.
    A string with no `": "` separator is not something the child writes, so it is UNKNOWN — except the
    parent's own `CORRUPT_RESULT`. Empty, non-string, multi-line, control-character, non-ASCII,
    over-long or path-like heads are all UNKNOWN. The message never enters the status, and the
    `failed:` prefix every reader keys on is kept."""
    if error == FACTORY_CHILD_CORRUPT_RESULT:
        return f"failed:FACTORY_CHILD:{FACTORY_CHILD_CORRUPT_RESULT}"
    if not isinstance(error, str) or ": " not in error:
        return "failed:FACTORY_CHILD:UNKNOWN"
    head = error.split(": ", 1)[0]
    return f"failed:FACTORY_CHILD:{head if _EXCEPTION_TYPE.match(head) else 'UNKNOWN'}"


def factory_child_diagnostics_supported() -> bool:
    """Whether this platform can open the diagnostics file without following a link (POSIX: O_NOFOLLOW,
    O_DIRECTORY and `dir_fd`). Where it cannot, the row is not written — the status never depends on it."""
    return (hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY") and hasattr(os, "geteuid")
            and os.open in os.supports_dir_fd)


def _open_private(dir_fd: int | None, name: str | os.PathLike[str], flags: int, mode: int = 0o600) -> int:
    fd = os.open(name, flags | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), mode, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        want_dir = bool(flags & os.O_DIRECTORY)
        if ((stat.S_ISDIR(st.st_mode) if want_dir else stat.S_ISREG(st.st_mode)) is False
                or (not want_dir and st.st_nlink != 1)
                or st.st_uid != os.geteuid() or st.st_mode & 0o077):
            raise OSError("not a private file or directory of this process's user")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _append_diagnostics_row(path: Path, data: bytes) -> None:
    """Append one row to the private diagnostics file, or raise.

    The directory is created 0700 when absent and is never chmod-ed when present: an existing one that
    is a link, not ours, or open to group/other is refused, as is a file that is a link, not regular,
    hard-linked, not ours or open to group/other. Both are checked on the opened descriptor and the file
    is opened relative to the directory's descriptor, so nothing can be swapped in between. A short
    write is cut back to where it began."""
    if not factory_child_diagnostics_supported():
        raise OSError("this platform cannot open the diagnostics file without following a link")
    try:
        os.makedirs(path.parent, mode=0o700)
    except FileExistsError:
        pass
    dir_fd = _open_private(None, path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fd = _open_private(dir_fd, path.name,
                           os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NONBLOCK", 0))
    finally:
        os.close(dir_fd)
    try:
        start = os.fstat(fd).st_size
        try:
            if os.write(fd, data) != len(data):
                raise OSError("short write to the diagnostics file")
        except OSError:
            try:
                os.ftruncate(fd, start)
            except OSError:
                pass
            raise
    finally:
        os.close(fd)


def _record_factory_child_error(root: Path, *, schedule_id: str, run_id: str, error: object, now: str) -> bool:
    """Write the message to the operator's diagnostics file; True when the row landed.

    The broad catch is this function's own and nothing else's (review E-02): whatever goes wrong while
    writing a diagnostics row — an OSError, an encoding problem, a refused file — must not cost the
    occurrence its terminal event, and it never turns the failure into anything but a failure. The
    service log gets the fixed code FACTORY_CHILD_DIAGNOSTICS_UNAVAILABLE and the occurrence's ids, never
    the message. The row is JSON with `ensure_ascii`, so a lone surrogate or a control character in the
    message is escaped rather than breaking the write."""
    try:
        row = {"at": now, "schedule_id": schedule_id, "schedule_run_id": run_id,
               "error": str(error)[:FACTORY_CHILD_ERROR_KEEP_CHARS]}
        data = (json.dumps(row, ensure_ascii=True, sort_keys=True) + "\n").encode("ascii")
        _append_diagnostics_row(root / FACTORY_CHILD_ERRORS_REL, data)
        return True
    except Exception:  # noqa: BLE001 — scoped to the diagnostics write; see the docstring
        try:
            sys.stderr.write(f"{FACTORY_CHILD_DIAGNOSTICS_UNAVAILABLE} schedule_id={schedule_id} "
                             f"schedule_run_id={run_id}\n")
        except Exception:  # noqa: BLE001 — a closed stderr must not stop the terminal event either
            pass
        return False


#: `_execute`'s KIND_FACTORY branch returns this to say "spawned, bracket stays open".
STATUS_FACTORY_SPAWNED = "factory_child_spawned"
#: `last_status` while the child computes — replaced by the real status line at collect.
STATUS_FACTORY_RUNNING = "factory_child_running"

#: At most one child (§3-2). Module state on purpose: the deployment is one long-running
#: loop process, so this survives passes and dies with the process — exactly the lifetime
#: the spool meta file exists to outlive.
_factory_child: dict[str, Any] | None = None


def _factory_spool_dir(root: Path) -> Path:
    return root / FACTORY_SPOOL_REL


def factory_child_busy() -> bool:
    return _factory_child is not None


def factory_child_join(timeout_seconds: float) -> bool:
    """Wait for the running child (tests/ops). True when a result file exists afterwards."""
    child = _factory_child
    if child is None:
        return False
    process = child.get("process")
    if process is not None:
        process.join(timeout_seconds)
    return child["result_path"].exists()


def _reset_factory_child() -> None:
    """Drop the in-memory registration (tests). Kills a live child first — a reset that
    leaves the process running would let one test's child write into another's spool."""
    global _factory_child
    child = _factory_child
    if child is not None and child.get("process") is not None and child["process"].is_alive():
        child["process"].kill()
        child["process"].join(5)
    _factory_child = None


def _factory_child_main(fn: Callable[..., Mapping[str, Any]], args: tuple, kwargs: dict,
                        result_path: str, *, exit_after: bool) -> None:
    """The whole child: run the pure compute, write ONE file, touch nothing else.

    Runs forked (production) or inline (no-fork platforms); ``exit_after`` is True only in
    the forked child, where ``os._exit`` skips the inherited interpreter teardown — the
    parent's buffered handles must not be flushed a second time from a copy."""
    try:
        result = fn(*args, **kwargs)
        payload: dict[str, Any] = {"ok": True, "result": result}
    except BaseException as exc:  # noqa: BLE001 — the child's only job is to report, not raise
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    try:
        tmp = result_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, result_path)
    finally:
        if exit_after:
            os._exit(0)


def _spawn_factory_child(
    fn: Callable[..., Mapping[str, Any]], args: tuple, kwargs: dict, *,
    run_id: str, schedule: Schedule, repo_root: Path | None, now: str,
) -> str:
    """Register + spawn one factory child; returns :data:`STATUS_FACTORY_SPAWNED`.

    The meta file is written BEFORE the fork so a parent that dies immediately after still
    leaves a claim the next process can fail closed (`_fail_orphaned_factory_spool`)."""
    global _factory_child
    root = repo_root if repo_root is not None else _repo_root()
    spool = _factory_spool_dir(root)
    spool.mkdir(parents=True, exist_ok=True)
    meta_path = spool / f"{run_id}.meta.json"
    result_path = spool / f"{run_id}.result.json"
    meta = {
        "schedule_run_id": run_id,
        "schedule_id": schedule.schedule_id,
        "kind": schedule.kind,
        "spawned_at": now,
        "timeout_seconds": FACTORY_CHILD_TIMEOUT_SECONDS,
        "pid": None,
    }
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    process = None
    if "fork" in multiprocessing.get_all_start_methods():
        ctx = multiprocessing.get_context("fork")
        process = ctx.Process(
            target=_factory_child_main, args=(fn, args, kwargs, str(result_path)),
            kwargs={"exit_after": True}, daemon=False, name=f"factory-child-{run_id}",
        )
        process.start()
        meta["pid"] = process.pid
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    else:
        # No fork on this platform: run inline. Same events, same spool, same collect —
        # only the pass-blocking remedy is undelivered, on the platform that never had
        # the exposure (production is Linux).
        _factory_child_main(fn, args, kwargs, str(result_path), exit_after=False)
    _factory_child = {
        "run_id": run_id,
        "schedule": schedule,
        "previous_status": schedule.last_status,
        "process": process,
        "spawned_monotonic": time.monotonic(),
        "deadline_monotonic": time.monotonic() + FACTORY_CHILD_TIMEOUT_SECONDS,
        "meta_path": meta_path,
        "result_path": result_path,
        "root": root,
    }
    return STATUS_FACTORY_SPAWNED


def _factory_status_line(result: Mapping[str, Any]) -> str:
    # `generated=N/M` rather than `generated=N`: a fire that fell short of what it asked for
    # recorded the shortfall in the ledger and said nothing here, so the only operator-facing
    # number read as a quantity. `topup=` because `requested_count` grows by whatever fusion
    # left unspent, so `generated=8/8 fused=0` and `generated=4/4 fused=4` are both complete
    # fires and the denominator alone cannot say which. `ablated=`/`luck_filtered=` because
    # the lattice multiplies replays per hypothesis with no cadence change: this line is
    # where that spend and its yield are legible per fire.
    # `tilted=` is the part of `topup=` drawn from `factory.MINT_TILT_FAMILIES` (2026-10-25): the
    # tilt's check had to infer it from slot order because nothing outside the result carried it.
    # `trial=` only on a fire that was asked to screen (a cohort fire): minted:<family>,
    # refused:<n>, empty, or skipped:not_cohort.
    from .crypto.factory import trial_status

    trial = trial_status(result.get("trial"))
    return (f"generated={result['accepted_count']}/{result['requested_count']} "
            f"fused={result.get('fused_count', 0)} "
            f"topup={result.get('seeded_topup_count', 0)} "
            f"tilted={result.get('tilted_topup_count', 0)} "
            f"ablated={result.get('ablated_count', 0)} "
            f"luck_filtered={result.get('luck_filtered_count', 0)} "
            + (f"trial={trial} " if trial is not None else "")
            + f"gen={result['generation_id']}")


def _finish_factory_occurrence(
    store: ScheduleStore, schedule: Schedule, *, action: str, status: str, run_id: str,
    duration_ms: int, previous_status: str | None, ledger: Any, notifier: Any, now: str,
) -> dict[str, Any]:
    """Close one spawned occurrence's bracket: terminal event, last_status, notifier."""
    if ledger is not None:
        ledger.append_scheduler_event(_scheduler_event(
            action, schedule, now=now, status=status, run_id=run_id, duration_ms=duration_ms))
    store.record_result(schedule.schedule_id, last_run_at=now, last_status=status)
    if notifier is not None:
        _notify_status_change(notifier, schedule, previous_status=previous_status,
                              status=status, failed=(action == "failed"), now=now)
    return {"schedule_id": schedule.schedule_id, "action": action, "status": status,
            "schedule_run_id": run_id, "duration_ms": duration_ms}


def _fail_orphaned_factory_spool(
    store: ScheduleStore, *, ledger: Any, notifier: Any, now: str, root: Path,
) -> list[dict[str, Any]]:
    """A spool meta with no registered child is a fire whose parent died: fail it, never
    resume it — the child (if it still runs) is killed best-effort, and a result it may
    have written is discarded WITH the failure recorded, because nobody can vouch for a
    computation whose supervising process is gone."""
    spool = _factory_spool_dir(root)
    if not spool.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    by_id = {s.schedule_id: s for s in store.list()}
    for meta_path in sorted(spool.glob("*.meta.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
        pid = meta.get("pid")
        if pid:
            import signal
            try:
                os.kill(int(pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, ValueError):
                pass
        run_id = str(meta.get("schedule_run_id") or meta_path.stem.replace(".meta", ""))
        schedule = by_id.get(str(meta.get("schedule_id")))
        try:
            spawned = timeutil.parse_iso(str(meta.get("spawned_at")))
            duration_ms = max(0, int((timeutil.parse_iso(now) - spawned).total_seconds() * 1000))
        except (ValueError, TypeError):
            duration_ms = 0
        if schedule is not None:
            entries.append(_finish_factory_occurrence(
                store, schedule, action="failed", status="failed:FACTORY_CHILD_ORPHANED",
                run_id=run_id, duration_ms=duration_ms, previous_status=schedule.last_status,
                ledger=ledger, notifier=notifier, now=now))
        meta_path.unlink(missing_ok=True)
        result_path = meta_path.with_name(meta_path.name.replace(".meta.json", ".result.json"))
        result_path.unlink(missing_ok=True)
    # A result (or the child's half-written `.tmp`) whose meta is already gone — a parent that died
    # between the two unlinks, or a child that finished after both. Nothing claims it, and it may hold
    # a failure message (e-4): deleted unread. A live child always has its meta, so this never
    # touches one.
    for leftover in sorted([*spool.glob("*.result.json"), *spool.glob("*.result.json.tmp")]):
        stem = leftover.name.split(".result.json", 1)[0]
        if not (spool / f"{stem}.meta.json").exists():
            leftover.unlink(missing_ok=True)
    return entries


def _collect_factory_child(
    store: ScheduleStore, *, ledger: Any, notifier: Any, now: str, repo_root: Path | None,
) -> list[dict[str, Any]]:
    """The pass-start check (a few ms): collect a finished child, or fail a dead/late one.

    Runs regardless of the kill switch: collecting is bookkeeping of an occurrence that was
    already authorized and claimed — ALLOW-tier record creation, no orders — and skipping it
    would leave the bracket open and the child's work unaccounted either way."""
    global _factory_child
    root = repo_root if repo_root is not None else _repo_root()
    child = _factory_child
    if child is None:
        return _fail_orphaned_factory_spool(store, ledger=ledger, notifier=notifier,
                                            now=now, root=root)
    if child["root"] != root:
        # A different store context (only tests construct this): not ours to collect.
        return []
    process = child.get("process")
    action: str | None = None
    status = ""
    result: Mapping[str, Any] | None = None
    if child["result_path"].exists():
        try:
            payload = json.loads(child["result_path"].read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = {"ok": False, "error": FACTORY_CHILD_CORRUPT_RESULT}
        if payload.get("ok") and isinstance(payload.get("result"), Mapping):
            action, result = "fired", payload["result"]
        else:
            action = "failed"
            status = factory_child_failure_status(payload.get("error"))
            _record_factory_child_error(root, schedule_id=child["schedule"].schedule_id,
                                        run_id=str(child.get("run_id") or ""), error=payload.get("error"), now=now)
    elif process is None or not process.is_alive():
        exit_code = getattr(process, "exitcode", None)
        action = "failed"
        status = f"failed:FACTORY_CHILD_DIED:exit={exit_code}"
    elif time.monotonic() > child["deadline_monotonic"]:
        process.kill()
        process.join(5)
        action = "failed"
        status = "failed:FACTORY_CHILD_TIMEOUT"
    else:
        return []  # still computing; check again next pass

    if action == "fired" and result is not None:
        # The writes the synchronous handler used to do, in the same order, same process
        # (the parent): the single-writer invariant is a property of WHO runs this, and it
        # is still only ever the scheduler.
        from .crypto import pool as crypto_pool
        crypto_pool.append_candidates(result["candidates"], root=root)
        if ledger is not None:
            ledger.append_records(result["generation_id"], {"crypto_factory": result})
        status = _factory_status_line(result)
    duration_ms = int((time.monotonic() - child["spawned_monotonic"]) * 1000)
    entry = _finish_factory_occurrence(
        store, child["schedule"], action=action or "failed", status=status,
        run_id=child["run_id"], duration_ms=duration_ms,
        previous_status=child["previous_status"], ledger=ledger, notifier=notifier, now=now)
    if process is not None:
        process.join(0)
    child["meta_path"].unlink(missing_ok=True)
    child["result_path"].unlink(missing_ok=True)
    _factory_child = None
    return [entry]


def run_due(
    store: ScheduleStore,
    *,
    now: str,
    control_store: ControlStore | None = None,
    ledger: LedgerStore | None = None,
    working_memory: WorkingMemoryStore | None = None,
    programization: Any | None = None,
    repo_root: Path | None = None,
    executor: Callable[..., dict[str, Any]] = delegate_analysis_task,
    notifier: Callable[[str, str], None] | None = None,
    registry: Any = None,
    kinds: frozenset[str] | None = None,
    fire_guard: Callable[[Schedule, str], AbstractContextManager[Any]] | None = None,
) -> dict[str, Any]:
    """Fire every enabled schedule whose ``next_run_at`` is at or before ``now``. Kill-switch bound.

    ``fire_guard(schedule, run_id)``, when given, returns a context manager entered around each
    executed fire — the lane's BUSY mark on its heartbeat (`RISK_LANE_WATCHDOG_V0.1.md`). Its exit
    runs whether the fire returns or raises. It must not raise itself: a guard is an observer, and
    an exception from it would be recorded as the fire's own failure.

    While the runtime is PAUSED/KILLED (per ``control_store``), each due schedule is skipped and
    recorded; its ``next_run_at`` still advances so a kill drops the occurrence instead of queueing
    a burst. The control state is re-read **before each fire**, not once per batch: a schedule can
    hold the tick for minutes (a full pipeline run), and a kill issued mid-batch must stop the
    schedules behind it, not just the next tick. When no ``control_store`` is injected, the
    per-machine one under ``repo_root`` is used — absent state means ACTIVE, but the check never
    silently defaults to allowed (the old ``else True`` was the fail-open direction). Executed
    schedules run sequentially (overlap-safe). Returns a summary ``{fired, skipped, failed,
    results}``. Fail-closed on an unreadable schedule store. A fire that RAISES is recorded —
    durable "failed" scheduler event + ``last_status`` — and the loop continues to the next
    schedule: one bad fire must neither kill the tick process (it schedules every other kind
    too) nor vanish untraced. Occurrences stay at-most-once by design (the claim precedes the
    execute); what changed is that a lost fire is now a *recorded* failure, never silence.
    With a ``notifier`` injected, a schedule that STARTS failing or recovers also notifies the
    operator — transitions only, the notifier de-dups and reports its own failures. The ledger
    event remains the record of truth, so a dropped alert loses no evidence.

    Each executed occurrence is bracketed on the ledger: a ``started`` event before the work
    and exactly one terminal event (``fired``/``failed``) after, sharing a ``schedule_run_id``
    and carrying the measured ``duration_ms``. A process killed mid-fire leaves the start
    unpaired — ``find_abandoned_runs`` recovers it on the next startup, which is the only
    place that can, since a dead process records nothing itself.

    The batch snapshot below is for iteration only. Every state change goes through the
    store's per-schedule, locked operations (``claim_due`` / ``record_result``) against the
    file's CURRENT content — the old pattern kept mutating the stale snapshot and
    ``replace_all``-ing it back, which silently reverted an operator's concurrent
    disable/remove and kept the schedule firing with no trace.

    **Order and budget.** Due schedules run risk kinds first (``RISK_KINDS``), then the rest in
    store order; and once a pass has spent ``MAINTENANCE_PASS_BUDGET_SECONDS`` it stops *starting*
    non-risk fires. A deferred occurrence is **not** claimed, so it stays due and the next pass
    runs it — deferral slips a cadence by one tick, it never drops an occurrence (unlike the
    kill-switch skip, which claims and drops by design). It is returned as ``deferred`` in the
    summary **and written to the ledger as an ``ACTION_DEFERRED`` event**, so a bounded pass
    survives the container it happened in — the summary and the CLI's per-result line do not.
    A fire already running is never
    interrupted, so the guarantee is that at most ONE maintenance fire can precede a due risk
    kind — see ``RISK_KINDS`` for the measurement that motivated it. A ``crypto_factory``
    fire no longer even holds the pass for its compute: the fetch runs here (seconds), the
    pure ``run_factory`` call leaves for a child process, and a later pass collects it at
    the top — the factory-child section above `run_due` is the contract.

    **Lanes.** With ``kinds`` set (the lane split, `SCHEDULER_LANE_SPLIT_V0.1`), only
    schedules of those kinds are visible to this pass at all: everything else is neither
    fired, skipped, nor deferred — it is left due, untouched and unrecorded, because it
    belongs to the other lane's process. That reach extends to the kill-switch branch (a
    kill in the risk lane must not claim-and-drop maintenance occurrences the maintenance
    lane would have dropped itself) and to the factory-child collect (see the gate below).
    ``None`` — the default — is the whole schedule set, exactly as before lanes existed."""
    schedules = store.list()
    if control_store is None:
        control_store = ControlStore(repo_root if repo_root is not None else _repo_root())

    fired = 0
    skipped = 0
    failed = 0
    deferred = 0
    spawned = 0
    results: list[dict[str, Any]] = []

    # A spawned factory child from an earlier pass is collected FIRST (a few ms): its
    # terminal event closes the bracket its own pass left open, and an orphaned spool from
    # a dead process fails closed here. See the factory-child section above.
    #
    # Gated on the lane owning KIND_FACTORY, and the gate is load-bearing rather than an
    # optimization: `_collect_factory_child` with no registered child treats every spool
    # meta as an orphan whose parent died — kills the pid, fails the occurrence, deletes
    # the spool. The risk-lane process NEVER has a registered child (it cannot spawn one),
    # so without this gate its every pass would execute the maintenance lane's live child
    # as that recovery: a false `failed:FACTORY_CHILD_ORPHANED` for a fire whose parent is
    # alive next door. Orphan recovery stays exactly as safe as before — the lane that can
    # spawn a child is the lane that survives to fail its spool.
    if kinds is None or KIND_FACTORY in kinds:
        for entry in _collect_factory_child(store, ledger=ledger, notifier=notifier,
                                            now=now, repo_root=repo_root):
            if entry["action"] == "fired":
                fired += 1
            else:
                failed += 1
            results.append(entry)

    # Risk kinds first, then everything else in store order. Within a pass this changes nothing
    # about WHICH fires happen — the same set is due — only the order, so a risk kind sharing a
    # due time no longer waits behind maintenance. `sorted` is stable, so the store's own order
    # survives inside each group and a schedule cannot change its position by being re-saved.
    # The lane filter sits here, before the loop, so the other lane's schedules are invisible
    # to every branch below — including the kill-switch skip, which claims and DROPS.
    due = [s for s in schedules
           if s.enabled and s.next_run_at <= now and (kinds is None or s.kind in kinds)]
    due.sort(key=lambda s: 0 if s.kind in RISK_KINDS else 1)
    pass_started = time.monotonic()

    for schedule in due:
        if not control_store.load().execution_allowed:
            # kill_blocks: scheduler_execution — skip, drop the occurrence, advance cadence.
            if store.claim_due(schedule.schedule_id, now=now) is None:
                continue                    # removed/disabled meanwhile: nothing to skip
            skipped += 1
            status = "skipped_not_active"
            if ledger is not None:
                ledger.append_scheduler_event(_scheduler_event("skipped", schedule, now=now, status=status))
            results.append({"schedule_id": schedule.schedule_id, "action": "skipped", "status": status})
            continue

        # Budget: stop STARTING non-risk fires once this pass has spent its allowance.
        #
        # The occurrence is deliberately NOT claimed, and that is what separates this from the
        # kill-switch branch directly above, which claims and *drops*. Leaving it unclaimed leaves
        # it due, so the next pass — 30s later — runs it. Nothing is lost and no cadence is
        # skipped; the fire slips by a tick. Claiming here would silently discard maintenance
        # occurrences, which is the failure mode a budget must not introduce.
        #
        # After the kill-switch check on purpose: a halted runtime must still drop its due
        # occurrences exactly as before, so the budget cannot change what a kill does.
        # **And it is recorded on the ledger, like every other outcome of a due schedule.**
        # It was not, and the omission was mine: a deferral reached `results` (so the CLI's
        # per-result line prints it) and the run summary (so the tick line counts it), and
        # neither of those outlives the container. `docker-compose.yml` caps the service log at
        # 10m x 3 and a recreation discards it outright, which on this host happens several
        # times a day. Measured 2026-08-06: answering "how often does the budget bind?" — the
        # question that decides whether 60s is the right number — could only be done from
        # `docker logs`, and only for the current container's lifetime.
        #
        # No `run_id`, exactly like the kill-switch skip above, and that is load-bearing rather
        # than incidental: `find_abandoned_runs` pairs `started` against terminal events **by
        # `schedule_run_id`** and ignores every event without one. A deferral claims nothing and
        # starts nothing, so it must not carry a run id — with one it would be an unpaired
        # `started`-less row in a scan built to notice exactly that shape.
        #
        # Per schedule rather than per pass, which is the `skipped` precedent, and it composes:
        # grouping these by `created_at` gives passes-that-bound, which is the number to tune on.
        # The property that differs from `skipped` and is worth knowing before reading a count:
        # `skipped` claims and drops, so it appears once per occurrence, while a deferral leaves
        # the schedule due — so a schedule behind a long burst is deferred again on each pass
        # until it runs, and N rows mean N passes it waited, not N occurrences it lost.
        #
        # The row carries what the pass had SPENT and the budget it was spending against,
        # because the count alone does not settle the number it exists to tune. A pass that
        # bound at 61s and one that bound at 600s produce the same row otherwise, and they
        # argue opposite things: the first says 60 sits on the boundary and a larger value
        # would stop binding, the second says one fire is longer than any budget worth setting
        # and the number is not the lever. `pass_budget_ms` is recorded rather than assumed
        # from the constant, so raising it later does not silently re-scale the rows written
        # under the old one — the same reason `mutation_event` carries `previously_enabled`.
        #
        # Nested rather than one condition only so `elapsed` can be named: the clock is still
        # read for the kinds the budget can act on and no others, as the short-circuit did.
        # Membership, not absence: an unclassified kind is never deferred rather than always
        # deferrable. See `MAINTENANCE_KINDS` for why that direction is the recoverable one.
        if schedule.kind in MAINTENANCE_KINDS:
            elapsed = time.monotonic() - pass_started
            if elapsed > MAINTENANCE_PASS_BUDGET_SECONDS:
                deferred += 1
                status = "deferred_pass_budget"
                if ledger is not None:
                    ledger.append_scheduler_event(_scheduler_event(
                        ACTION_DEFERRED, schedule, now=now, status=status,
                        pass_elapsed_ms=int(elapsed * 1000),
                        pass_budget_ms=int(MAINTENANCE_PASS_BUDGET_SECONDS * 1000)))
                results.append({"schedule_id": schedule.schedule_id, "action": ACTION_DEFERRED,
                                "status": status})
                continue

        # Concurrency 1 for factory children (§3-2 of the process-separation approval):
        # while one child computes, another due factory fire is DEFERRED — unclaimed, like
        # the budget deferral above, so the occurrence stays due and runs after the collect.
        # The morning's factory schedules serialize exactly as they did when they ran
        # inline; what changed is that the pass never waits with them.
        if schedule.kind == KIND_FACTORY and factory_child_busy():
            deferred += 1
            status = "deferred_factory_child_running"
            if ledger is not None:
                ledger.append_scheduler_event(_scheduler_event(
                    ACTION_DEFERRED, schedule, now=now, status=status))
            results.append({"schedule_id": schedule.schedule_id, "action": ACTION_DEFERRED,
                            "status": status})
            continue

        # Claim the occurrence durably BEFORE executing (at-most-once: a crash drops the
        # occurrence, never doubles it). claim_due re-checks the current state under the
        # store lock, so an operator disable/remove that landed after the snapshot wins
        # here instead of being run anyway.
        claimed = store.claim_due(schedule.schedule_id, now=now)
        if claimed is None:
            continue

        # One bad fire must not kill the tick loop (it schedules every OTHER kind
        # too) or vanish without a trace: the occurrence is already claimed
        # (at-most-once), so the honest record of a raised fire is a durable
        # "failed" event + last_status, not a dead process with nothing written.
        # KeyboardInterrupt/SystemExit still propagate (Exception excludes them).
        # Record that this occurrence STARTED, before any work happens. Written first on
        # purpose: if this append fails the loop dies having run nothing unrecorded, and
        # if the PROCESS dies mid-fire this orphaned event is the only evidence the
        # occurrence was ever attempted (find_abandoned_runs pairs it up next startup).
        run_id = schedule_run_id(claimed, claimed_at=now)
        if claimed.expires_at is not None and claimed.expires_at <= now:
            # P09: a delegated schedule past its validity ends here — disabled and recorded,
            # never fired. The claim already advanced next_run_at, so nothing re-fires it.
            previous = store.set_enabled(claimed.schedule_id, False)
            if ledger is not None and previous is not None:
                ledger.append_scheduler_event(mutation_event(
                    ACTION_EXPIRED, replace(previous, enabled=False), now=now, previously_enabled=previous.enabled))
            results.append({"schedule_id": claimed.schedule_id, "action": ACTION_EXPIRED, "status": "disabled"})
            continue
        if ledger is not None:
            ledger.append_scheduler_event(
                _scheduler_event(ACTION_STARTED, claimed, now=now, status="running", run_id=run_id))

        previous_status = claimed.last_status
        started_at = time.monotonic()
        try:
            with (fire_guard(claimed, run_id) if fire_guard is not None else nullcontext()):
                status = _execute(claimed, now=now, ledger=ledger, working_memory=working_memory,
                                  programization=programization, registry=registry,
                                  repo_root=repo_root, executor=executor, run_id=run_id)
            if claimed.kind == KIND_FACTORY and status == STATUS_FACTORY_SPAWNED:
                # The bracket stays open on purpose: the terminal event belongs to the pass
                # that collects the child (`_collect_factory_child`), under this same
                # run_id, with the child's whole wall-time as its duration.
                spawned += 1
                store.record_result(claimed.schedule_id, last_run_at=now,
                                    last_status=STATUS_FACTORY_RUNNING)
                results.append({"schedule_id": claimed.schedule_id, "action": "spawned",
                                "status": STATUS_FACTORY_RUNNING, "schedule_run_id": run_id})
                continue
            action = "fired"
            fired += 1
        except MvpRuntimeError as exc:
            status = f"failed:{exc.reason_code}"
            action = "failed"
            failed += 1
        except Exception as exc:  # noqa: BLE001 — recorded, never swallowed
            status = f"failed:UNEXPECTED:{type(exc).__name__}"
            action = "failed"
            failed += 1
        duration_ms = int((time.monotonic() - started_at) * 1000)
        if ledger is not None:
            ledger.append_scheduler_event(_scheduler_event(
                action, claimed, now=now, status=status, run_id=run_id, duration_ms=duration_ms))
        store.record_result(claimed.schedule_id, last_run_at=now, last_status=status)
        results.append({"schedule_id": claimed.schedule_id, "action": action, "status": status,
                        "schedule_run_id": run_id, "duration_ms": duration_ms})
        if notifier is not None:
            _notify_status_change(notifier, claimed, previous_status=previous_status,
                                  status=status, failed=(action == "failed"), now=now)

    return {"fired": fired, "skipped": skipped, "failed": failed, "deferred": deferred,
            "spawned": spawned, "results": results}
