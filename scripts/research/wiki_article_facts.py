"""Did each coin the top-ten book ever held have an English Wikipedia article on its decision days? (loop §261)

Inputs only, and not one page view: the question is yardstick 1 (coverage) of the Wikipedia page-view row of
``DATA_SOURCE_SURVEY_V0.1`` — of a year's member-decisions, the share whose coin had an article that day —
held to the top-ten frame's own line (:data:`top10_pair.COVER_SHARE` in every span year, ``top10_pair.covers``).

**What is asked of the network, and of whom.** One host and one path, :data:`API`
(``en.wikipedia.org/w/api.php``), and four read-only queries: a title search, a page's categories, the
timestamp of a page's oldest revision, and the move-log entries filed under a title. No page content, no page
view, no other host. Every request carries a ``User-Agent`` with a contact that is read at run time from a file
outside the repository and is never written to an output, a raw file or a log.

**The title rule is the measurement, so it is fixed here and never corrected by hand.** For each held symbol the
names are the recorded CoinGecko id (hyphens as spaces, ``coin_map.json`` as it stands) and then the ticker.
For each name, in order, the first :data:`SEARCH_HITS` search hits for ``"<name> cryptocurrency"`` are tried in
order; a hit is the coin's article when its title carries every word of the searched name as a whole word
(:func:`names_it`) AND one of the page's categories carries a topic mark (:func:`on_topic`). A title accepted for
two symbols is nobody's article (:func:`unshare`). Which way each error pushes: an article the rule misses, or
one deleted since, or one deleted and written again later, lowers the share; a wrong page that passes both
guards raises it.

**Two commands.** ``fetch`` asks and stores every answer raw, printing counts only; a stopped fetch resumes
where it stopped (an answer on file is never asked for again). ``count`` asks nothing: it replays the stored
answers through the same rule and stops BLOCKED on the first request that has no answer on file.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.mvp_runtime import timeutil  # noqa: E402
from runtime.mvp_runtime.cli_common import EXIT_BLOCKED, EXIT_OK, EXIT_USAGE  # noqa: E402
from scripts.research import top10_pair as tp  # noqa: E402

SPEC = "WIKI_ARTICLE_FACTS_V0.1"
SPAN = tp.SPAN
API = "https://en.wikipedia.org/w/api.php"
CLIENT = "top10-article-facts/0.1"
MAXLAG = 5                                 # seconds; the manual's non-aggressive value for Wikimedia wikis
PAUSE_SECONDS = 1.0                        # between two requests, which are made one at a time
RETRIES = 3                                # of one request, on ``maxlag`` or ``ratelimited`` only
WAIT_SECONDS = 5.0                         # the least wait before a retry; doubled each time
QUIET_UTC = ((7, 30), (9, 0))              # the host's factory window: no request is started inside it
SEARCH_HITS = 3
SEARCH_WORD = "cryptocurrency"
TOPIC_MARKS = ("cryptocurrenc", "blockchain")
QUOTE = "USDT"
ANCHORS = ("BTCUSDT", "ETHUSDT", "LTCUSDT", "DOGEUSDT")   # coins whose article is not in doubt: the rule's own check
EXIT_STOPPED = EXIT_BLOCKED                # with an output on stdout: stopped at the rule door (an outcome)
EXIT_NOT_A_RESULT = 4                      # nothing was read: a refused, stopped or incomplete run

Ask = Callable[[Mapping[str, str]], Mapping[str, Any]]


class Stop(Exception):
    """The run cannot go on (rate limit after the retries, the quiet window, the network, a refused request)."""


class Unexpected(Exception):
    """An answer did not have the documented shape. Nothing is read from it."""


class NotOnFile(Exception):
    """``count`` met a request with no stored answer: the fetch is not complete."""


# --- the names ---------------------------------------------------------------------------------------------------

def ticker(symbol: str) -> str:
    """``1000PEPEUSDT`` -> ``PEPE``: the quote and the contract multiplier are not part of the coin's name."""
    match = re.fullmatch(rf"(?:1000000|1000)?([A-Z0-9]+){QUOTE}", symbol)
    if match is None:
        raise Unexpected(f"symbol outside the rule: {symbol}")
    return match.group(1)


def id_words(coin: Mapping[str, Any] | None) -> list[str]:
    """The recorded id's words, without the bare numbers an id carries to tell two listings apart."""
    return [w for w in str((coin or {}).get("coingecko_id") or "").lower().split("-") if w and not w.isdigit()]


def names(symbol: str, coin: Mapping[str, Any] | None) -> list[str]:
    """What is searched for, in order: the id as a phrase, then the ticker. One of them at least."""
    out = [" ".join(id_words(coin)), ticker(symbol)]
    return [n for i, n in enumerate(out) if n and n.lower() not in [o.lower() for o in out[:i]]]


def _whole_words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def names_it(title: str, name: str) -> bool:
    """The title carries every word of the searched name as a whole word (``Bitcoin`` does not name
    ``bitcoin cash``; ``Tron (blockchain)`` names ``tron``)."""
    wanted = _whole_words(name)
    return bool(wanted) and wanted <= _whole_words(title)


def on_topic(categories: Sequence[str]) -> bool:
    return any(mark in category.lower() for category in categories for mark in TOPIC_MARKS)


# --- the four queries (the only requests this module can form) ------------------------------------------------------

def _query(**params: str) -> dict[str, str]:
    return {"action": "query", "format": "json", "maxlag": str(MAXLAG), **params}


def search_request(name: str) -> dict[str, str]:
    return _query(list="search", srsearch=f"{name} {SEARCH_WORD}", srnamespace="0", srlimit=str(SEARCH_HITS),
                  srprop="timestamp")


def categories_request(title: str) -> dict[str, str]:
    return _query(prop="categories", titles=title, cllimit="max", redirects="1")


def first_request(title: str) -> dict[str, str]:
    return _query(prop="revisions", titles=title, rvdir="newer", rvlimit="1", rvprop="timestamp", redirects="1")


def moves_request(title: str) -> dict[str, str]:
    return _query(list="logevents", letype="move", letitle=title, lelimit="max", leprop="title|type|timestamp")


def _body(answer: Mapping[str, Any], key: str, kind: type) -> Any:
    query = answer.get("query") if isinstance(answer, Mapping) else None
    value = query.get(key) if isinstance(query, Mapping) else None
    if not isinstance(value, kind):
        raise Unexpected(f"no query.{key} of the documented shape")
    return value


def _one_page(answer: Mapping[str, Any]) -> Mapping[str, Any]:
    pages = _body(answer, "pages", dict)
    if len(pages) != 1:
        raise Unexpected("one title asked, not one page answered")
    page = next(iter(pages.values()))
    if not isinstance(page, Mapping) or not isinstance(page.get("title"), str):
        raise Unexpected("a page without a title")
    return page


def hits(ask: Ask, name: str) -> list[str]:
    rows = _body(ask(search_request(name)), "search", list)
    if any(not isinstance(row, Mapping) or not isinstance(row.get("title"), str) for row in rows):
        raise Unexpected("a search hit without a title")
    return [row["title"] for row in rows][:SEARCH_HITS]


def page_categories(ask: Ask, title: str) -> tuple[str, list[str]] | None:
    """The page a title leads to (redirects followed) and its categories; None when there is no such page."""
    request, found, resolved = categories_request(title), [], None
    while True:
        answer = ask(request)
        page = _one_page(answer)
        if "missing" in page or "invalid" in page:
            return None
        resolved = page["title"]
        rows = page.get("categories", [])
        if not isinstance(rows, list) or any(not isinstance(r, Mapping) or not isinstance(r.get("title"), str)
                                             for r in rows):
            raise Unexpected("categories of an undocumented shape")
        found += [row["title"] for row in rows]
        more = answer.get("continue")
        if more is None:
            return resolved, found
        if not isinstance(more, Mapping) or "clcontinue" not in more:
            raise Unexpected("a continuation that is not the categories'")
        request = {**categories_request(title), **{k: str(v) for k, v in more.items()}}


def first_revision(ask: Ask, title: str) -> date:
    """The UTC day of the page's oldest revision (its history moves with it when it is renamed)."""
    page = _one_page(ask(first_request(title)))
    rows = page.get("revisions")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], Mapping):
        raise Unexpected("not one oldest revision")
    try:
        return timeutil.parse_iso(str(rows[0].get("timestamp"))).astimezone(timezone.utc).date()
    except (TypeError, ValueError) as error:
        raise Unexpected(f"a revision stamp that does not parse: {error}") from error


def move_entries(ask: Ask, title: str) -> dict[str, Any]:
    """How many move-log entries the log returns under the title. Described only: which side of a move the
    log files an entry under is not stated in the pages read."""
    answer = ask(moves_request(title))
    return {"entries": len(_body(answer, "logevents", list)), "more": "continue" in answer}


# --- the rule ----------------------------------------------------------------------------------------------------

def resolve(ask: Ask, symbol: str, coin: Mapping[str, Any] | None) -> dict[str, Any]:
    """One symbol's row: the first hit, in the registered order, that both guards accept; else no article."""
    tried = 0
    for name in names(symbol, coin):
        for hit in hits(ask, name):
            tried += 1
            if not names_it(hit, name):
                continue
            found = page_categories(ask, hit)
            if found is None or not on_topic(found[1]):
                continue
            title = found[0]
            return {"symbol": symbol, "title": title, "searched": name, "hits_tried": tried,
                    "first": first_revision(ask, title).isoformat(), "moves": move_entries(ask, title),
                    "why_none": None}
    return {"symbol": symbol, "title": None, "searched": None, "hits_tried": tried, "first": None, "moves": None,
            "why_none": "no hit passed both guards"}


def unshare(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """A title accepted for two symbols is nobody's article: both rows count as none."""
    seen: dict[str, int] = {}
    for row in rows:
        if row["title"] is not None:
            seen[row["title"]] = seen.get(row["title"], 0) + 1
    return [{**row, "first": None, "why_none": "title shared with another symbol"}
            if row["title"] is not None and seen[row["title"]] > 1 else dict(row) for row in rows]


def table(ask: Ask, held: Sequence[str], coins: Mapping[str, Any]) -> list[dict[str, Any]]:
    return unshare([resolve(ask, symbol, coins.get(symbol)) for symbol in sorted(held)])


def rule_door(rows: Sequence[Mapping[str, Any]], span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The rule's own check, read before the line: every anchor has an article older than the span. A miss
    means the rule broke, not that the coin has no article; the line is then not read."""
    by_symbol = {row["symbol"]: row for row in rows}
    missed = [a for a in ANCHORS
              if (by_symbol.get(a) or {}).get("first") is None or date.fromisoformat(by_symbol[a]["first"]) >= span[0]]
    return {"anchors": list(ANCHORS), "missed": missed, "passes": not missed}


def monthly_members(recorded: Mapping[str, Any]) -> dict[date, list[str]]:
    return {date.fromisoformat(month): list(members) for month, members in (recorded.get("top10") or {}).items()}


def coverage(rows: Sequence[Mapping[str, Any]], monthly: Mapping[date, Sequence[str]],
             span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """Of each year's member-decisions (``top10_pair.decisions``; every member counts, no bar is asked for), those
    whose coin had its article on or before the decision day. The line is ``top10_pair.covers`` as it stands."""
    first = {row["symbol"]: date.fromisoformat(row["first"]) for row in rows if row["first"] is not None}
    years: dict[int, dict[str, Any]] = {y: {"cells": 0, "filled": 0} for y in range(span[0].year, span[1].year + 1)}
    for day, members in tp.decisions(monthly, span):
        for symbol in members:
            years[day.year]["cells"] += 1
            years[day.year]["filled"] += symbol in first and first[symbol] <= day
    for row in years.values():
        row["share"] = round(row["filled"] / row["cells"], 4) if row["cells"] else None
    return {"years": {str(y): years[y] for y in sorted(years)}, "passes": tp.covers(years)}


def reading(rows: Sequence[Mapping[str, Any]], monthly: Mapping[date, Sequence[str]],
            span: tuple[date, date] = SPAN) -> dict[str, Any]:
    """The whole result. The rule door first; the line only behind it."""
    door = rule_door(rows, span)
    body: dict[str, Any] = {"table": list(rows), "doors": {"rule": door},
                            "with_article": sum(row["first"] is not None for row in rows), "symbols": len(rows)}
    if not door["passes"]:
        return {**body, "outcome": "STOPPED", "stopped_at": "rule"}
    line = coverage(rows, monthly, span)
    body["doors"]["coverage"] = line
    return {**body, "outcome": "PASS" if line["passes"] else "CLOSED"}


# --- asking, storing, replaying --------------------------------------------------------------------------------------

def request_key(params: Mapping[str, str]) -> str:
    return hashlib.sha256(urllib.parse.urlencode(sorted(params.items())).encode("utf-8")).hexdigest()[:24]


def in_quiet_window(now: datetime) -> bool:
    minute = now.astimezone(timezone.utc).hour * 60 + now.astimezone(timezone.utc).minute
    return QUIET_UTC[0][0] * 60 + QUIET_UTC[0][1] <= minute < QUIET_UTC[1][0] * 60 + QUIET_UTC[1][1]


def read_contact(path: Path) -> str:
    """The contact for the ``User-Agent``, from a file outside the repository. Refused when it is not there."""
    try:
        contact = path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise Stop("WIKI_CONTACT_MISSING: the contact file cannot be read") from error
    if not contact or "\n" in contact or ROOT in path.resolve().parents:
        raise Stop("WIKI_CONTACT_MISSING: one line, in a file outside the repository")
    return contact


def http_get(url: str, headers: Mapping[str, str], timeout: float = 30.0) -> tuple[bytes, Mapping[str, str]]:
    """The one place a socket is opened, and only to :data:`API`."""
    if not url.startswith(API + "?"):
        raise Stop("WIKI_HOST_REFUSED: only the registered host and path are asked")
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 — fixed https host
            return response.read(), dict(response.headers.items())
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise Stop(f"WIKI_NETWORK: {type(error).__name__}") from error


class Store:
    """The answers on file, one JSON per request, keyed by the request. Asked once; replayed after."""

    def __init__(self, raw: Path) -> None:
        self.raw = raw
        self.replayed = 0

    def path(self, params: Mapping[str, str]) -> Path:
        return self.raw / f"{request_key(params)}.json"

    def get(self, params: Mapping[str, str]) -> Mapping[str, Any] | None:
        path = self.path(params)
        if not path.exists():
            return None
        kept = json.loads(path.read_text(encoding="utf-8"))
        if kept.get("request") != dict(params):
            raise Unexpected("a stored answer filed under another request")
        self.replayed += 1
        return kept["answer"]

    def put(self, params: Mapping[str, str], answer: Mapping[str, Any]) -> None:
        self.raw.mkdir(parents=True, exist_ok=True)
        self.path(params).write_text(json.dumps({"request": dict(params), "answer": answer}, sort_keys=True),
                                     encoding="utf-8")

    def replay(self, params: Mapping[str, str]) -> Mapping[str, Any]:
        answer = self.get(params)
        if answer is None:
            raise NotOnFile(request_key(params))
        return answer


class Asker:
    """Replay first; else one request at a time to :data:`API`, paused, retried only on lag or rate limit."""

    def __init__(self, store: Store, contact: str, get: Callable[..., tuple[bytes, Mapping[str, str]]] = http_get,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.store, self.get, self.sleep, self.clock = store, get, sleep, clock
        self.headers = {"User-Agent": f"{CLIENT} ({contact})", "Accept-Encoding": "gzip"}
        self.asked = 0

    def __call__(self, params: Mapping[str, str]) -> Mapping[str, Any]:
        kept = self.store.get(params)
        if kept is not None:
            return kept
        url = f"{API}?{urllib.parse.urlencode(sorted(params.items()))}"
        for attempt in range(RETRIES + 1):
            if in_quiet_window(self.clock()):
                raise Stop("WIKI_QUIET_WINDOW: no request is started between 07:30 and 09:00 UTC")
            self.sleep(PAUSE_SECONDS)
            raw, headers = self.get(url, self.headers)
            self.asked += 1
            lowered = {k.lower(): v for k, v in headers.items()}
            if lowered.get("content-encoding") == "gzip":
                raw = gzip.decompress(raw)
            try:
                answer = json.loads(raw.decode("utf-8"))
            except ValueError as error:
                raise Stop("WIKI_NOT_JSON: the answer is not JSON") from error
            code = (answer.get("error") or {}).get("code") if isinstance(answer, Mapping) else "not-an-object"
            if code is None:
                self.store.put(params, answer)
                return answer
            if code not in ("maxlag", "ratelimited") or attempt == RETRIES:
                raise Stop(f"WIKI_API_ERROR: {code}")
            try:
                asked_wait = float(lowered.get("retry-after", 0))
            except ValueError:
                asked_wait = 0.0
            self.sleep(max(asked_wait, WAIT_SECONDS * 2 ** attempt))
        raise Stop("WIKI_API_ERROR: retries used")       # pragma: no cover — the loop always returns or raises


# --- the commands ----------------------------------------------------------------------------------------------------

def held_symbols(monthly: Mapping[date, Sequence[str]], span: tuple[date, date] = SPAN) -> list[str]:
    """Every symbol that is a member at a decision of the span (the months before it are not counted)."""
    return sorted({symbol for _day, members in tp.decisions(monthly, span) for symbol in members})


def _emit(body: Mapping[str, Any], command: str) -> None:
    head = {"measured_at": timeutil.utc_now_iso(), "spec": SPEC, "command": command,
            "span": [d.isoformat() for d in SPAN], "host": urllib.parse.urlsplit(API).netloc,
            "reads": "article facts only: titles, first-revision days, move-log counts; no page view, no content"}
    print(json.dumps({**head, **body}, indent=1, sort_keys=True, ensure_ascii=False))


def _load(path: Path | None, what: str) -> Any:
    if path is None:
        raise ValueError(f"needs --{what}")
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wiki_article_facts", description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("fetch", "count"))
    parser.add_argument("--members", type=Path, default=None, help="the recorded members-top10.json")
    parser.add_argument("--coin-map", type=Path, default=None, help="the recorded coin_map.json")
    parser.add_argument("--raw", type=Path, default=None, help="where the answers are kept, one file per request")
    parser.add_argument("--contact-file", type=Path, default=None, help="fetch: one line, outside the repository")
    args = parser.parse_args(argv)
    try:
        monthly = monthly_members(_load(args.members, "members"))
        coins = _load(args.coin_map, "coin-map")
        if args.raw is None:
            raise ValueError("needs --raw")
    except (OSError, ValueError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return EXIT_USAGE
    held = held_symbols(monthly)
    store = Store(args.raw)
    if args.command == "fetch":
        try:
            if args.contact_file is None:
                raise Stop("WIKI_CONTACT_MISSING: fetch needs --contact-file")
            asker = Asker(store, read_contact(args.contact_file))
            rows = table(asker, held, coins)
        except (Stop, Unexpected) as error:
            print(f"BLOCKED: {error}", file=sys.stderr)
            return EXIT_NOT_A_RESULT
        _emit({"symbols": len(rows), "asked": asker.asked, "replayed": store.replayed, "complete": True}, "fetch")
        return EXIT_OK
    try:
        rows = table(store.replay, held, coins)
    except NotOnFile as error:
        print(f"BLOCKED: no stored answer for request {error}; the fetch is not complete", file=sys.stderr)
        return EXIT_NOT_A_RESULT
    except Unexpected as error:
        print(f"BLOCKED: {error}", file=sys.stderr)
        return EXIT_NOT_A_RESULT
    body = reading(rows, monthly)
    _emit({**body, "answers_read": store.replayed,
           "decisions": len(tp.decisions(monthly, SPAN))}, "count")
    return EXIT_STOPPED if body["outcome"] == "STOPPED" else EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
