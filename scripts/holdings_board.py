"""What the Toss account holds — the read-only multi-account board's account.

    python -m scripts.holdings_board            # the stored aggregate (no call to Toss)
    python -m scripts.holdings_board --json     # the same, as JSON
    python -m scripts.holdings_board --full     # a LIVE read with every holding, terminal only
    python -m scripts.holdings_board --local    # the last fire in full (by market, wallet, class), terminal only
    python -m scripts.holdings_board --reset-peak --reason "withdrew 5M KRW"   # after a deposit/withdrawal
    python -m scripts.holdings_board --unclassified                 # wallet assets no class places (terminal only)
    python -m scripts.holdings_board --classify binance:SOL=coin    # Thomas's entry (H5a), as the service user
    python -m scripts.holdings_board --unclassify binance:SOL
    python -m scripts.holdings_board --cash-flow-cutover 2026-10-09T04:30:00Z   # once, at H6b activation
    python -m scripts.holdings_board --flows                        # H6 exceptions, terminal only (H6d-min)
    python -m scripts.holdings_board --rebalance [--force]          # the rebalancing plan, terminal only
    python -m scripts.holdings_board --approve-candidates bonds=toss:domestic:A,toss:domestic:B   # override (RB2'')
    python -m scripts.holdings_board --tax-kind toss:domestic:A=tax_free   # override §2.5's table (RB3), Thomas
    python -m scripts.holdings_board --autoinvest-approve "069500=1,114260=1" --max-krw 200000   # G6-buy, Thomas
    python -m scripts.holdings_board --autoinvest-approve           # show today's drafted scenario, approve on y
    python -m scripts.holdings_board --autoinvest-status            # the approved scenario and its journal
    python -m scripts.holdings_board --autosell-approve             # G6-sell: show this month's sell draft, approve on y
    python -m scripts.holdings_board --autosell-status              # the approved sell scenario and its journal
    python -m scripts.holdings_board --unit-authority               # H6c: judge the drawdown by NAV/unit, once, Thomas
    python -m scripts.holdings_board --resolve KEY --kind deposit --by thomas --reason "..."   # terminal only
    python -m scripts.holdings_board --semantics-epoch --change-ref "#1203" --by thomas --reason "..."
    python -m scripts.holdings_board --carry-evidence --by thomas --reason "..."   # once per epoch, terminal only
    python -m scripts.holdings_board --toss-continuity              # do the Toss windows tile the stretch since the cutover
    python -m scripts.holdings_board --adopt-ledger --by thomas --reason "..."                     # step one: what would be adopted
    python -m scripts.holdings_board --adopt-ledger --by thomas --reason "..." --confirm 1a2b3c4d  # step two: adopt

Read-only. It places nothing and has no flag that would let it.

**Default is the stored snapshot, not a live read.** Toss allows one valid token per client, and
issuing one revokes the previous one. scheduler-maint is that one issuer: its ``holdings_refresh``
fire reads the account and stores the aggregate, and this command renders that file without touching
the network. The default output is also the aggregate, because the data may serve only the investor's
own trading purpose (appendix B of ``docs/proposals/MULTI_ASSET_EXPANSION_V0.1.md``). Output that might
be pasted into a chat, a model prompt or a channel should be this one.

**``--full`` is a live read**, with per-symbol values from which a price follows, meant for the
account holder's terminal. It issues its own token, which revokes the lane's. The lane's next fire
reissues once, so nothing breaks, but the command says so when it runs. It needs the lane's variables:
run it where they are (``docker exec thomas-scheduler-maint python -m scripts.holdings_board --full``).
Without the gate it prints that it is not configured and exits 0. A failed read exits
``EXIT_BLOCKED`` with the error's reason code.

**``--local``** (H3, Thomas 2026-10-08) renders the last fire's local file: the Toss account by market,
Binance by wallet and sub-class and every class amount, which the stored snapshot leaves out under the
single-holding rule (``holdings/disclosure.py``). No network. Terminal only, like ``--full``.

**``--unclassified`` / ``--classify`` / ``--unclassify``** (H5a, Thomas 2026-10-08). ``--unclassified``
reads the Binance wallet live in this process (the lane's gate and read key, so run it in scheduler-maint)
and prints the ids of the held assets that neither the sub-class map nor an entry places, with the file's
version — names only, no amount. Toss codes are on ``--full``'s board. ``--classify ID=CLASS`` writes
entries to the host-local classification file (``holdings/classification.py``). ``ID=CLASS:CURRENCY``
(``krw`` or ``usd``) also names the exposure for the local currency line, and a bond needs it (D-C step 3,
Thomas 2026-10-20). ``--unclassify ID``
removes them; each moves ``mapping_version`` once, and the next ``holdings_refresh`` fire uses it. Both
write governed state, so they run as the service user (``docker exec -u 10001 thomas-scheduler-maint
...``) and refuse a host-side root run. The ids are holdings: these commands are Thomas's, on his
terminal. Claude does not run them and does not see their output.

**``--cash-flow-cutover AT``** (H6b-hardening, Thomas 2026-10-09) records the cash-flow ledger's accounting
boundary once, at activation: events before it are observed only. A second call is refused; moving it
needs ``--migrate --reason TEXT`` and writes a ``cutover_migrated`` line. Service user only, like the
other writes. It names no holding, so Claude may run it at a deploy.

**``--reset-peak --reason TEXT``** (P2; reason required since H5b, Thomas 2026-10-08) logs the request
with the peak it forgets in the host-local baseline log (``holdings/baseline_log.py``), then forgets the
combined total's peak and the drawdown alert's told state; the
next complete ``holdings_refresh`` fire starts a new peak. The drawdown metric cannot tell a withdrawal
from a loss, so this is the answer after any deposit or withdrawal. It writes governed state, so it runs
in the lane as the service user (``docker exec -u 10001 thomas-scheduler-maint python -m
scripts.holdings_board --reset-peak``) and refuses a host-side root run. After ``--unit-authority`` it acts on
the NAV-per-unit peak instead, a deposit or withdrawal no longer needs it, and ``--reason`` is one of
``data_repair``, ``ledger_recovery``, ``scope_migration`` or ``operator_correction`` (H6c HQ6).

**``--unit-authority``** (H6c, Thomas 2026-12-23, ``docs/proposals/H6C_UNIT_AUTHORITY_V0.1.md``) makes the NAV per
unit the drawdown's authority, once: it prints the unit path it would take over, asks for ``unitized-v1`` typed
back, and writes one ``unit_authority_set`` line. Refused unless the shadow is ``h6c_askable`` at that moment,
and refused when it is already set. No command takes it back. Interactive terminal, the service user
(``docker exec -it -u 10001 thomas-scheduler-maint ...``).

**``--flows`` / ``--resolve`` / ``--semantics-epoch``** (H6d-min, Thomas 2026-10-09). ``--flows`` lists the
H6 exceptions — key, category, phase, review state and the kinds each may be closed as; no amount. A KRW
residual the quiet-window rule left open also names the condition that kept it open (``rule: not_round``;
``(derived)`` for a line written before 2026-10-28, re-run on the stored window).
``--resolve KEY --kind K`` closes one exception's review with a ``flow_resolved`` line; the event stays
HELD (a review is not evidence, and nothing is eligible for accounting in H6b). ``--semantics-epoch
--change-ref REF`` starts a new Toss semantics epoch after a reconciliation change: it prints the
reconciliation digest and asks for its first 8 characters back. Both writes need an interactive
terminal, ``--by`` and ``--reason``, and run as the service user (``docker exec -it -u 10001
thomas-scheduler-maint ...``). The keys name venue events: these are Thomas's, on his terminal.

**``--carry-evidence``** (PORTFOLIO_CASH_FLOW_LEDGER §11, Thomas 2026-11-07) carries the previous epoch's
explained buys and sells and one settlement day into the current epoch, once. It reads the transaction list's
settled sells (a Toss GET, which reissues the lane's token like ``--full``), checks that day's previous-epoch
windows (at least 12, all clean), prints what it would carry, and asks for the settlement day typed back. Same
terminal, ``--by``, ``--reason`` and service-user rules as the epoch.

**``--toss-continuity``** (C7 D2, Thomas 2026-10-11) reads the verified ledger and says whether its Toss
windows tile the stretch from the latest cutover to the last window: ``CONTINUOUS``, ``UNEXPLAINED_GAP``,
``INCOMPLETE_EVIDENCE``, ``LEDGER_INVALID`` or ``UNCHECKED``, with counts and the gap bounds (times only, no
amount). It writes nothing and changes no verdict: continuity is not the Toss cash semantics, not history
completeness, and not a readiness check. A chain that does not verify exits ``EXIT_BLOCKED``: that is a
finding to investigate, not something a re-run clears. The ledger is LOCAL_ONLY: Thomas's terminal, as the
service user, and only its first two lines leave it. Without a terminal on both stdin and stdout, or as a
host-side root run, it is refused before the ledger is opened — slip guards against a pipe, a model's
shell or a missing ``-it -u 10001``, not a boundary against root or the docker group.

**``--adopt-ledger``** (C7 PR-C, D3, Thomas 2026-10-11/17) is the one way past a ledger the checkpoint refuses
(every write answers ``HOLDINGS_CASH_FLOW_LEDGER_TAMPERED`` while it stands). Two runs: the first writes
nothing and prints the ledger's length, the first 8 characters of its last hash, the checkpoint it would
replace and the detector; the second, with ``--confirm`` and those 8 characters, re-checks under both locks
that the ledger still ends there and writes one ``ledger_adopted`` line. It does not raise the history
check: the adopted history is observed from the adoption on, so the cutover must be moved past it
(``--cash-flow-cutover AT --migrate --reason``) before ``history_completeness`` can pass. Interactive
terminal, ``--by`` and ``--reason``, the service user. No amount, asset or event key is printed.

**``--tax-kind ID=KIND``** (REBALANCING_PROPOSAL RB3, §2.5) names one Toss instrument's tax kind
(``tax_free``, ``taxed_dividend`` or ``overseas_deduction``) where the calculator's market-and-class table is
wrong for it; ``ID=`` returns it to the table. It writes the host-local classification file and moves its
version once, as the service user. The id is a holding: Thomas's, on his terminal.

Claude does not run the live read, ``--local``, ``--unclassified``, ``--classify``, ``--unclassify``, ``--tax-kind``,
``--flows``, ``--resolve``, ``--semantics-epoch``, ``--toss-continuity``, ``--adopt-ledger`` or ``--unit-authority`` (their output or input names holdings
or reads the local ledger, and would reach a model provider), and does not handle the keys.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.mvp_runtime import timeutil  # noqa: E402
from runtime.mvp_runtime.cli_common import EXIT_BLOCKED, EXIT_OK, force_utf8_io  # noqa: E402
from runtime.mvp_runtime.errors import MvpRuntimeError, ToolError  # noqa: E402
from runtime.mvp_runtime.holdings import classification, combined, unit_authority  # noqa: E402
from runtime.mvp_runtime.holdings.board import render_full  # noqa: E402
from runtime.mvp_runtime.holdings.store import (  # noqa: E402
    load_holdings_view, load_local_view, load_rebalance, state_dir,
)
from runtime.mvp_runtime.state_guard import assert_not_foreign_root_run  # noqa: E402
from runtime.mvp_runtime.holdings.toss_account import read_holdings  # noqa: E402

LIVE_READ_NOTICE = (
    "note        : this live read issued its own Toss token, which revoked scheduler-maint's; "
    "the lane reissues once on its next fire"
)


def main(argv: list[str] | None = None) -> int:
    force_utf8_io()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="the stored aggregate as JSON")
    mode.add_argument("--full", action="store_true", help="a live read with every holding (terminal only)")
    mode.add_argument("--local", action="store_true",
                      help="the last fire in full, from the local file (terminal only; no network)")
    mode.add_argument("--reset-peak", action="store_true",
                      help="forget the combined peak and the drawdown told-state (after a deposit/withdrawal)")
    mode.add_argument("--unclassified", action="store_true",
                      help="wallet assets no class places, read live (terminal only; names, no amounts)")
    mode.add_argument("--classify", nargs="+", metavar="ID=CLASS[:CURRENCY]",
                      help="add or change classification entries (Thomas, as the service user)")
    mode.add_argument("--unclassify", nargs="+", metavar="ID", help="remove classification entries")
    mode.add_argument("--cash-flow-cutover", metavar="AT", help="record the cash-flow ledger's boundary (once)")
    mode.add_argument("--flows", action="store_true", help="H6 exceptions and their review state (terminal only)")
    mode.add_argument("--resolve", metavar="KEY", help="close one H6 exception's review (Thomas, terminal only)")
    mode.add_argument("--semantics-epoch", action="store_true",
                      help="start a new Toss semantics epoch after a reconciliation change (Thomas, terminal only)")
    mode.add_argument("--carry-evidence", action="store_true",
                      help="carry the previous epoch's buy, sell and settlement day into this one (Thomas, once)")
    mode.add_argument("--toss-continuity", action="store_true",
                      help="whether the Toss windows tile the stretch since the cutover (C7 D2; terminal only)")
    mode.add_argument("--rebalance", action="store_true",
                      help="the rebalancing proposal over the last fire (REBALANCING_PROPOSAL; terminal only)")
    mode.add_argument("--approve-candidates", metavar="CLASS=ID[,ID...]",
                      help="override the automatic pick for a class (RB2''); CLASS= returns it to the automatic pick (Thomas)")
    mode.add_argument("--tax-kind", metavar="ID=KIND",
                      help="name one Toss instrument's tax kind over the calculator's table (RB3); ID= returns it "
                           "to the table (Thomas)")
    mode.add_argument("--autoinvest-approve", metavar="SYMBOL=SHARES[,...]", nargs="?", const="",
                      help="approve one buy scenario of current domestic candidates; with no spec, show today's "
                           "drafted scenario and approve it on y (G6-buy; Thomas, terminal only)")
    mode.add_argument("--autoinvest-status", action="store_true",
                      help="the approved buy scenario and its order journal (G6-buy; terminal only)")
    mode.add_argument("--autosell-approve", action="store_true",
                      help="show this month's drafted sell scenario and approve it on y (G6-sell; Thomas, terminal only)")
    mode.add_argument("--autosell-status", action="store_true",
                      help="the approved sell scenario and its order journal (G6-sell; terminal only)")
    mode.add_argument("--adopt-ledger", action="store_true",
                      help="adopt a ledger the checkpoint refuses, in two runs (C7 PR-C; Thomas, terminal only)")
    mode.add_argument("--unit-authority", action="store_true",
                      help="judge the drawdown by NAV per unit from now on, once (H6c; Thomas, terminal only)")
    parser.add_argument("--confirm", help="the 8 characters the first --adopt-ledger run printed (step two)")
    parser.add_argument("--force", action="store_true", help="plan even with no class outside its band (--rebalance)")
    parser.add_argument("--max-krw", type=int, default=None, help="the scenario's KRW cap (--autoinvest-approve)")
    parser.add_argument("--kind", help="what the exception was (--resolve; --flows lists the allowed kinds)")
    parser.add_argument("--change-ref", help="the merged reconciliation change, #<PR> or a commit (--semantics-epoch)")
    parser.add_argument("--migrate", action="store_true", help="move an existing cutover (--cash-flow-cutover)")
    parser.add_argument("--shadow-started", metavar="AT", help="when the shadow ledger first ran (recorded once)")
    parser.add_argument("--reason", help="why the peak is reset (--reset-peak; required, logged; after "
                                         f"--unit-authority one of {', '.join(unit_authority.RESET_REASONS)})")
    parser.add_argument("--by", help="who asks (logged; --reset-peak and --cash-flow-cutover default to thomas, "
                                     "--resolve and --semantics-epoch require it)")
    parser.add_argument("--timeout", type=int, default=10, help="seconds per request (--full)")
    args = parser.parse_args(argv)

    if args.classify or args.unclassify:
        try:
            assert_not_foreign_root_run()
            assign, currency = {}, {}
            for item in args.classify or ():
                instrument, sep, value = item.partition("=")
                if not sep:
                    raise ToolError(classification.CLASSIFICATION_REFUSED,
                                    f"expected ID=CLASS[:CURRENCY], got {item!r}")
                asset_class, colon, code = value.partition(":")
                assign[instrument.strip()] = asset_class.strip()
                if colon:
                    currency[instrument.strip()] = code.strip()
            result = classification.apply(state_dir(), assign=assign, currency=currency,
                                          remove=tuple(args.unclassify or ()))
        except MvpRuntimeError as exc:
            print(f"refused ({exc.reason_code}): {exc}")
            return EXIT_BLOCKED
        print(f"classification: mapping_version {result.mapping_version}, {len(result.entries)} entries; "
              "the next holdings_refresh fire uses it")
        return EXIT_OK

    if args.unclassified:
        return _unclassified()

    if args.cash_flow_cutover:
        from runtime.mvp_runtime.holdings import cash_flows
        try:
            assert_not_foreign_root_run()
            state = cash_flows.set_cutover(state_dir(), at=args.cash_flow_cutover, requested_by=args.by or "thomas",
                                           reason=args.reason, migrate=args.migrate,
                                           shadow_started_at=args.shadow_started)
        except MvpRuntimeError as exc:
            print(f"refused ({exc.reason_code}): {exc}")
            return EXIT_BLOCKED
        print(f"cash-flow cutover: {state['cutover_at']} (shadow started {state.get('shadow_started_at')})")
        return EXIT_OK

    if args.flows or args.resolve or args.semantics_epoch:
        return _exceptions(args)

    if args.carry_evidence:
        return _carry_evidence(args)

    if args.toss_continuity:
        return _toss_continuity()

    if args.adopt_ledger:
        return _adopt_ledger(args)

    if args.unit_authority:
        return _unit_authority(args)

    if args.reset_peak:
        try:
            assert_not_foreign_root_run()
        except MvpRuntimeError as exc:
            print(f"refused ({exc.reason_code}): {exc}")
            return EXIT_BLOCKED
        try:
            if unit_authority.standing(state_dir()) != unit_authority.OFF:
                unit_authority.reset_peak(state_dir(), reason=args.reason or "", requested_by=args.by or "thomas")
                print("reset: the NAV-per-unit peak — the next complete holdings_refresh fire starts a new one")
                return EXIT_OK
            removed = combined.reset_peak(state_dir(), reason=args.reason or "", requested_by=args.by or "thomas")
        except MvpRuntimeError as exc:
            print(f"refused ({exc.reason_code}): {exc}")
            return EXIT_BLOCKED
        print("reset: " + (", ".join(removed) if removed else "nothing to reset")
              + " — the next complete holdings_refresh fire starts a new peak")
        return EXIT_OK

    if args.full:
        snapshot, reason_code = read_holdings(timeout_seconds=args.timeout)
        print(render_full(snapshot, reason_code=reason_code))
        if snapshot is not None:
            print(LIVE_READ_NOTICE)
        if snapshot is None and reason_code != "NOT_CONFIGURED":
            return EXIT_BLOCKED
        return EXIT_OK

    if args.autoinvest_approve is not None:
        from runtime.mvp_runtime.holdings import autoinvest
        from runtime.mvp_runtime.holdings.store import effective_candidates

        try:
            assert_not_foreign_root_run()
            if args.autoinvest_approve == "":
                body = _approve_proposal(effective_candidates())
                if body is None:
                    return EXIT_BLOCKED
            else:
                if args.max_krw is None:
                    raise ToolError(autoinvest.AUTOINVEST_REFUSED, "--max-krw is required")
                body = autoinvest.approve(state_dir(), args.autoinvest_approve, max_krw=args.max_krw,
                                          candidates=effective_candidates())
        except MvpRuntimeError as exc:
            print(f"refused ({exc.reason_code}): {exc}")
            return EXIT_BLOCKED
        print(f"autoinvest  : {body['scenario_id']} pending, {len(body['items'])} order(s), cap {body['max_krw']:,} KRW, "
              f"expires {body['expires_at']}; placed at the next domestic regular session if MVP_TOSS_ORDERS=buy_only")
        return EXIT_OK

    if args.autosell_approve:
        try:
            assert_not_foreign_root_run()
            body = _approve_sell_proposal()
        except MvpRuntimeError as exc:
            print(f"refused ({exc.reason_code}): {exc}")
            return EXIT_BLOCKED
        if body is None:
            return EXIT_BLOCKED
        print(f"autosell    : {body['scenario_id']} pending, {len(body['items'])} sell order(s), expires "
              f"{body['expires_at']}; placed at the next domestic regular session if MVP_TOSS_ORDERS=buy_sell")
        return EXIT_OK

    if args.autosell_status:
        from runtime.mvp_runtime.holdings import autosell

        try:
            print("\n".join(autosell.render_status(state_dir())))
        except MvpRuntimeError as exc:
            print(f"autosell    : unreadable ({exc.reason_code})")
            return EXIT_BLOCKED
        return EXIT_OK

    if args.autoinvest_status:
        from runtime.mvp_runtime.holdings import autoinvest

        try:
            print("\n".join(autoinvest.render_status(state_dir())))
        except MvpRuntimeError as exc:
            print(f"autoinvest  : unreadable ({exc.reason_code})")
            return EXIT_BLOCKED
        return EXIT_OK

    if args.approve_candidates is not None:
        try:
            assert_not_foreign_root_run()
            asset_class, sep, ids = args.approve_candidates.partition("=")
            if not sep:
                raise ToolError(classification.CLASSIFICATION_REFUSED, "expected CLASS=ID[,ID...]")
            chosen = [i.strip() for i in ids.split(",") if i.strip()]
            result = classification.set_candidates(state_dir(), asset_class.strip(), chosen)
        except MvpRuntimeError as exc:
            print(f"refused ({exc.reason_code}): {exc}")
            return EXIT_BLOCKED
        print(f"candidates for {asset_class.strip()}: {len(chosen) or 'automatic pick again'} "
              f"(mapping_version {result.mapping_version})")
        return EXIT_OK

    if args.tax_kind is not None:
        try:
            assert_not_foreign_root_run()
            instrument, sep, kind = args.tax_kind.partition("=")
            if not sep:
                raise ToolError(classification.CLASSIFICATION_REFUSED, "expected ID=KIND (ID= returns it to the table)")
            result = classification.set_tax_kind(state_dir(), instrument.strip(), kind.strip())
        except MvpRuntimeError as exc:
            print(f"refused ({exc.reason_code}): {exc}")
            return EXIT_BLOCKED
        print(f"tax kind for {instrument.strip()}: {kind.strip() or 'the table again'} "
              f"(mapping_version {result.mapping_version}; {len(result.tax_kinds)} override(s))")
        return EXIT_OK

    if args.rebalance:
        try:
            print(load_rebalance(now=timeutil.utc_now_iso(), force=args.force))
        except ToolError as exc:
            print(f"rebalance   : local board unreadable ({exc.reason_code})")
            return EXIT_BLOCKED
        return EXIT_OK

    if args.local:
        try:
            print(load_local_view(now=timeutil.utc_now_iso()))
        except ToolError as exc:
            print(f"holdings    : local board unreadable ({exc.reason_code})")
            return EXIT_BLOCKED
        return EXIT_OK

    try:
        text, data = load_holdings_view(now=timeutil.utc_now_iso())
    except ToolError as exc:
        print(f"holdings    : snapshot unreadable ({exc.reason_code})")
        return EXIT_BLOCKED
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(text)
    return EXIT_OK


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _approve_proposal(candidates: dict) -> dict | None:
    """G6 §2e Q5: show today's drafted scenario and approve it on Thomas's ``y`` at a terminal, never otherwise."""
    from runtime.mvp_runtime.holdings import autoinvest_proposal

    print("\n".join(autoinvest_proposal.render(state_dir())))
    body = autoinvest_proposal.read(state_dir())
    if not body.get("items") or body.get("approved_scenario"):
        print("nothing to approve: no new draft (one is drafted on a trading day while no scenario is pending)")
        return None
    if not _interactive():
        print("refused: the draft is approved at an interactive terminal (docker exec -it)")
        return None
    if _answer("approve this scenario? [y/N] ") != "y":
        print("not approved (type y with the keyboard in English input)")
        return None
    return autoinvest_proposal.approve(state_dir(), now=timeutil.utc_now_iso(), candidates=candidates)


def _approve_sell_proposal() -> dict | None:
    """G6-sell: show this month's drafted sell scenario and approve it on Thomas's ``y`` at a terminal, never
    otherwise."""
    from runtime.mvp_runtime.holdings import autosell
    from runtime.mvp_runtime.holdings.store import approve_autosell

    print("\n".join(autosell.render(state_dir())))
    body = autosell.read_proposal(state_dir())
    if not body.get("items") or body.get("approved_scenario"):
        print("nothing to approve: no new sell draft (one is drafted at the monthly check, when a band is outside)")
        return None
    if not _interactive():
        print("refused: the draft is approved at an interactive terminal (docker exec -it)")
        return None
    if _answer("approve this sell scenario? [y/N] ") != "y":
        print("not approved (type y with the keyboard in English input)")
        return None
    return approve_autosell(now=timeutil.utc_now_iso())


def _unit_authority(args: argparse.Namespace) -> int:
    """H6c HQ3: show the unit path the switch takes over, and write the switch on the typed confirmation."""
    if not _interactive():
        print("refused: the switch is written at an interactive terminal (docker exec -it)")
        return EXIT_BLOCKED
    try:
        assert_not_foreign_root_run()
        block = unit_authority.preview(state_dir())
        applied = block["flows_applied"]
        print(f"unit path   : NAV/unit {block['nav_per_unit']:.2f}, {block['drawdown_pct']:+.1f}% from its peak "
              f"{block['peak_nav_per_unit']:.2f}; {block['days']} days since {block['started_at']}, last point "
              f"{block['as_of']}, deposits {applied['deposit']} / withdrawals {applied['withdrawal']}")
        print("after this  : the drawdown verdict and the alert come from NAV/unit; no command takes it back")
        row = unit_authority.set_authority(
            state_dir(), requested_by=args.by or "thomas", interactive=True,
            confirm=_answer(f"type {unit_authority.SCOPE_VERSION} to switch: "))
    except MvpRuntimeError as exc:
        print(f"refused ({exc.reason_code}): {exc}")
        return EXIT_BLOCKED
    print(f"unit authority: set ({row['scope_version']}); the next holdings_refresh fire judges by NAV/unit")
    return EXIT_OK


def _answer(prompt: str) -> str:
    """One line from the terminal, as bytes decoded leniently: a byte the terminal sends outside UTF-8 (a Korean
    input mode, 2026-10-27) is a 'no', never a crash."""
    sys.stdout.write(prompt)
    sys.stdout.flush()
    return sys.stdin.buffer.readline().decode("utf-8", "replace").strip().lower()


def _exceptions(args: argparse.Namespace) -> int:
    """H6d-min: list, resolve, or start an epoch. The writes refuse a host-side root run, a missing
    terminal, ``--by`` or ``--reason`` before they read anything."""
    from runtime.mvp_runtime.holdings import cash_flows

    try:
        if args.flows:
            rows = cash_flows.flows_view(state_dir())
            print(f"h6 exceptions: {sum(r['review'] == 'OPEN' for r in rows)} open, "
                  f"{sum(r['review'] == 'CLOSED' for r in rows)} closed")
            for row in rows:
                print(f"  {row['review']:6} {row['phase']:12} {row['category']:18} {row['direction'] or '-':3} "
                      f"{row['key']}  allowed: {', '.join(row['allowed']) or 'none'}"
                      + (f"  closed as: {row['kind']}" if row["kind"] else "")
                      + (f" (by {row['closed_by']})" if row.get("closed_by") else "")
                      + (f"  rule: {row['rule_declined']}" + (" (derived)" if row.get("rule_declined_derived") else "")
                         if row.get("rule_declined") else ""))
            return EXIT_OK
        assert_not_foreign_root_run()
        if args.resolve:
            written = cash_flows.resolve(state_dir(), target=args.resolve, kind=args.kind or "",
                                         reason=args.reason or "", requested_by=args.by or "",
                                         interactive=_interactive())
            print(f"resolved: {written['resolves']} as {written['kind']} (review closed; still HELD, "
                  "not evidence, not eligible)")
            return EXIT_OK
        if not _interactive():
            raise ToolError(cash_flows.EPOCH_REFUSED, "an epoch starts at an interactive terminal")
        if not (args.by or "").strip() or not (args.reason or "").strip():
            raise ToolError(cash_flows.EPOCH_REFUSED, "an epoch needs --by and --reason")
        digest = cash_flows.reconciliation_digest()
        print(f"reconciliation fingerprint {cash_flows.reconciliation_fingerprint()}, digest {digest}")
        confirm = input("type the digest's first 8 characters to start the epoch: ")
        written = cash_flows.start_semantics_epoch(state_dir(), requested_by=args.by, reason=args.reason,
                                                   change_ref=args.change_ref or "", confirm=confirm,
                                                   interactive=True)
        print(f"toss semantics epoch {written['epoch']} started (previous: {written['previous_epoch_status']}); "
              "it starts WAITING")
        return EXIT_OK
    except MvpRuntimeError as exc:
        print(f"refused ({exc.reason_code}): {exc}")
        return EXIT_BLOCKED


def _carry_evidence(args: argparse.Namespace) -> int:
    """§11: show what the previous epoch can carry, then write it on the settlement day typed back."""
    from datetime import timedelta

    from runtime.mvp_runtime.holdings import cash_flows, toss_account

    try:
        assert_not_foreign_root_run()
        if not _interactive():
            raise ToolError(cash_flows.CARRY_REFUSED, "evidence is carried at an interactive terminal (docker exec -it)")
        if not (args.by or "").strip() or not (args.reason or "").strip():
            raise ToolError(cash_flows.CARRY_REFUSED, "carrying evidence needs --by and --reason")
        feed = toss_account.select_holdings_feed()
        if not isinstance(feed, toss_account.TossHoldingsFeed):
            raise ToolError(cash_flows.CARRY_REFUSED,
                            "the Toss account gate is off here: run it in thomas-scheduler-maint")
        today = (timeutil.parse_iso(timeutil.utc_now_iso()) + timedelta(hours=9)).date()
        sells, truncated = feed.transactions(date_from=(today - timedelta(days=60)).isoformat(), date_to=None,
                                             transaction_types=("SELL",))
        if truncated:
            raise ToolError(cash_flows.CARRY_REFUSED, "the transaction list ran past its pages; nothing carried")
        candidate = cash_flows.carry_candidate(cash_flows.verify(state_dir()), sells, today_kst=today.isoformat())
        print(f"carry into epoch {candidate['epoch']} from epoch {candidate['from_epoch']}: "
              f"buys {candidate['buys']}, sells {candidate['sells']}, settlement day {candidate['settlement_day']} "
              f"({candidate['pocket']}, {candidate['day_windows']} windows, all clean)")
        confirm = input("type the settlement day (YYYY-MM-DD) to carry it: ")
        written = cash_flows.carry_evidence(state_dir(), sells, requested_by=args.by, reason=args.reason,
                                            confirm=confirm, interactive=True)
        print(f"carried into epoch {written['epoch']}: buys {written['buys']}, sells {written['sells']}, "
              f"settlement day {written['settlement_day']}")
        return EXIT_OK
    except MvpRuntimeError as exc:
        print(f"refused ({exc.reason_code}): {exc}")
        return EXIT_BLOCKED


def render_toss_continuity(result: dict) -> str:
    """The verdict first (the one line Thomas may pass on), then counts and gap bounds. No amount."""
    lines = [f"toss continuity: {result['status']} (cutover generation {result['cutover_generation']})",
             f"  reasons  : {', '.join(result['reasons']) or 'none'}",
             f"  windows  : {result['windows']} since the cutover ({result['windows_before_cutover']} before it; "
             f"{result['epochs']} epoch(s))",
             f"  gaps     : {len(result['gaps'])} unexplained, {result['gap_hours']} h; "
             "0 explained (no ledger line can explain a gap yet)",
             f"  other    : overlaps {result['overlaps']}, duplicates {result['duplicates']}, truncated "
             f"{result['truncated']}, unreadable {result['unreadable']}, amended {result['amended_windows']} "
             f"(orphan {result['orphan_amendments']})",
             f"  span     : leading {result['leading_hours']} h, longest window {result['longest_window_hours']} h, "
             f"trailing {result['trailing_hours']} h"]
    lines += [f"  gap      : {g['from']} .. {g['to']} ({g['hours']} h)" for g in result["gaps"]]
    lines.append("  note     : the observed windows only — not the Toss cash semantics, not history completeness, "
                 "not readiness; it changes nothing")
    return "\n".join(lines)


def _toss_continuity() -> int:
    """Refuses a host-side root run and a missing terminal before the ledger is read. Both are slip guards
    (a pipe, a model's shell, ``docker exec`` without ``-it -u 10001``), not a boundary: root and the docker
    group can read the file directly."""
    from runtime.mvp_runtime.holdings import cash_flows

    try:
        assert_not_foreign_root_run()
        result = cash_flows.toss_continuity_view(state_dir(), now=timeutil.utc_now_iso(),
                                                 interactive=_interactive())
    except MvpRuntimeError as exc:
        print(f"refused ({exc.reason_code}): {exc}")
        return EXIT_BLOCKED
    print(render_toss_continuity(result))
    return EXIT_BLOCKED if result["status"] == cash_flows.TOSS_LEDGER_INVALID else EXIT_OK


def _adopt_ledger(args: argparse.Namespace) -> int:
    """C7 PR-C, two runs. Refuses a host-side root run, a missing terminal, ``--by`` or ``--reason`` before
    the ledger is read. Prints lengths, 8-character hash prefixes and the detector; no amount."""
    from runtime.mvp_runtime.holdings import cash_flows

    try:
        assert_not_foreign_root_run()
        if not args.confirm:
            shown = cash_flows.adoption_preview(state_dir(), interactive=_interactive(), requested_by=args.by or "",
                                                reason=args.reason or "")
            replaced = shown["replaced_checkpoint"]
            print(f"adopt-ledger (step one, nothing written): ledger {shown['ledger_lines']} lines ending "
                  f"{shown['confirm']}; replaces checkpoint {replaced['lines']} lines / {replaced['sha256']}; "
                  f"detector {shown['detector']}; told keys the ledger lost {shown['told_keys_dropped']}")
            print(f"to adopt it, run again with --confirm {shown['confirm']} (the history check stays UNCHECKED "
                  "until the cutover is moved past the adoption)")
            return EXIT_OK
        done = cash_flows.adopt_ledger(state_dir(), confirm=args.confirm, requested_by=args.by or "",
                                       reason=args.reason or "", interactive=_interactive())
    except MvpRuntimeError as exc:
        print(f"refused ({exc.reason_code}): {exc}")
        return EXIT_BLOCKED
    print(f"adopt-ledger: {'adopted' if done['written'] else 'already adopted'} {done['adopted_lines']} lines "
          f"ending {done['adopted']} ({done['detector']}; told keys dropped {done['told_keys_dropped']}); "
          f"ledger now {done['ledger_lines']} lines. Writes resume; history_completeness stays UNCHECKED until "
          "the cutover is moved past the adoption")
    return EXIT_OK


def _unclassified() -> int:
    from runtime.mvp_runtime.holdings import allocation, binance_wallet

    try:
        entries = classification.load(state_dir())
    except ToolError as exc:
        print(f"classification: unreadable ({exc.reason_code})")
        return EXIT_BLOCKED
    wallet, reason = binance_wallet.read_wallet()
    if wallet is None:
        print(f"wallet      : not read ({reason})")
        return EXIT_OK if reason == "NOT_CONFIGURED" else EXIT_BLOCKED
    missing = sorted(classification.wallet_id(asset) for asset, usdt in wallet.asset_usdt.items()
                     if usdt and allocation.WALLET_CLASS_MAP.get(binance_wallet.asset_class(asset)) is None
                     and classification.wallet_id(asset) not in entries.entries)
    print(f"classification: mapping_version {entries.mapping_version}, {len(entries.entries)} entries")
    print(f"unclassified  : {len(missing)} wallet asset(s)" + (": " + ", ".join(missing) if missing else ""))
    print(f"classes       : {', '.join(sorted(classification.ASSIGNABLE_CLASSES))}")
    print("toss          : unclassified codes are on --full's board (toss:<market>:<SYMBOL>)")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
