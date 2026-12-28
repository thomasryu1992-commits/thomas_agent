# A monthly sell check that stops says so (2026-12-28)

G6-sell was turned on this day. The terminal then said "this month's check: not yet", and nothing could tell a check
that had not come round from one that had stopped: a fire that left the month open for a refused plan or an unreadable
classification file wrote no word anywhere, and a fire whose refresh failed never reached the check. Thomas: "예, 만들기".

- **`autosell.watch_check`** records, on every holdings fire with the sell gate open, one closed word for the month in
  `holdings_autosell_check.json` (words and dates only). It runs outside the "refreshed" branch, because a refresh that
  keeps failing is the likeliest stop.
- **Told once a month, after a trading day has passed blocked.** Not 24 hours: January opens with a holiday on a Friday,
  so a calendar day would have sent a false notice in the first month this runs. The calendar is asked once a day and
  only while blocked. When it does not answer, a weekday counts as open, since a Toss that answers nothing may be the
  stop itself.
- **`holdings_status` v1.4** carries the word (`sell_check`), so Claude no longer has to ask Thomas for the screen. What
  it newly gives away: that the sell gate is open, and that some band is outside when the word is `nothing_to_sell` or
  `drafted`. Never which class, an instrument, an amount or the plan's reason.
- **`autosell_check`** holds the words, the file and the notice apart from `autosell`, so the read door's process still
  loads no module that places an order (pinned by a test in a fresh interpreter).
- **The terminal line names its month.** The proposal file keeps last month's verdict until the next check, and the old
  line showed it as "this month's".
- **Unchanged:** what spends the month, what is sold, the caps, Thomas's `y`. With the gate closed nothing is read or
  written, so the last word stays with an old `looked_at`.

`docker-compose.yml` is untouched: Thomas's way back to `buy_only` checks that it has not moved.
