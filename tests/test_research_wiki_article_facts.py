"""The article-facts count (loop §261): the title rule, the two doors, and what may be asked of the network.

No test opens a socket: the API is a table in memory, reached either as the rule's ``ask`` or through the
module's own asker with its ``get`` replaced.
"""

from __future__ import annotations

import gzip
import json
import urllib.parse
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from scripts.research import wiki_article_facts as wf

CRYPTO = ["Category:Cryptocurrencies", "Category:2009 software"]
CHAIN = ["Category:Blockchains"]
FILM = ["Category:1982 films"]
NOON = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


class Wiki:
    """The four queries answered from tables, in the documented shapes. Every request is kept."""

    def __init__(self, search=None, pages=None, first=None, moves=None, page_size=500):
        self.search, self.pages, self.first, self.moves = search or {}, pages or {}, first or {}, moves or {}
        self.page_size = page_size
        self.calls: list[dict[str, str]] = []

    def _find(self, title):
        """A page by the title asked for, or by the title it now carries (a redirect's target)."""
        return self.pages.get(title) or next((p for p in self.pages.values() if p["title"] == title), None)

    def _page(self, title, **extra):
        page = self._find(title)
        if page is None:
            return {"query": {"pages": {"-1": {"ns": 0, "title": title, "missing": ""}}}}
        return {"query": {"pages": {"7": {"pageid": 7, "ns": 0, "title": page["title"], **extra}}}}

    def __call__(self, params):
        self.calls.append(dict(params))
        assert params["action"] == "query" and params["format"] == "json" and params["maxlag"] == "5"
        if params.get("list") == "search":
            titles = self.search.get(params["srsearch"], [])
            return {"query": {"search": [{"ns": 0, "title": t, "pageid": i} for i, t in enumerate(titles)]}}
        if params.get("list") == "logevents":
            return {"query": {"logevents": [{"type": "move"}] * self.moves.get(params["letitle"], 0)}}
        if params.get("prop") == "categories":
            page = self._find(params["titles"])
            if page is None:
                return self._page(params["titles"])
            start = int(params.get("clcontinue", 0))
            cats = page["categories"][start:start + self.page_size]
            answer = self._page(params["titles"], categories=[{"ns": 14, "title": c} for c in cats])
            if start + self.page_size < len(page["categories"]):
                answer["continue"] = {"clcontinue": str(start + self.page_size), "continue": "||"}
            return answer
        if params.get("prop") == "revisions":
            return self._page(params["titles"], revisions=[{"timestamp": self.first[params["titles"]]}])
        raise AssertionError(f"a request outside the four: {params}")


def world() -> Wiki:
    return Wiki(
        search={"bitcoin cryptocurrency": ["Cryptocurrency", "Bitcoin", "Bitcoin Cash"],
                "bitcoin cash cryptocurrency": ["Bitcoin", "Bitcoin Cash"],
                "tron cryptocurrency": ["Tron", "Tron (cryptocurrency)"],
                "binancecoin cryptocurrency": ["Binance"],
                "BNB cryptocurrency": ["Binance", "BNB Chain"],
                "ethereum cryptocurrency": ["Ethereum"], "litecoin cryptocurrency": ["Litecoin"],
                "dogecoin cryptocurrency": ["Dogecoin"],
                "newcoin cryptocurrency": [], "NEW cryptocurrency": ["New York"]},
        pages={"Bitcoin": {"title": "Bitcoin", "categories": CRYPTO},
               "Bitcoin Cash": {"title": "Bitcoin Cash", "categories": CRYPTO},
               "Tron": {"title": "Tron", "categories": FILM},
               "Tron (cryptocurrency)": {"title": "Tron (blockchain)", "categories": CHAIN},
               "BNB Chain": {"title": "BNB Chain", "categories": CHAIN},
               "Ethereum": {"title": "Ethereum", "categories": CHAIN},
               "Litecoin": {"title": "Litecoin", "categories": CRYPTO},
               "Dogecoin": {"title": "Dogecoin", "categories": CRYPTO},
               "New York": {"title": "New York", "categories": ["Category:States"]}},
        first={"Bitcoin": "2009-03-08T16:41:07Z", "Bitcoin Cash": "2017-07-23T01:02:03Z",
               "Tron (blockchain)": "2018-01-05T00:00:00Z", "BNB Chain": "2021-06-01T23:59:59Z",
               "Ethereum": "2014-01-27T00:00:00Z", "Litecoin": "2011-11-01T00:00:00Z",
               "Dogecoin": "2013-12-20T00:00:00Z"},
        moves={"Tron (blockchain)": 2})


COINS = {"BTCUSDT": {"coingecko_id": "bitcoin"}, "BCHUSDT": {"coingecko_id": "bitcoin-cash"},
         "TRXUSDT": {"coingecko_id": "tron"}, "BNBUSDT": {"coingecko_id": "binancecoin"},
         "ETHUSDT": {"coingecko_id": "ethereum"}, "LTCUSDT": {"coingecko_id": "litecoin"},
         "DOGEUSDT": {"coingecko_id": "dogecoin"}, "NEWUSDT": {"coingecko_id": "newcoin"}}
HELD = sorted(COINS)


def rows_by_symbol(wiki=None):
    return {row["symbol"]: row for row in wf.table(wiki or world(), HELD, COINS)}


# --- the names ---------------------------------------------------------------------------------------------------

def test_the_ticker_drops_the_quote_and_the_contract_multiplier_and_refuses_another_shape():
    assert [wf.ticker(s) for s in ("BTCUSDT", "1000PEPEUSDT", "1000000MOGUSDT", "1INCHUSDT")] == [
        "BTC", "PEPE", "MOG", "1INCH"]
    with pytest.raises(wf.Unexpected):
        wf.ticker("BTCBUSD")


def test_the_names_are_the_id_as_a_phrase_then_the_ticker_once():
    assert wf.names("AVAXUSDT", {"coingecko_id": "avalanche-2"}) == ["avalanche", "AVAX"]
    assert wf.names("BCHUSDT", {"coingecko_id": "bitcoin-cash"}) == ["bitcoin cash", "BCH"]
    assert wf.names("1000PEPEUSDT", {"coingecko_id": "pepe"}) == ["pepe"]          # the ticker is the same word
    assert wf.names("XUSDT", None) == ["X"] == wf.names("XUSDT", {"coingecko_id": None})


def test_a_title_names_the_coin_only_with_every_word_of_the_searched_name_as_a_whole_word():
    assert wf.names_it("Bitcoin Cash", "bitcoin cash") and wf.names_it("Tron (blockchain)", "tron")
    assert wf.names_it("EOS.IO", "EOS")
    assert not wf.names_it("Bitcoin", "bitcoin cash")           # one word of two
    assert not wf.names_it("Binance", "binancecoin") and not wf.names_it("Electronics", "tron")   # part of a word
    assert not wf.names_it("Anything", "")


def test_the_topic_is_read_from_the_category_names_only():
    assert wf.on_topic(["Category:People", "Category:Cryptocurrency projects"]) and wf.on_topic(CHAIN)
    assert not wf.on_topic(FILM) and not wf.on_topic([])


# --- the rule ----------------------------------------------------------------------------------------------------

def test_the_first_hit_that_passes_both_guards_is_the_article_in_the_registered_order():
    rows = rows_by_symbol()
    assert rows["BTCUSDT"]["title"] == "Bitcoin" and rows["BTCUSDT"]["hits_tried"] == 2     # past "Cryptocurrency"
    assert rows["BTCUSDT"]["first"] == "2009-03-08" and rows["BTCUSDT"]["searched"] == "bitcoin"
    assert rows["BCHUSDT"]["title"] == "Bitcoin Cash"           # "Bitcoin" came first and does not name it
    assert rows["BNBUSDT"]["title"] == "BNB Chain" and rows["BNBUSDT"]["searched"] == "BNB"  # the second name
    assert rows["BNBUSDT"]["hits_tried"] == 3


def test_a_page_that_names_the_coin_but_is_off_topic_is_passed_over_and_a_redirect_is_followed():
    wiki = world()
    row = rows_by_symbol(wiki)["TRXUSDT"]
    assert row["title"] == "Tron (blockchain)" and row["first"] == "2018-01-05"       # the film is not the coin
    assert row["moves"] == {"entries": 2, "more": False}
    asked = [c["titles"] for c in wiki.calls if c.get("prop") == "revisions"]
    assert "Tron (blockchain)" in asked and "Tron (cryptocurrency)" not in asked and "Tron" not in asked


def test_no_hit_and_a_hit_that_names_nothing_are_both_no_article():
    row = rows_by_symbol()["NEWUSDT"]
    assert row["title"] is None and row["first"] is None and row["hits_tried"] == 1
    assert row["why_none"] == "no hit passed both guards"


def test_a_title_accepted_for_two_symbols_is_nobodys_article():
    rows = wf.unshare([{"symbol": "A", "title": "T", "first": "2015-01-01", "why_none": None},
                       {"symbol": "B", "title": "T", "first": "2015-01-01", "why_none": None},
                       {"symbol": "C", "title": "U", "first": "2016-01-01", "why_none": None},
                       {"symbol": "D", "title": None, "first": None, "why_none": "no hit passed both guards"}])
    assert [r["first"] for r in rows] == [None, None, "2016-01-01", None]
    assert rows[0]["why_none"] == rows[1]["why_none"] == "title shared with another symbol"
    assert rows[0]["title"] == "T" and rows[3]["why_none"] == "no hit passed both guards"


def test_only_the_four_registered_queries_are_formed_and_none_asks_for_content_or_views():
    wiki = world()
    wf.table(wiki, HELD, COINS)
    kinds = {(c.get("list"), c.get("prop")) for c in wiki.calls}
    assert kinds == {("search", None), (None, "categories"), (None, "revisions"), ("logevents", None)}
    for call in wiki.calls:
        assert set(call) <= {"action", "format", "maxlag", "list", "prop", "titles", "redirects", "srsearch",
                             "srnamespace", "srlimit", "srprop", "cllimit", "clcontinue", "continue", "rvdir",
                             "rvlimit", "rvprop", "letype", "letitle", "lelimit", "leprop"}
        assert call.get("rvprop", "timestamp") == "timestamp" and call.get("srprop", "timestamp") == "timestamp"
        assert call.get("srlimit", "3") == "3" and call.get("rvdir", "newer") == "newer"
        assert call.get("rvlimit", "1") == "1" and call.get("letype", "move") == "move"
        assert call.get("srnamespace", "0") == "0"
        if "prop" in call:                                     # a title is always followed to the page it leads to
            assert call["redirects"] == "1"
        assert call.get("cllimit", "max") == "max"


def test_two_symbols_that_reach_one_title_both_come_out_of_the_table_without_an_article():
    wiki = Wiki(search={"terra cryptocurrency": ["Terra (blockchain)"]},
                pages={"Terra (blockchain)": {"title": "Terra (blockchain)", "categories": CHAIN}},
                first={"Terra (blockchain)": "2019-05-01T00:00:00Z"})
    rows = wf.table(wiki, ["LUNAUSDT", "LUNA2USDT"], {"LUNAUSDT": {"coingecko_id": "terra"},
                                                     "LUNA2USDT": {"coingecko_id": "terra"}})
    assert [r["symbol"] for r in rows] == ["LUNA2USDT", "LUNAUSDT"]          # in the symbols' own order
    assert [r["title"] for r in rows] == ["Terra (blockchain)"] * 2 and [r["first"] for r in rows] == [None, None]
    assert {r["why_none"] for r in rows} == {"title shared with another symbol"}


def test_categories_are_read_to_the_end_of_a_continuation():
    wiki = Wiki(pages={"P": {"title": "P", "categories": ["Category:A", "Category:B", "Category:Blockchains"]}},
                page_size=1)
    assert wf.page_categories(wiki, "P") == ("P", ["Category:A", "Category:B", "Category:Blockchains"])
    assert [c.get("clcontinue") for c in wiki.calls] == [None, "1", "2"]
    assert wf.page_categories(wiki, "Nowhere") is None


@pytest.mark.parametrize("answer", [
    {}, {"query": {}}, {"query": {"search": {}}}, {"query": {"search": [{"ns": 0}]}},
])
def test_a_search_answer_of_another_shape_is_refused_not_read(answer):
    with pytest.raises(wf.Unexpected):
        wf.hits(lambda _params: answer, "bitcoin")


@pytest.mark.parametrize("page", [
    {"title": "P"}, {"title": "P", "revisions": []}, {"title": "P", "revisions": [{"timestamp": "yesterday"}]},
    {"title": "P", "revisions": [{"timestamp": "2015-01-01T00:00:00Z"}, {"timestamp": "2016-01-01T00:00:00Z"}]},
])
def test_an_oldest_revision_answer_of_another_shape_is_refused_not_read(page):
    with pytest.raises(wf.Unexpected):
        wf.first_revision(lambda _params: {"query": {"pages": {"1": page}}}, "P")
    with pytest.raises(wf.Unexpected):
        wf.first_revision(lambda _params: {"query": {"pages": {"1": page, "2": page}}}, "P")


# --- the doors ---------------------------------------------------------------------------------------------------

def monthly(members_2020, members_later=None):
    out = {}
    for year in range(2020, 2025):
        for month in range(1, 13):
            out[date(year, month, 1)] = list(members_2020 if year == 2020 else (members_later or members_2020))
    return out


def row(symbol, first):
    return {"symbol": symbol, "title": symbol.lower() if first else None, "first": first, "why_none": None}


def test_the_rule_door_is_every_anchor_with_an_article_older_than_the_span():
    good = [row(a, "2015-06-01") for a in wf.ANCHORS]
    assert wf.rule_door(good) == {"anchors": list(wf.ANCHORS), "missed": [], "passes": True}
    late = good[:-1] + [row(wf.ANCHORS[-1], "2020-01-01")]          # the span's first day is not before it
    assert wf.rule_door(late)["missed"] == [wf.ANCHORS[-1]] and not wf.rule_door(late)["passes"]
    assert wf.rule_door(good[:-1] + [row(wf.ANCHORS[-1], "2019-12-31")])["passes"]
    assert wf.rule_door(good[1:])["missed"] == [wf.ANCHORS[0]]      # an anchor with no row at all
    assert wf.rule_door([row(wf.ANCHORS[0], None)] + good[1:])["missed"] == [wf.ANCHORS[0]]


def test_a_member_decision_is_covered_from_the_day_of_the_first_revision_on():
    ten = [f"C{i}USDT" for i in range(10)]
    days = wf.tp.decisions(monthly(ten), wf.SPAN)
    first_day = days[0][0]
    rows = [row(s, "2015-01-01") for s in ten[:9]] + [row(ten[9], days[1][0].isoformat())]
    years = wf.coverage(rows, monthly(ten))["years"]
    in_2020 = sum(1 for d, _m in days if d.year == 2020)
    assert years["2020"]["cells"] == 10 * in_2020 and years["2020"]["filled"] == 10 * in_2020 - 1
    assert first_day.year == 2020 and years["2021"]["filled"] == years["2021"]["cells"]
    assert sorted(years) == ["2020", "2021", "2022", "2023", "2024"]


def test_the_line_is_ninety_percent_in_every_year_on_the_counts_as_counted():
    ten = [f"C{i}USDT" for i in range(10)]
    nine = [row(s, "2015-01-01") for s in ten[:9]] + [row(ten[9], None)]
    assert wf.coverage(nine, monthly(ten))["passes"]                     # exactly nine of ten fills the line
    assert {y["share"] for y in wf.coverage(nine, monthly(ten))["years"].values()} == {0.9}
    eight = nine[:8] + [row(ten[8], None), row(ten[9], None)]
    assert not wf.coverage(eight, monthly(ten))["passes"]
    one_year = nine[:8] + [row(ten[8], "2021-01-01"), row(ten[9], None)]  # 2020 alone is under the line
    line = wf.coverage(one_year, monthly(ten))
    assert not line["passes"] and line["years"]["2020"]["share"] == 0.8 and line["years"]["2021"]["share"] == 0.9


def test_the_reading_reads_the_line_only_behind_the_rule_door():
    ten = list(wf.ANCHORS) + [f"C{i}USDT" for i in range(6)]
    good = [row(s, "2015-01-01") for s in ten]
    passed = wf.reading(good, monthly(ten))
    assert passed["outcome"] == "PASS" and passed["doors"]["coverage"]["passes"] and passed["with_article"] == 10
    closed = wf.reading(good[:8] + [row(ten[8], None), row(ten[9], None)], monthly(ten))
    assert closed["outcome"] == "CLOSED" and closed["doors"]["rule"]["passes"]
    broke = wf.reading([row(ten[0], None)] + good[1:], monthly(ten))
    assert broke["outcome"] == "STOPPED" and broke["stopped_at"] == "rule" and "coverage" not in broke["doors"]


def test_the_held_symbols_are_the_members_at_the_spans_decisions():
    before = {date(2019, 12, 1): ["OLDUSDT"] * 1, **monthly(["AUSDT", "BUSDT"])}
    assert wf.held_symbols(before) == ["AUSDT", "BUSDT"]


# --- asking, storing, replaying --------------------------------------------------------------------------------------

class Net:
    """The module's ``get`` over a :class:`Wiki`: the URL is parsed back, the answer goes out as bytes."""

    def __init__(self, wiki, errors=(), zipped=False):
        self.wiki, self.errors, self.zipped = wiki, list(errors), zipped
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []

    def __call__(self, url, headers):
        self.urls.append(url)
        self.headers.append(dict(headers))
        if self.errors:
            code, extra = self.errors.pop(0)
            return json.dumps({"error": {"code": code}}).encode(), extra
        split = urllib.parse.urlsplit(url)
        answer = self.wiki(dict(urllib.parse.parse_qsl(split.query)))
        raw = json.dumps(answer).encode()
        return (gzip.compress(raw), {"Content-Encoding": "gzip"}) if self.zipped else (raw, {})


def asker(tmp_path, net, contact="someone@example.org", clock=lambda: NOON):
    waits: list[float] = []
    made = wf.Asker(wf.Store(tmp_path / "raw"), contact, get=net, sleep=waits.append, clock=clock)
    return made, waits


def test_every_request_goes_to_the_one_host_and_path_one_at_a_time_with_the_contact_in_the_user_agent(tmp_path):
    net = Net(world(), zipped=True)
    made, waits = asker(tmp_path, net)
    wf.table(made, HELD, COINS)
    assert net.urls and all(u.startswith("https://en.wikipedia.org/w/api.php?") for u in net.urls)
    assert all(h == {"User-Agent": "top10-article-facts/0.1 (someone@example.org)", "Accept-Encoding": "gzip"}
               for h in net.headers)
    assert made.asked == len(net.urls) == len(waits) and set(waits) == {wf.PAUSE_SECONDS}


def test_the_socket_opens_for_the_registered_address_only():
    for url in ("https://en.wikipedia.org/w/index.php?title=Bitcoin", "https://wikimedia.org/api/rest_v1/metrics",
                "https://en.wikipedia.org.example.org/w/api.php?x=1", "http://en.wikipedia.org/w/api.php?x=1",
                "https://en.wikipedia.org/w/api.php"):
        with pytest.raises(wf.Stop, match="WIKI_HOST_REFUSED"):
            wf.http_get(url, {})


def test_the_contact_never_reaches_a_stored_answer_or_the_output(tmp_path, capsys):
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in monthly(HELD).items()}}))
    coin_map = tmp_path / "coins.json"
    coin_map.write_text(json.dumps(COINS))
    contact = tmp_path / "contact"
    contact.write_text("someone@example.org\n")
    net = Net(world())
    original = wf.http_get
    wf.http_get = net
    try:
        made = wf.Asker(wf.Store(tmp_path / "raw"), wf.read_contact(contact), get=net, sleep=lambda _s: None,
                        clock=lambda: NOON)
        wf.table(made, HELD, COINS)
    finally:
        wf.http_get = original
    kept = "".join(p.read_text() for p in (tmp_path / "raw").iterdir())
    assert "someone@example.org" not in kept and "User-Agent" not in kept
    code = wf.main(["count", "--members", str(members), "--coin-map", str(coin_map), "--raw", str(tmp_path / "raw")])
    out = capsys.readouterr()
    assert code == wf.EXIT_OK and "someone@example.org" not in out.out + out.err
    body = json.loads(out.out)
    assert body["outcome"] == "CLOSED" and body["command"] == "count" and body["symbols"] == 8
    assert body["answers_read"] > 0 and body["host"] == "en.wikipedia.org"
    assert {r["symbol"]: r["title"] for r in body["table"]}["TRXUSDT"] == "Tron (blockchain)"


def test_a_missing_contact_is_a_typed_refusal_before_any_request(tmp_path, capsys, monkeypatch):
    with pytest.raises(wf.Stop, match="WIKI_CONTACT_MISSING"):
        wf.read_contact(tmp_path / "nowhere")
    empty = tmp_path / "empty"
    empty.write_text("  \n")
    two = tmp_path / "two"
    two.write_text("a@example.org\nb@example.org\n")
    for path in (empty, two):
        with pytest.raises(wf.Stop, match="WIKI_CONTACT_MISSING"):
            wf.read_contact(path)
    (tmp_path / "repo" / "notes").mkdir(parents=True)
    (tmp_path / "out").mkdir()
    for folder in ("repo/notes", "out"):
        (tmp_path / folder / "contact").write_text("someone@example.org\n")
    monkeypatch.setattr(wf, "ROOT", tmp_path / "repo")
    assert wf.read_contact(tmp_path / "out" / "contact") == "someone@example.org"
    with pytest.raises(wf.Stop, match="WIKI_CONTACT_MISSING"):           # one good line, but inside the repository
        wf.read_contact(tmp_path / "repo" / "notes" / "contact")
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in monthly(HELD).items()}}))
    coin_map = tmp_path / "coins.json"
    coin_map.write_text(json.dumps(COINS))
    code = wf.main(["fetch", "--members", str(members), "--coin-map", str(coin_map), "--raw", str(tmp_path / "raw")])
    out = capsys.readouterr()
    assert code == wf.EXIT_NOT_A_RESULT and "WIKI_CONTACT_MISSING" in out.err and out.out == ""
    assert not (tmp_path / "raw").exists()


def test_lag_and_rate_limit_are_waited_out_and_retried_a_fixed_number_of_times(tmp_path):
    net = Net(world(), errors=[("maxlag", {"Retry-After": "7"}), ("ratelimited", {})])
    made, waits = asker(tmp_path, net)
    assert wf.hits(made, "bitcoin") == ["Cryptocurrency", "Bitcoin", "Bitcoin Cash"]
    assert waits == [wf.PAUSE_SECONDS, 7.0, wf.PAUSE_SECONDS, 10.0, wf.PAUSE_SECONDS] and made.asked == 3
    net = Net(world(), errors=[("maxlag", {})] * (wf.RETRIES + 1))
    made, waits = asker(tmp_path / "again", net)
    with pytest.raises(wf.Stop, match="WIKI_API_ERROR: maxlag"):
        wf.hits(made, "bitcoin")
    assert len(net.urls) == wf.RETRIES + 1 and not (tmp_path / "again" / "raw").exists()


def test_any_other_api_error_stops_at_once_and_stores_nothing(tmp_path):
    net = Net(world(), errors=[("badvalue", {})])
    made, _waits = asker(tmp_path, net)
    with pytest.raises(wf.Stop, match="WIKI_API_ERROR: badvalue"):
        wf.hits(made, "bitcoin")
    assert len(net.urls) == 1 and not (tmp_path / "raw").exists()


def test_no_request_is_started_inside_the_quiet_window(tmp_path):
    for hour, minute, quiet in ((7, 29, False), (7, 30, True), (8, 59, True), (9, 0, False)):
        net = Net(world())
        clock = lambda h=hour, m=minute: datetime(2026, 12, 7, h, m, tzinfo=timezone.utc)   # noqa: E731
        made, _waits = asker(tmp_path / f"{hour}{minute}", net, clock=clock)
        if quiet:
            with pytest.raises(wf.Stop, match="WIKI_QUIET_WINDOW"):
                wf.hits(made, "bitcoin")
            assert not net.urls
        else:
            assert wf.hits(made, "bitcoin")


def test_an_answer_on_file_is_never_asked_for_again_and_the_count_asks_nothing(tmp_path):
    net = Net(world())
    made, _waits = asker(tmp_path, net)
    fetched = wf.table(made, HELD, COINS)
    asked = made.asked
    again, _waits = asker(tmp_path, Net(world()))
    assert wf.table(again, HELD, COINS) == fetched and again.asked == 0          # a resumed fetch replays
    store = wf.Store(tmp_path / "raw")
    assert wf.table(store.replay, HELD, COINS) == fetched and store.replayed == asked
    one = sorted((tmp_path / "raw").iterdir())[0]
    one.unlink()
    with pytest.raises(wf.NotOnFile):
        wf.table(wf.Store(tmp_path / "raw").replay, HELD, COINS)
    resumed, _waits = asker(tmp_path, Net(world()))
    assert wf.table(resumed, HELD, COINS) == fetched and resumed.asked == 1      # only what was missing


def test_a_stored_answer_filed_under_another_request_is_refused(tmp_path):
    store = wf.Store(tmp_path / "raw")
    params = wf.search_request("bitcoin")
    store.put(params, {"query": {"search": []}})
    assert store.get(params) == {"query": {"search": []}} and store.get(wf.search_request("ethereum")) is None
    store.path(params).write_text(json.dumps({"request": wf.search_request("ethereum"), "answer": {}}))
    with pytest.raises(wf.Unexpected):
        store.get(params)


def test_the_fetch_command_prints_counts_only_and_the_count_command_stops_on_an_incomplete_fetch(tmp_path, capsys,
                                                                                               monkeypatch):
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in monthly(HELD).items()}}))
    coin_map = tmp_path / "coins.json"
    coin_map.write_text(json.dumps(COINS))
    contact = tmp_path / "contact"
    contact.write_text("someone@example.org")
    common = ["--members", str(members), "--coin-map", str(coin_map), "--raw", str(tmp_path / "raw")]
    assert wf.main(["count", *common]) == wf.EXIT_NOT_A_RESULT            # nothing on file yet
    assert "not complete" in capsys.readouterr().err
    net = Net(world())
    monkeypatch.setattr(wf, "http_get", net)
    monkeypatch.setattr(wf.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wf, "in_quiet_window", lambda _now: False)
    monkeypatch.setattr(wf.Asker.__init__, "__defaults__", (net, lambda _s: None, lambda: NOON))
    assert wf.main(["fetch", *common, "--contact-file", str(contact)]) == wf.EXIT_OK
    out = capsys.readouterr().out
    body = json.loads(out)
    assert body["complete"] is True and body["symbols"] == 8 and body["asked"] == len(net.urls) > 0
    assert set(body) == {"measured_at", "spec", "command", "span", "host", "reads", "symbols", "asked", "replayed",
                         "complete"}
    assert "Bitcoin" not in out and "2009" not in out and "example.org" not in out   # no title, no day, no contact
    assert wf.main(["count", *common]) == wf.EXIT_OK
    assert json.loads(capsys.readouterr().out)["outcome"] == "CLOSED"
    assert wf.main(["count", "--members", str(members)]) == wf.EXIT_USAGE


def test_the_count_command_exits_stopped_with_its_output_when_the_rule_broke(tmp_path, capsys):
    members = tmp_path / "members.json"
    members.write_text(json.dumps({"top10": {m.isoformat(): v for m, v in monthly(HELD).items()}}))
    coin_map = tmp_path / "coins.json"
    coin_map.write_text(json.dumps(COINS))
    broken = world()
    broken.search["bitcoin cryptocurrency"] = ["Cryptocurrency"]
    broken.search["BTC cryptocurrency"] = []
    made, _waits = asker(tmp_path, Net(broken))
    wf.table(made, HELD, COINS)
    code = wf.main(["count", "--members", str(members), "--coin-map", str(coin_map), "--raw", str(tmp_path / "raw")])
    body = json.loads(capsys.readouterr().out)
    assert code == wf.EXIT_STOPPED and body["outcome"] == "STOPPED" and body["doors"]["rule"]["missed"] == ["BTCUSDT"]
    assert "coverage" not in body["doors"]
