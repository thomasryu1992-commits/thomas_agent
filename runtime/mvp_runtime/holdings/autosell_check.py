"""Where the month's sell check stands, as words and dates: the file, its notice, and nothing that can order.

Apart from ``autosell`` so the Claude read door can read the word (``holdings_status`` v1.4) without loading the
modules that place orders. ``autosell.watch_check`` decides the word on every holdings fire (Thomas 2026-12-28);
``docs/history/2026-12-28-autosell-check-watch.md`` says why.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from ..errors import ToolError

CHECK_FILENAME = "holdings_autosell_check.json"
CHECK_RECORD_TYPE = "holdings_autosell_check.v1"
AUTOSELL_REFUSED = "HOLDINGS_AUTOSELL_REFUSED"

# What one look at the month can say. Words only: the file, the notice and the Claude door carry no instrument,
# amount or plan reason. Only a verdict closes the month (``autosell.refresh``); the waiting words are its normal
# course.
CHECK_VERDICTS = ("not_due", "nothing_to_sell", "drafted")
CHECK_WAITING = ("before_check_day", "not_trading_day", "scenario_active")
CHECK_NOT_RUN = "not_run"
CHECK_ERROR = "error"
CHECK_BLOCKED = {
    "plan_refused": "자산 자료가 불완전하거나 오래돼 계산하지 못함(--rebalance에 이유가 나옵니다)",
    "classification_unreadable": "종목 분류 파일을 읽지 못함",
    CHECK_NOT_RUN: "보유 자산 갱신이 끝나지 않아 점검까지 가지 못함",
    CHECK_ERROR: "점검 중 오류",
}
CHECK_STATES = (*CHECK_VERDICTS, *CHECK_WAITING, *CHECK_BLOCKED)
ERROR_CODE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,63}\Z")


# --- the sell files' one reader and writer (``autosell`` uses both) -----------------------------------------------

def read_file(target: Path) -> dict[str, Any]:
    if not target.exists():
        return {}
    try:
        body = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ToolError(AUTOSELL_REFUSED, f"{target.name} does not parse") from None
    return body if isinstance(body, dict) else {}


def write_file(target: Path, body: Mapping[str, Any], record_type: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps({**body, "record_type": record_type}, ensure_ascii=False, sort_keys=True, indent=1),
                   encoding="utf-8")
    tmp.replace(target)


# --- the check's file and its notice -----------------------------------------------------------------------------

def check_path(state_dir: Path) -> Path:
    return state_dir / CHECK_FILENAME


def read_check(state_dir: Path) -> dict[str, Any]:
    return read_file(check_path(state_dir))


def last_check(state_dir: Path) -> dict[str, Any]:
    """The last look, or nothing when the file does not parse: the next fire writes it whole again."""
    try:
        return read_check(state_dir)
    except ToolError:
        return {}


def write_check(state_dir: Path, body: Mapping[str, Any]) -> None:
    write_file(check_path(state_dir), body, CHECK_RECORD_TYPE)


def check_notice(state_dir: Path) -> tuple[str, str] | None:
    """The one message a blocked month gets, once it is overdue: the reason in words. (month, text)."""
    body = read_check(state_dir)
    month = body.get("month")
    if not body.get("overdue") or body.get("state") not in CHECK_BLOCKED or body.get("told_month") == month:
        return None
    code = f" {body['error']}" if body.get("error") else ""
    return str(month), (f"[보유 자산] {month} 매도 점검이 {body['blocked_since']}부터 끝나지 못하고 있습니다 — 이유: "
                        f"{CHECK_BLOCKED[body['state']]}{code}. 이번 달 매도안은 아직 없습니다. 원인이 풀리면 다음 "
                        "실행에서 저절로 점검합니다.")


def mark_check_told(state_dir: Path, month: str) -> None:
    body = read_check(state_dir)
    if body:
        write_check(state_dir, {**body, "told_month": month})
