# Badminton dashboard results import

The Streamlit app reads `badminton_data.json` directly. Its 266 historical matches
use nine fields: `tournament`, `date`, `location`, `event`, `partner`, `round`,
`opponents`, `score` and `result`. New rows use the same fields and conventions,
including the tournament date span, `"None"` for a singles partner, doubles
opponents joined with ` & `, and scores from Prashant's side. The app groups
matches by the event label and uses `Consolation` in the round to identify the
consolation bracket. Walkovers with named opponents and explicit winners are
represented as `Walkover` and count toward the dashboard's win/loss totals.

## Run locally

Use Python 3.10+ on Linux or macOS. The importer uses the standard library.

```sh
python -m unittest discover -s tests -v
python sync_results.py tests/fixtures/2026_hndrd_bay.json --dry-run
```

The preview lists candidate records, counts skipped rows by reason, and reports
validation errors. Dry-run is the default. To import a reviewed local feed,
pass `--apply`. Use `--dataset /path/to/history-copy.json` to exercise writes on
a copy. An invalid or conflicting result exits with status 1 and blocks the
entire write. A successful apply appends records through an atomic file
replacement and preserves the previous records and their order. Running the
same import again adds zero records.

## Local input format

Version 1 is an importer contract for a future adapter or a locally prepared
file. It is independent of Tournament Software's export formats.

```json
{
  "version": 1,
  "tournaments": [{
    "name": "Example Open 2026",
    "start_date": "2026-11-27",
    "end_date": "2026-11-29",
    "location": "Milpitas, U.S.A.",
    "status": "completed",
    "matches": [{
      "status": "completed",
      "event": "Mixed Doubles (DXD)",
      "round": "Consolation semi final",
      "side_a": ["Prashant Vurikiti", "Example Partner"],
      "side_b": ["Example Opponent A", "Example Opponent B"],
      "winner": "A",
      "games": [[15, 10], [16, 14]],
      "points_to_win": 15,
      "games_to_win": 2
    }]
  }]
}
```

- Dates use ISO year-month-day in the feed. Use identical start and end dates
  for single-day tournaments. Tournament statuses are `active`, `completed`,
  `cancelled` or `canceled`.
- Supply one or two names per side. The matcher handles case, accents,
  whitespace, bracketed seeds and `Last, First` formatting. Additional verified
  spellings can be declared with repeatable `--alias` arguments. An alias that
  matches multiple match participants produces an error.
- Scores use `[A, B]` order per game. The default is best of three to 21.
  Set `points_to_win` to 15 for the 15-point format and `games_to_win` to 1
  for a verified one-game format. Supported deuce caps are 30 and 21
  respectively for 21- and 15-point games. Scores must establish the
  reported winner.
- A `walkover` requires both teams and a winner, with games empty or omitted.
  Use `bye` for advancement without an opponent. Cancelled tournaments and
  matches marked `bye`, `cancelled`, `canceled`, `scheduled`, `in progress`,
  `incomplete`, `retired`, `disqualified` or `not played` are skipped.
- The importer compares normalized tournament names and overlapping dates in
  the same year, then event, round, partner and unordered opponents. It
  recognizes common legacy event abbreviations and round names, and reuses a
  matching historical tournament title. Different scores or results under
  the same identity block the write. Keep round and division labels consistent
  when preparing feeds. The historical schema has no source match ID, so
  rematches sharing every identity field or substantially renamed matches
  require review.

## Tournament Software access and November 2026 verification

Tournament Software publishes per-event pages, draws, and per-player match
history within an event. The public page for this player reports 11 played
matches in DXD, EMD and EMS, for an 8–3 record, plus two bye entries. The
committed fixture is a transcription of those results and the event metadata
for November 27–29 in Milpitas. The event uses best of three to 15. The player
listing identifies the main draws but omits individual knockout stages, so
the fixture uses `Main Draw` for those rows. The end-to-end test previews 11
records, applies them to a temporary copy, verifies the historical prefix,
and checks the repeat import. [Event overview](https://www.tournamentsoftware.com/tournament/1EB36537-8088-4C57-87B2-6DB1B834C292)
· [Player results](https://www.tournamentsoftware.com/tournament/1EB36537-8088-4C57-87B2-6DB1B834C292/player/134)

The public site offers interactive search and results browsing. Tournament
Planner documents organizer tools for recording and publishing results.
A BWF procurement document describes a Visual Reality XML integration for BWF.
These materials did not establish an authorized, free, unauthenticated feed
for discovering this player's tournaments and results across organizers. A
direct request for robots.txt from the development environment was denied by
its proxy, so direct access was not verified from this runner.
[Public search](https://www.tournamentsoftware.com/)
· [Organizer documentation](https://support.tournamentsoftware.com/en/match-overview-and-scheduling)
· [BWF integration reference](https://www.internationalbadminton.org/file.aspx-id-529943-dl-1.pdf#page=11)

The GitHub Actions workflow currently runs the local tests and fixture preview
on manual dispatch. Its schedule is commented out, and the workflow has
read-only repository permissions. Unattended operation requires a supported
source confirmed by Tournament Software or the relevant federation, with
both player/tournament discovery and finalized results. Once access is
confirmed, an adapter can map source IDs, statuses, round labels and scoring
rules into the versioned feed. Validate it with a read-only scheduled dry run
before adding an update step that proposes dataset changes for review.
[Tournament Software support](https://support.tournamentsoftware.com/en/contact-us-)
