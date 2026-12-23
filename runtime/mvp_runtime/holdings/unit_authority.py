"""H6c: the drawdown is judged by NAV per unit, once Thomas has switched it.

Thomas 2026-12-23 (``docs/proposals/H6C_UNIT_AUTHORITY_V0.1.md``, HQ1–HQ7 all A). ``unit_shadow`` computes the
path; this module decides whether it is the authority, and if so gives the verdict, the notices and the ledger
lines. Without the switch line nothing here changes anything: :func:`judge` returns None and the fire is what it
was.

**The switch (HQ3)** is one ``unit_authority_set`` line in the cash-flow ledger, written once by
:func:`set_authority` at Thomas's terminal while the shadow says ``h6c_askable``, which is recomputed under the
ledger's locks. It takes the shadow's path over as it stands (HQ2). There is no command that takes it back. The
baseline log gets one ``unitization`` line, which is also the second witness: when the ledger cannot be read, or
no longer holds the line, that witness keeps the verdict withheld instead of falling back to the raw total.

**The verdict.** The unit drawdown against the same −20 % limit, alert only. It is given only on a fire that
added its own point; ``held`` while the path is held (HQ5), ``unknown`` when it could not be computed or the NAV
was incomplete. The raw figures move to ``raw_drawdown_*`` and are display only (HQ4); the raw peak file and
its baseline are ``combined``'s and are not touched.

**The peak has no file.** The path is recomputed every fire, so its peak is too. ``--reset-peak`` after the
switch (HQ6) is a line in the baseline log under the scope ``unitized-v1``, for one of :data:`RESET_REASONS`,
and the path starts its peak again at the first point after it.

**``units_changed`` lines** record each external flow landing after the switch: the units issued or burned *as
first applied*, once per flow and kind. They are the record, not the input: the units are always the replay's.
A flow confirmed late lands at its own point (the path was held there, so nothing later had been applied), and a
flow closed again as another kind gets a line for that kind; the resolution line says why.

**Notices** carry percentages and words, never an amount or NAV/unit. One told file, moved only after delivery:

- the −20 % edge, down and back;
- once a day while the verdict is withheld by a hold or a failure (HQ5; the day turns at 09:00 KST);
- the allocation's Q1 (HQ7), each once in a lifetime: the first −15 % after the switch, then the first NAV per
  unit above every one before it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .. import timeutil
from ..errors import ToolError
from ..filelock import locked
from . import baseline_log, cash_flows, combined, unit_shadow

SCOPE_VERSION = baseline_log.UNIT_SCOPE_VERSION
BASIS_UNIT = "unit"
UNIT_AUTHORITY_REFUSED = "HOLDINGS_UNIT_AUTHORITY_REFUSED"
UNIT_AUTHORITY_LINE_MISSING = "HOLDINGS_UNIT_AUTHORITY_LINE_MISSING"
UNIT_PATH_LOST = "HOLDINGS_UNIT_PATH_LOST"
UNIT_TOLD_LOCKED = "HOLDINGS_UNIT_TOLD_LOCKED"
TOLD_FILENAME = "holdings_unit_told.json"

# What the combined block gains after the switch, exactly (the same rule as combined.COMBINED_KEYS): a basis word,
# a percentage and a state word, no amount.
AUTHORITY_KEYS = frozenset({"drawdown_basis", "raw_drawdown_pct", "raw_drawdown_state"})

# HQ6 / D-H6-4: the only reasons the unit peak is reset for. A deposit or withdrawal is not one.
RESET_REASONS = ("data_repair", "ledger_recovery", "scope_migration", "operator_correction")

# HQ7: TOTAL_ASSET_ALLOCATION Q1's drawdown.
Q1_DRAWDOWN_PCT = -15.0

OFF, ON, LINE_MISSING = "off", "on", "line_missing"


@dataclass(frozen=True)
class Judgement:
    """What the switch makes of one fire: the block to show, the verdict, and the notices not yet told."""

    shadow: dict[str, Any]
    state: str
    drawdown_pct: float | None = None
    notices: list[tuple[str, str]] = field(default_factory=list)     # (token, text), in sending order


def authority_row(rows: list[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    return next((r for r in rows if r.get("event") == cash_flows.EVENT_UNIT_AUTHORITY), None)


def standing(state_dir: Path) -> str:
    """:data:`OFF`, :data:`ON`, or :data:`LINE_MISSING`: the baseline log says it was switched and the ledger
    cannot show the line. Raises only when the baseline log itself does not verify."""
    witnessed = any(r.get("cause") == baseline_log.CAUSE_UNITIZATION for r in baseline_log.unit_rows(state_dir))
    try:
        present = authority_row(cash_flows.verify(state_dir)) is not None
    except Exception:  # noqa: BLE001 — any failed read: the witness decides, so before the switch nothing changes
        present = False
    return ON if present else LINE_MISSING if witnessed else OFF


# --- the switch (HQ3) -----------------------------------------------------------------------------------------

def _askable(state_dir: Path, rows: list[Mapping[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    if authority_row(rows) is not None:
        raise ToolError(UNIT_AUTHORITY_REFUSED, "the unit authority is already set; it is set once")
    block, detail = unit_shadow.walk(unit_shadow.verify(state_dir), rows)
    if not block["h6c_askable"]:
        applied = block["flows_applied"]
        raise ToolError(UNIT_AUTHORITY_REFUSED, (
            f"not askable: state {block['state']} ({block['held_reason'] or 'nothing held'}), "
            f"{block.get('days', 0)} of {unit_shadow.H6C_MIN_DAYS} days, deposits {applied['deposit']} / "
            f"withdrawals {applied['withdrawal']} (at least one each)"))
    return block, detail


def preview(state_dir: Path) -> dict[str, Any]:
    """The path the switch would take over, or the refusal. Writes nothing."""
    return _askable(state_dir, cash_flows.verify(state_dir))[0]


def set_authority(state_dir: Path, *, requested_by: str, confirm: str, interactive: bool,
                  now: str | None = None) -> dict[str, Any]:
    """Write the switch once (HQ3), judged against the ledger and the points under the ledger's locks."""
    if not interactive:
        raise ToolError(UNIT_AUTHORITY_REFUSED, "the switch is written at an interactive terminal")
    if not (requested_by or "").strip():
        raise ToolError(UNIT_AUTHORITY_REFUSED, "the switch needs --by")
    if (confirm or "").strip() != SCOPE_VERSION:
        raise ToolError(UNIT_AUTHORITY_REFUSED, f"the typed confirmation is not {SCOPE_VERSION}")
    now = now or timeutil.utc_now_iso()

    def build(existing: list[dict[str, Any]]) -> list[Mapping[str, Any]]:
        block, detail = _askable(state_dir, existing)
        return [{"event": cash_flows.EVENT_UNIT_AUTHORITY, "source_event_key": f"unit_authority_set:{SCOPE_VERSION}",
                 "scope_version": SCOPE_VERSION, "started_at": block["started_at"], "as_of": block["as_of"],
                 "units": f"{detail['units']:.8f}", "nav_per_unit": f"{block['nav_per_unit']:.4f}",
                 "peak_nav_per_unit": f"{block['peak_nav_per_unit']:.4f}", "peak_at": block["peak_at"],
                 "requested_by": requested_by.strip(), "timestamp": now}]

    written = cash_flows.commit_unit_lines(state_dir, now=now, build=build)
    if not written:
        raise ToolError(UNIT_AUTHORITY_REFUSED, "the unit authority is already set; it is set once")
    _ensure_baseline(state_dir, written[0], now=now)
    return written[0]


def _ensure_baseline(state_dir: Path, row: Mapping[str, Any], *, now: str) -> None:
    """The ``unitization`` line, once: after the ledger's, so a stop in between is repaired by the next fire."""
    if any(r.get("cause") == baseline_log.CAUSE_UNITIZATION for r in baseline_log.unit_rows(state_dir)):
        return
    baseline_log.append(state_dir, baseline_log.EVENT_BASELINE_SET, at=now, fields={
        "cause": baseline_log.CAUSE_UNITIZATION, "scope_version": SCOPE_VERSION,
        "previous_scope_version": combined.PORTFOLIO_SCOPE_VERSION, "baseline_at": row["peak_at"],
        "new_baseline_nav_per_unit": row["peak_nav_per_unit"]})


# --- the peak reset (HQ6) -------------------------------------------------------------------------------------

def reset_peak(state_dir: Path, *, reason: str, requested_by: str, now: str | None = None) -> None:
    """Ask for a new unit peak, for one of :data:`RESET_REASONS`. The next point in the path starts it."""
    if (reason or "").strip() not in RESET_REASONS:
        raise ToolError(baseline_log.BASELINE_RESET_REFUSED,
                        f"after the unit switch --reason is one of: {', '.join(RESET_REASONS)} "
                        "(a deposit or withdrawal needs no reset)")
    now = now or timeutil.utc_now_iso()
    baseline_log.append(state_dir, baseline_log.EVENT_RESET_REQUESTED, at=now, fields={
        "reason": reason.strip(), "requested_by": requested_by, "scope_version": SCOPE_VERSION})
    # A new baseline starts with nothing told, as the raw one does (combined.reset_peak). Q1's marks stay.
    _write_told(state_dir, {"drawdown": combined.STATE_CLEAR}, now=now)


def _resets(state_dir: Path) -> dict[int, dict[str, Any]]:
    """Each unit reset request by its time. A request whose time does not read is refused, never skipped."""
    out = {}
    for row in baseline_log.unit_rows(state_dir):
        if row.get("event") == baseline_log.EVENT_RESET_REQUESTED:
            moment = unit_shadow._ms(row.get("at"))
            if moment is None:
                raise ToolError(baseline_log.BASELINE_LOG_TAMPERED, "a unit reset request has no readable time")
            out[moment] = row
    return out


def _answer_resets(state_dir: Path, resets: Mapping[int, Mapping[str, Any]], landed: list[Mapping[str, Any]], *,
                   now: str) -> None:
    """One ``baseline_set`` line per reset the path has passed."""
    answered = {r.get("answers") for r in baseline_log.unit_rows(state_dir)
                if r.get("event") == baseline_log.EVENT_BASELINE_SET}
    for hit in landed:
        request = resets[hit["reset_ms"]]
        if request["baseline_id"] not in answered:
            baseline_log.append(state_dir, baseline_log.EVENT_BASELINE_SET, at=now, fields={
                "cause": baseline_log.CAUSE_AFTER_RESET, "answers": request["baseline_id"],
                "scope_version": SCOPE_VERSION, "baseline_at": hit["at"],
                "new_baseline_nav_per_unit": f"{hit['nav_per_unit']:.4f}"})


# --- one fire -------------------------------------------------------------------------------------------------

def _record_units(state_dir: Path, rows: list[Mapping[str, Any]], applied: list[Mapping[str, Any]], *,
                  since_ms: int, now: str) -> None:
    """A ``units_changed`` line for each flow landing after the switch that has none yet."""
    lines = [{"event": cash_flows.EVENT_UNITS_CHANGED, "source_event_key": f"units_changed:{f['key']}:{f['kind']}",
              "flow_key": f["key"], "kind": f["kind"], "landed_at": f["at"],
              "units_delta": f"{f['units_delta']:.8f}", "units_after": f"{f['units_after']:.8f}"}
             for f in applied if f["at_ms"] > since_ms]
    held = {r.get("source_event_key") for r in rows if r.get("event") == cash_flows.EVENT_UNITS_CHANGED}
    fresh = [line for line in lines if line["source_event_key"] not in held]
    if fresh:
        cash_flows.commit_unit_lines(state_dir, now=now, build=lambda _existing: fresh)


def _path(state_dir: Path, *, now: str) -> tuple[dict[str, Any], list[dict[str, Any]], int]:
    """(block, trail, the switch's last point in ms), with this fire's lines written. Raises rather than guess."""
    saved = cash_flows.load_state(state_dir)       # before the ledger: a line landing in between is then only newer
    rows = cash_flows.verify(state_dir)
    row = authority_row(rows)
    if row is None:
        raise ToolError(UNIT_AUTHORITY_LINE_MISSING, "the ledger does not hold the switch the baseline log records")
    problem = cash_flows.standing_problem(rows, saved)
    if problem is not None:
        raise ToolError(cash_flows.LEDGER_TAMPERED, f"the ledger does not continue its checkpoint ({problem})")
    since_ms = unit_shadow._ms(row["as_of"])
    if since_ms is None:
        raise ToolError(cash_flows.LEDGER_TAMPERED, "the switch line has no readable time")
    # The path the switch took over must still be there. A lost log, or an older copy of it, is a valid chain that
    # would start again at 100 with no drawdown.
    points = unit_shadow.verify(state_dir)
    first = next((p.get("at") for p in points if p.get("h6_ready") is True), None)
    if first != row["started_at"] or not any(p.get("at") == row["as_of"] for p in points):
        raise ToolError(UNIT_PATH_LOST, "the NAV points no longer hold the path the switch took over")
    _ensure_baseline(state_dir, row, now=now)
    resets = _resets(state_dir)
    block, detail = unit_shadow.walk(points, rows, resets_ms=tuple(sorted(resets)))
    _record_units(state_dir, rows, detail["applied"], since_ms=since_ms, now=now)
    _answer_resets(state_dir, resets, detail["resets_landed"], now=now)
    return block, detail["trail"], since_ms


def judge(state_dir: Path, *, now: str, shadow: Mapping[str, Any]) -> Judgement | None:
    """This fire's verdict by NAV per unit, or None before the switch. ``shadow`` is the block the fire computed;
    a broken one (its point or a chain failed) is not computed around."""
    if standing(state_dir) == OFF:
        return None
    trail: list[dict[str, Any]] = []
    since_ms = 0
    try:
        if shadow.get("state") == unit_shadow.STATE_BROKEN:
            block = dict(shadow)
        else:
            block, trail, since_ms = _path(state_dir, now=now)
    except Exception as exc:  # noqa: BLE001 — a verdict that cannot be computed is withheld, never the raw one
        block, trail = {"state": unit_shadow.STATE_BROKEN,
                        "error": getattr(exc, "reason_code", None) or type(exc).__name__}, []
    # Nothing is left to ask once it is switched, so the board and the door read askable = no.
    block.update({"authority": True, "h6c_askable": False})
    state, drawdown = combined.STATE_UNKNOWN, None
    if block["state"] == unit_shadow.STATE_HELD:
        state = combined.STATE_HELD
    elif block["state"] == unit_shadow.STATE_RUNNING and block.get("as_of") == now:
        drawdown = block["drawdown_pct"]
        state = combined.STATE_BREACHED if drawdown <= combined.DRAWDOWN_LIMIT_PCT else combined.STATE_CLEAR
    return Judgement(block, state, drawdown,
                     _notices(read_told(state_dir), block, state, drawdown, trail, since_ms, now=now))


def overlay(combined_block: dict[str, Any], *, state: str, drawdown_pct: float | None) -> None:
    """Put the unit verdict where the raw one stood, and keep the raw one beside it (HQ4)."""
    combined_block.update({"raw_drawdown_pct": combined_block["drawdown_pct"],
                           "raw_drawdown_state": combined_block["drawdown_state"],
                           "drawdown_basis": BASIS_UNIT, "drawdown_pct": drawdown_pct, "drawdown_state": state})


# --- notices --------------------------------------------------------------------------------------------------

def told_path(state_dir: Path) -> Path:
    return state_dir / TOLD_FILENAME


def read_told(state_dir: Path) -> dict[str, Any]:
    """What Thomas was told. Missing or unreadable is nothing told, as for the raw mark."""
    try:
        body = json.loads(told_path(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


def _write_told(state_dir: Path, changes: Mapping[str, Any], *, now: str) -> None:
    target = told_path(state_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    with locked(target.with_suffix(".lock"), code=UNIT_TOLD_LOCKED, label="holdings unit told"):
        body = {**read_told(state_dir), **changes, "told_at": now}
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(body, sort_keys=True), encoding="utf-8")
        tmp.replace(target)


def mark_told(state_dir: Path, token: str, *, now: str) -> None:
    """Record that the notice ``token`` names was delivered — only after delivery."""
    name, _, value = token.partition("=")
    _write_told(state_dir, {name: value}, now=now)


def _first_deep(trail: list[Mapping[str, Any]], since_ms: int) -> str | None:
    return next((p["at"] for p in trail if p["at_ms"] > since_ms and p["drawdown_pct"] <= Q1_DRAWDOWN_PCT), None)


def _first_high_after(trail: list[Mapping[str, Any]], at: str) -> str | None:
    """The first point after ``at`` above every NAV per unit up to it. A reset peak does not lower that bar."""
    moment = unit_shadow._ms(at)
    if moment is None:
        return None
    high = max((p["nav_per_unit"] for p in trail if p["at_ms"] <= moment), default=None)
    if high is None:
        return None
    return next((p["at"] for p in trail if p["at_ms"] > moment and p["nav_per_unit"] > high), None)


def _notices(told: Mapping[str, Any], block: Mapping[str, Any], state: str, drawdown: float | None,
             trail: list[Mapping[str, Any]], since_ms: int, *, now: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    limit = f"{combined.DRAWDOWN_LIMIT_PCT:.0f}%"
    last = told.get("drawdown") if told.get("drawdown") == combined.STATE_BREACHED else combined.STATE_CLEAR
    if state in (combined.STATE_CLEAR, combined.STATE_BREACHED) and state != last:
        text = (f"[보유 자산] 입출금을 뺀 계좌 전체 낙폭이 고점 대비 {drawdown:+.1f}%입니다 (한도 {limit}, {now} 기준). "
                "알림만이며 아무것도 막지 않습니다." if state == combined.STATE_BREACHED else
                f"[보유 자산] 입출금을 뺀 계좌 전체 낙폭이 한도 안으로 돌아왔습니다: 고점 대비 {drawdown:+.1f}% "
                f"(한도 {limit}, {now} 기준).")
        out.append((f"drawdown={state}", text))
    withheld = block["state"] in (unit_shadow.STATE_HELD, unit_shadow.STATE_BROKEN)
    if withheld and told.get("withheld_day") != now[:10]:      # the UTC day: it turns at 09:00 KST
        if block["state"] == unit_shadow.STATE_HELD:
            why = (f"설명되지 않았거나 평가할 수 없는 입출금 {block.get('held', 0)}건 때문에"
                   if block.get("held_reason") != unit_shadow.HELD_INVALID_NAV else "NAV 기록을 읽을 수 없어")
            what = "Thomas 터미널에서 확인(--flows) 후 해소(--resolve)하면 다시 판정합니다."
        else:
            why, what = f"unit 경로를 계산하지 못해({block.get('error') or block['state']})", "원인을 확인해야 합니다."
        out.append((f"withheld_day={now[:10]}", (
            f"[보유 자산] {why} 낙폭 판정과 {limit} 알림이 보류 중입니다. {what} 풀릴 때까지 하루 한 번 알립니다.")))
    reached = told.get("q1_reached_at")
    if not reached:
        at = _first_deep(trail, since_ms)
        if at:
            out.append((f"q1_reached_at={at}", (
                f"[보유 자산] 입출금을 뺀 계좌 낙폭이 전환 뒤 처음으로 {Q1_DRAWDOWN_PCT:.0f}%에 닿았습니다. 자산배분 Q1"
                "(성장형으로 옮길지)은 회복 뒤 다시 묻습니다. 지금 배분은 바뀌지 않습니다.")))
    elif not told.get("q1_recovered_at"):
        at = _first_high_after(trail, str(reached))
        if at:
            out.append((f"q1_recovered_at={at}", (
                f"[보유 자산] {Q1_DRAWDOWN_PCT:.0f}% 낙폭을 지나 입출금을 뺀 계좌 가치가 새 고점을 세웠습니다. 자산배분 Q1"
                "(성장형으로 옮길지)을 다시 물을 때입니다. 배분은 자동으로 바뀌지 않습니다.")))
    return out
