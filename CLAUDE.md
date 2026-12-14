# CLAUDE.md — Thomas Agent

Rules for working in this repo. This file states **rules, not status** — for status see
the authority table below.

## What this project is

A governance-first autonomous agent. **Strong governance core, policy-thin deterministic
runtime**: behavior is defined by contracts (YAML/Markdown + closed JSON Schemas); the runtime
only executes validated inputs in order. Nothing is active until an explicit, versioned,
audited approval turns it on.

"Thin" is a claim about **policy, not size**. The domain packages have outgrown the core and
keep growing while the kernel does not move (§G of `docs/REMAINING_WORK.md` re-measures this —
and has already priced and declined restructuring, so do not "fix" the growth; the one exception is
crypto PR7, directive work since 2026-09-21, split step by step under a layer test and a record
comparison). What keeps the
core thin while lanes grow, stated as rules:

- A domain package (`crypto/`) is an **application of the core's chokepoints**
  (PermissionDecision, Safety-Flag Gate, audit chain — `docs/ACTIVE_ARCHITECTURE.md`), never a
  parallel runtime.
- The core import graph loads **zero** domain modules. A domain package appears at module
  level only in its own door modules (today none — the knowledge door left with its lane, 2026-10-25); everywhere else the core
  dispatches into a lane with function-local imports at the dispatch sites (`scheduler.py`,
  `domain_console.py`). `tests/test_mvp_runtime_domain_isolation.py` pins both properties;
  widening the door list is a decision to record there, not a convenience.
- A lane earns its size with evidence or is removed **whole** (`predmarket/`, 2026-08-02, and
  `knowledge/` with the assistant's doors, 2026-10-25, are the precedents). Lanes are removable units, never core accretion.

## Guardrails (do not violate without explicit Thomas approval)

- **Reuse first.** No new Contract / Schema / Registry / Gate unless an existing owner truly
  can't express it. One concept = one authority = one source of truth. The canonical registry
  resolver is `runtime/registry_resolution.py`.
- **Fail-closed.** Missing / uncertain / hash-mismatch / authority-conflict → BLOCK, never
  guess. Every failure path raises a typed error with a stable `reason_code`.
- **Never modify `runtime/read_only_kernel/`.** Build in `runtime/mvp_runtime/`; import kernel
  modules (`integrity`, `schema_validation`, `audit`, …) as libraries.
- **Records must satisfy their closed schema** (`additionalProperties: false`). Validate every
  record you produce; the schema is authoritative.
- **Secrets are metadata-only.** Never store/log/audit secret values.
  `execution_budget.cost_currency` is a 3-letter code, never null.
- **Safety flags are OFF, enforced in code — and the environment is the gate.** Enabling a
  `model_invocation` / `network_access` capability needs Thomas approval + a versioned
  governance update + audit; a passing test is never an approval for the next capability.
  Every gated capability opens on its **environment opt-in alone** (Thomas 2026-08-10):
  selection goes through `safety_gate.select_env_gated(...)` (or its `_chain` / `_optional`
  variants), which constructs the capable implementation only behind the opt-in and hands it
  its `Authorization`; every egress re-check re-reads the env var. Revoking a capability means
  unsetting the var and **restarting the container**. An unset/unknown value selects the inert
  default, and an unknown or duplicate chain member fails the whole chain closed.
  `test_the_env_only_gate_has_exactly_the_capabilities_thomas_named` pins both directions — zero
  callers of the retired grant selectors, and an exact enumeration of the env-gated call sites —
  so a new capability cannot ship ungoverned. Every opt-in var is stripped per-test in
  `tests/conftest.py` (`_GATE_ENV_VARS`), floor-checked by
  `test_the_suite_isolates_every_gate_opt_in_env_var`. Leftover `safety_flag_activations/*.json`
  files are inert (delete freely, as uid 10001). Mechanics: `runtime/mvp_runtime/safety_gate.py`;
  why the per-machine grants were retired and what that gave up: `docs/BUILD_HISTORY.md`.
- **Claude does not touch the live money path.** The crypto stack can place a real order.
  Claude does not run it, does not handle keys, does not enable live trading. The same holds for the
  Toss buy path (G6-buy, Thomas 2026-10-26) and the Toss sell path (G6-sell, Thomas 2026-11-11): Claude never
  sets `MVP_TOSS_ORDERS` (`buy_only` or `buy_sell`) and never runs `holdings_board --autoinvest-approve`,
  `--autoinvest-status`, `--autosell-approve` or `--autosell-status`.
- **Claude reads the holdings lane only through two outward surfaces.** The one table,
  `docker exec thomas-scheduler python -m scripts.holdings_board` (or `--json`), which only Thomas's terminal
  can run since C6b; and the Claude read door's `holdings_status` (`python3 scripts/claude_read.py
  holdings_status`): snapshot freshness and the H6 readiness checks by name and state, counts and
  `toss_needs`, and the H6b unit shadow's state and counts, never an amount or NAV/unit (contract v1.2;
  HOLDINGS_STATUS_READ_AND_AUTO_FLOWS R1/R2, Thomas 2026-10-26; H6B_UNIT_SHADOW S5, Thomas 2026-10-28).
  Those check states are operational state, not the H3 table. Never open
  `.runtime_governance_state/holdings/` directly, and never run `holdings_board --full`,
  `--local`, `--unclassified`, `--classify`/`--unclassify`, `--reset-peak`,
  `--cash-flow-cutover`, `--flows`, `--resolve`, `--semantics-epoch`, `--carry-evidence`, `--rebalance`,
  `--approve-candidates` or `--tax-kind`.
  Those are Thomas's, in his own terminal, and so is `scripts.rebalance_candidates` (raw Toss market data, RB2'). The local files name holdings and carry per-wallet and sub-class breakdowns; H3
  (`holdings/disclosure.py`) lets exactly one table leave the process, and a model prompt is a way out.
  Never report a breakdown from which one instrument's share follows.
  `.claude/hooks/guard-local-only.sh` and the `Read` deny rules in `.claude/settings.json` are a
  tripwire, **not a boundary**. Claude runs as root and the docker group reaches every mount, so this
  rule is what holds until OS separation exists (`docs/history/2026-10-09-local-only-guard.md`).
- **Toss information reaches Claude through one more surface: a registered research summary**
  (Thomas 2026-12-13, `docs/history/2026-12-13-equity-perp-toss-research.md`). The equity-perp gap
  book's Toss-side runs go through one script, `scripts/equity_perp_toss.py`, each run registered in
  `docs/history/` before it is run. It runs only in Thomas's terminal, in the container that holds
  the Toss key. Its count and its pulls call Toss's stock-info and candle requests and no account
  request; its reads (the door, the return read, the window reads) call nothing. It reads nothing
  under the holdings state. A pull may keep, of what it received, only the bar at each point's end
  minute and daily bars, in one folder under the state root that its registration names, outside
  `holdings/` and outside the candle archive. Those are raw Toss prices: the folder leaves the host
  only inside the encrypted core backup, Claude never opens it, and Thomas deletes it once the book
  is closed or its last window is judged.
  What leaves is the summary the registration fixed, cell by cell and floor by floor, and nothing in
  it may reveal one symbol's or one time point's Toss fact by construction, two cells subtracted
  included (the H3 test). A price, a gap value, a rank or a per-symbol line never reaches a chat, a
  model prompt or a channel, and a symbol's name with one Toss fact about it is a per-symbol line.
  The script holds this before it prints, and sends per-symbol lines to Thomas's terminal on a path
  of their own. Claude never runs it and never reads its working files; it reads the summary from
  the one file Thomas hands over. This repository is public: the summary's numbers are not written
  into it (a document, a PR body, a commit message), only the state words and the file's hash.
  Another research reading Toss is a new line. All of this rests on Thomas's reading of Toss's
  data-use policy, which holds while nothing from this research goes to a channel, a blog or
  anything sold.
- **Crypto research machinery is open again** (Thomas 2026-10-20, lifting review D3). New templates,
  hypotheses and trials in `crypto/`, and reallocating the mint budget across families, are allowed again.
  Each still goes PR → gates, and a new network read still goes through the env-only gate. Three things
  did not move with it:
  - Judgement rules loosen only at a research-epoch boundary (`RESEARCH_EPOCH_V0.1.md` Q3): each cohort's
    close, the first on 2027-03-22 (Thomas 2026-10-06). Entry criteria, FORWARD_CONFIRMED and the holdout
    rules stay as they are.
  - A switch that names its own decision stays closed until that decision, e.g.
    `positioning_store.MINTING_DECIDED`.
  - Two gates dropped the date the same day (Thomas 2026-10-20), each by its own decision. P3 stocks no longer
    waits for 2027-03-22, and its other conditions stand (`MULTI_ASSET_EXPANSION_V0.1.md` §5). D5 now reads:
    no LIVE_AUTONOMOUS until the first FORWARD_CONFIRMED lineage exists, and its questions are asked then
    (`RISK_BREAKER_UNIT_RESTATEMENT_V0.1.md`). Neither approves a climb, an order path or a gate reopening.
  - P3's research stage alone (paper design on past data) no longer waits for a crypto FORWARD_CONFIRMED
    (Thomas 2026-11-24, `MULTI_ASSET_EXPANSION_V0.1.md`, "결정 (Thomas 2026-11-24)"). The other five stages keep every
    P3 condition. It opens no data source, no `stocks/` package, no order adapter, and no holdings-lane read.

  The IV–RV measurement (Thomas 2026-10-06) no longer needs its exemption. D-A6 was answered on 2026-11-10
  (`RESEARCH_DATA_SOURCES_V0.1.md` Q1–Q2): Deribit's public data is read by the research sandbox's keyless
  collection (`scripts/research/fetch_deribit.py`, `RESEARCH_SANDBOX_V0.1.md` §4.2), never by the runtime, so it is
  not an env-gated capability. The observation (`scripts/research/iv_rv_observe.py`) is forward-only; a strategy on
  it is pre-registered separately before any return is computed. That pre-registration ran the same day (`VARIANCE_PREMIUM_V0.1.md`,
  an index proxy): PROXY_FAIL, annual Sharpe 0.778. The direction is closed and the option-trade measurement (stage
  3b) is not built. Reopening it is Thomas's decision, never a re-run on a subset.

  Record: `docs/proposals/SYSTEM_REVIEW_IMPROVEMENT_PLAN_V0.1.md`, "결정 (Thomas 2026-10-20)". The pause
  it lifts is in "결정 (Thomas 2026-09-26)" and "결정 (Thomas 2026-10-01)".
- **Never run state-writing CLIs on the host as root.** Services run as uid 10001 and mount
  `.runtime_governance_state/`; a root run leaves files the service can no longer write and
  fails later, in another process, with nothing pointing back at the cause. Use
  `docker exec thomas-scheduler python -m scripts.<script> …` — the **module** form, not
  `python scripts/<script>.py`, which puts `/app/scripts` on `sys.path` instead of `/app` and
  dies on `ModuleNotFoundError: No module named 'runtime'` for every script that does not patch
  `sys.path` itself. `state_guard` refuses the dangerous case at the door but does not
  self-heal — `chown -R 10001:10001` is the fix.
- **Assert what the fix DOES, not how it is spelled — and a failed assertion is where the
  investigation starts, never where it ends.** A check by identifier (`hasattr`, a constant's
  value, a substring of `inspect.getsource`) rots when the code is refactored: a check for
  `attach_cross_section` in `scheduler.py` once reported a merged fix missing after the legs had
  moved into `cycle.attach_mining_legs`. Prefer calling the thing — *"the helper attaches all
  five legs"* — because a property survives the rename that breaks a grep. Read the code before
  calling a deploy incomplete: a MISS means *the check and the tree disagree*, and the check is
  the newer of the two.
- **Never commit** `CURRENT_CORE_RELEASE.yaml`, `THOMAS_CORE/activations/`,
  `THOMAS_CORE/approvals/`, `.runtime_governance_state/**` — per-machine runtime state.
- **No direct `main` commits.** Branch → PR → gates → merge. Enforced by
  `.githooks/pre-commit`, which git runs **in the worktree being committed to** — enable
  it once per clone: `git config core.hooksPath .githooks`. A PreToolUse hook
  (`.claude/hooks/block-main-commits.sh`) is the coarse net for a bare `git commit` in the
  agent's own directory; it deliberately declines to judge commands that change directory
  first (`cd <worktree> && git commit …`), because it cannot see which tree those land in
  and guessing denied every legitimate worktree commit while the primary checkout rested
  on `main`.
- **Five required checks on `main`** (Thomas decision Q14): the two Active Architecture Gates,
  `MVP runtime pytest (ubuntu-latest)`, `MVP runtime pytest (windows-latest)`, and
  `Docker build + fail-closed smoke`. Auto-merge waits for all five (~7–8 minutes); `strict` is
  on, so a branch that falls behind `main` re-runs after `update-branch`. Push follow-up commits
  BEFORE enabling auto-merge, or disable it first — a green head merges as soon as the five are
  green, and a later push arrives on a merged PR.
- **The assistant's container (Hermes) is retired** (Thomas 2026-10-25, on cost). `docker-compose.yml`
  has no `hermes` service, and `test_the_retired_assistant_is_not_a_service` keeps it that way.
  Bringing an assistant container back is a governance change, not a deploy detail. Its bot token
  (`HERMES_BOT_TOKEN`) stays as the send-only notification window, and the control bot stays the
  one inbound door. Why and what went with it: `docs/history/2026-10-25-retire-hermes-container.md`.
- Match existing style: `from __future__ import annotations`, type hints, no import-time
  side effects.

## Deploying

Several sessions build and deploy from this host at once, and the compose build context is the
primary checkout (`/root/thomas_agent`), often on another session's branch with uncommitted work in
it. Every deploy ships exactly `origin/main` and leaves a rollback point that really is the image
that was running. **Deploy with the `deploy` skill**: it holds the step order, the commands, and why
each rule below exists. The rules carry the same standing as the guardrails above:

- **Build from a clean `origin/main` worktree to `candidate-<PR#>`, never to `latest`**, and never
  `compose up --build`. A build that targets `latest` removes the running image from the store (gone,
  not dangling); `--build` builds the primary checkout, whatever is in it.
- **Tag the rollback point from the running image before any build.** Don't tag whatever `latest` is,
  because a concurrent build can have moved it. When the two differ, tag from the previous
  `rollback-pre-*` tag, never from a raw image id.
- **Re-read the host immediately before the promote** (`deploy_preflight.py … --promote`), never your
  own notes. A `rollback-pre-<N>` tag you did not create means another session already redeployed.
- **Compose from the worktree with `-p thomas_agent --env-file /root/thomas_agent/.env`.** Without
  them nothing is recreated, or the scheduler starts on an empty state directory.
- **Judge an image by asserting against it**, never by the commit a worktree was on.

**A one-off script does not need a deploy.** Build to a throwaway `tool-<PR#>` tag (`latest`
untouched, so no other session's `compose up -d` picks it up). Run it with the scheduler's own user
and mounts, read off `docker inspect thomas-scheduler`. Back up any file the script rewrites first.
The skill has the command.

## Commands

Development and deployment are on one **Linux Docker host**. Run from the repo root so the
`runtime`/`tests` namespace packages resolve.

```
.venv/bin/python -m pytest tests/ -q
.venv/bin/python scripts/run_repository_release_gate.py --full --check-only   # governance validators; runs no pytest
scripts/ops/test_run.sh --gate      # both, with this host's traps handled (resources, Core, skips, basetemp)
docker exec thomas-scheduler python -m runtime.mvp_runtime.cli "이 사업 아이디어를 분석해줘: ..."
```

CI is **Python 3.12**; the host venv is 3.14 and only the container has 3.12, so a green local
`pytest` is a fast signal, not CI parity. The real acceptance check is the five required checks on
the PR, pytest on 3.12 among them. The release gate runs the governance validators only (the Active
Architecture Gate checks run its active scope on every PR, the full gate on gate/CI changes and
nightly) and no tests, so a green gate says nothing about the suite. The
CLI writes the ledger, so it goes through the container for the reason in the root-run rule
above; `pytest` cannot, because the image carries no `tests/` and no pytest.

Intake flags: `--independent-validation[=auto]`, `--important` (priority HIGH; under `auto`
adds the independent reviewer), `--revise` (one governed regeneration on a validation REVISE,
then deliver or BLOCK), `--write-output PATH`, `--naver-keywords "SEED[, SEED...]"` (runs the
gated Naver keyword brief; rows become [K#] evidence). Any unknown `--flag` → `EXIT_USAGE`, never
folded into the request text. The CLI takes **no** pointer argument — it reads
`.runtime_governance_state/CURRENT_CORE_RELEASE.yaml` by default.
**A `--naver-keywords` run execs in `thomas-pipeline-worker`, not the scheduler** — since the
plane separation that container is the only one holding the Naver env, and in any other the
brief silently degrades to Mock rows (`docker exec thomas-pipeline-worker python -m
runtime.mvp_runtime.cli "…" --naver-keywords "…"`). Keyword-less CLI runs are unaffected.

First-time setup, local Core activation, and end-to-end verification: use the `verify` skill.

## Where authority lives

| Question | Owner |
|---|---|
| Design direction; expansion criteria + guardrails (§12–16) | `docs/THOMAS_AUTONOMOUS_ORGANIZATION_ARCHITECTURE.md` |
| Permission / authority / effect model (P0–P6, ALLOW…BLOCK) | `governance/GOVERNANCE_POLICY.yaml` (`runtime_effect.mode: REVIEW_ONLY` — what the policy auto-grants, i.e. nothing; **not** whether live trading is on, which is `live_readiness` below) |
| Source ownership, repo boundaries, canonical Gate entrypoints | `docs/ACTIVE_ARCHITECTURE.md` |
| Contracts + their closed schemas | `docs/runtime-contracts/`, `schemas/` |
| Roles (routable: `general.specialist` P3, `validation.independent` P2) | `03_ROLE_CONTRACTS/ROLE_REGISTRY.yaml` |
| Active core (schema v0.4, `thomas_approved`) | `THOMAS_CORE/MVP_ACTIVE_CORE.yaml` |
| **Why** an increment is shaped that way — read before "fixing" something odd | `docs/history/` (one file per increment, since 2026-09-25; add yours in the PR) and `docs/BUILD_HISTORY.md` (the archive before that) |
| What is left to build | `docs/REMAINING_WORK.md` |
| Which proposals wait on a Thomas decision, and which decisions wait on a build | `docs/proposals/STATUS.md` — generated from each proposal's `**상태:**` line by `scripts/build_proposal_status.py`; change the line, never the page |
| What is actually live **on this machine** | `python -m runtime.mvp_runtime.crypto.live_readiness` (Thomas's terminal, in `thomas-scheduler`). Claude reads the same board's states and counts through its read door: `python3 scripts/claude_read.py crypto_readiness` (closed vocabulary; what the door's container cannot see reads `unknown`, never a guess) |
| What execution stage this machine is at (crypto) | `python -m scripts.register_execution_stage --show`, run in `thomas-scheduler` (`docs/runtime-contracts/EXECUTION_STAGE_V0.1.md`) |

## Locked decisions

MVP use case = "analyze this business idea"; MVP role = `general.specialist`; the MVP runtime
is a new module reusing kernel parts, not a kernel extension. Provider = free hosted APIs
behind the Safety-Flag Gate as an **ordered failover chain**
(`MVP_HOSTED_PROVIDER=google_ai_studio,openrouter,groq`; Thomas 2026-07-20; openrouter
prepended Thomas 2026-07-24, moved second Thomas 2026-10-05 after it failed over on 151 of 160
runs — scorecard Q2; grants retired Thomas 2026-08-10, the env names the chain): a chain with an unknown or duplicate member fails closed **entirely**
(never silently shrinks). Failover fires on a failure that belongs to the member — 429/503 after
its own retry, a missing key, 401/403/404, 5xx, a timeout or dropped connection, a malformed answer
(Thomas 2026-09-26, review D1; `providers.failover_kind`) — never on a request-shaped 4xx or a gate
refusal. Each member but the last gets a share of the call's budget, and every failover is kept on
the invocation record and named in the reply, so a broken key cannot hide behind the member that
answered.

**Determinism (MVP definition)** = pipeline determinism + recorded replay, not model-output
byte-equality. Deterministic ids come from `integrity.short_id` over a seed.
