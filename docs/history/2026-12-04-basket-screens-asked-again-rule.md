# 2026-12-04 — the two basket screens judge nothing until every month they read was asked again

`scripts/research/momentum_basket_screen.py` (`months_read`, `read_month_asks`, `asks_shortfall`),
`scripts/research/metrics_basket_screen.py` (uses the same function), `scripts/research/funding_basis_refresh.py`
(`Refresh.record_ask`), `scripts/binance_archive.py` (the `fetch-monthly` summary line), their four test files, and
the "수정 (2026-12-04)" sections of `MOMENTUM_BASKET_V0.1` and `METRICS_BASKET_SCREEN_V0.1`.

**What it is for.** The monthly archive publishes a month over days. On 2026-12-02 at 10:00Z the refresh fetched
719 perp kline files for 2026-11 and exited 0; two days later the month held 886. A perp whose month file is not on
disk reads as a delisted coin: it drops out of the next month's ranking, or its leg is closed where its bars stop.
The two basket screens passed such a month. Their checks were "at least 30 perps have a bar in the month" and "some
symbol reaches the window's last day"; the hole rule (a quarter of the perps alive across a day) needs later bars
and a quarter missing, and the missing share on 12-02 was about 19%. The month that ranks each screen's first
universe (2026-12 for the momentum basket, 2027-01 for the metrics basket) was not counted at all.

Thomas, 2026-12-04, chose between a paper checklist before each official run and a rule in the screens: **"문을
고치기"**, and on the design below **"기본값대로"**. Both windows are still closed (2027-02-01 and 2027-03-01); the
only earlier change to a coverage rule (2026-11-11) was also made before the window opened.

**The rule.** Every month a screen reads — from the month whose last thirty days rank its first universe through
the window's last month — must have been asked of the archive again on or after its last day plus seven days (UTC
dates), with every listed file fetched. Otherwise `NOT_YET`, naming the month and the date. No record, or one that
cannot be read, is `NOT_YET`; there is no excuse path. The refresh writes the record (`month_asks.json`, beside the
contract types) when its all-perps kline step ends: when it asked, and how many files it kept, already had, and
found listed but could not fetch. Only a month's latest ask is kept. The stamp goes through `timeutil.format_iso` and is
read back with `timeutil.parse_iso` (a stamp without an offset is refused), the repo's one UTC format.

**Two values are Claude's picks**, stated to Thomas before he answered: seven days (one month of evidence), and
that a late ask counts even if it fetched new files then (the run on the 2nd is usually partial, so the run a week
later usually fetches the rest; refusing it would need a third run every month).

**What did not change.** The verdict rule, the windows, the baskets, costs, the hole rule's quarter (shared with the
funding-basis screen), the funding-file excuse, and the funding-basis and premium-convergence screens. The
funding-basis screen's window is already open, so it is not touched; the record is there to be read by hand before
its official run.

**What the rule does not see.** A month the archive republishes later (2026-10 was rewritten on 2026-11-11; the
fetch skips files it holds), a file still unpublished a week after the month ended, funding files, and the months
before the first one read (their files still enter through each coin's first bar, the 90-day listing rule). It
could not be replayed on past windows: no record exists for them. The 12-02 shape is shown on a synthetic market
only. The rule does not detect a partial month; it refuses a month that was not asked again late.

**`plan` waits too.** Until every month read has its late ask, `plan` prints the short months and dates and names
no funding symbols or metrics days: members are not named from a month that may still be filling. The funding
top-up `MOMENTUM_BASKET_V0.1` describes therefore comes after the last month's late run.

**The fetch never stops for the record.** A summary line without all four counts, an unwritable file, or a damaged
existing record is a warning line; the month then stays `NOT_YET` until a rerun writes it. A damaged record is
started again, so earlier months need their refresh rerun.

**Operation.** Each month's refresh is run twice: once when the month is published, and again a week or more after
the month ended (the same command; present files are skipped). The `at` jobs queued on 2026-12-04 already do this
(the 2nd and the 9th, and 2027-01-07 for 2026-12). If this change reaches `main` after 2027-01-07, 2026-12 needs one
more run for its record.

**Tests.** 19 added across the four files; they call the screens and the refresh. 21 of 22 hand-applied mutations
are caught; the one left is behaviour-equivalent (without the missing count in the summary line nothing is recorded
either way).
