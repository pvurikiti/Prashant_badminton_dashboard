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

Use Python 3.10+ on Windows 11, Linux or macOS. The importer uses the standard library.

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
  matching historical tournament title. An unspecified `Main Draw` stage can
  match a single detailed main-draw stage with the same participants and
  result. Different scores or results under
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

The GitHub Actions workflow runs offline tests and a fixture preview on relevant
pull requests, development branch pushes and manual dispatch. Its schedule is commented out, and the workflow has
read-only repository permissions. Unattended operation requires a supported
source confirmed by Tournament Software or the relevant federation, with
both player/tournament discovery and finalized results. Once access is
confirmed, an adapter can map source IDs, statuses, round labels and scoring
rules into the versioned feed. Validate it with a read-only scheduled dry run
before adding an update step that proposes dataset changes for review.
[Tournament Software support](https://support.tournamentsoftware.com/en/contact-us-)

## Local Playwright prototype

The local browser follows **Profile → My entries → year → tournament →
Players → your player entry**. It follows visible **Next** controls within the
selected year and scans each discovered tournament once. It stops if it
cannot identify one player, validate a score or reconcile the parsed matches
with the published win/loss total.

A stage can come from an explicit player-row label or the linked draw. The
draw lookup requires both teams, their aligned game scores (or a walkover
marker), and one explicit stage associated with that match. `Main Draw` is a
bracket label. A result without a verified stage can match one existing
historical record, and a new result with no verified stage appears under
`unresolved_rounds` in the preview and blocks the write. Conflicting results
and the same pairing and score under a different known stage also block the
write. Existing history stays intact.

### Windows 11 PowerShell

Install a native Python 3.12 release from [python.org](https://www.python.org/downloads/windows/)
if Python 3.12 is missing. Open PowerShell and run these commands from the
parent folder where you want to place the checkout. If you already have a
checkout, start there and switch to the development branch.

```powershell
git clone --branch dev/tournament-results-sync https://github.com/pvurikiti/Prashant_badminton_dashboard.git
Set-Location .\Prashant_badminton_dashboard
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-browser.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -X utf8 .\tournament_browser.py --login
.\.venv\Scripts\python.exe -X utf8 .\tournament_browser.py --year 2026 --tournament "HNDRD Bay Badminton Championships" --dry-run
```

The commands call the virtual environment's Python directly, so PowerShell
activation and execution-policy changes are unnecessary. After setup,
double-click `tournament-sync.cmd` in File Explorer. Press **S** for the current
year, **H** for a historical year, or **L** to refresh an expired sign-in. The
launcher previews the batch and defaults to exiting with no changes. Press
**A** to append locally, or **P** to append, commit only the dataset, and push
to `dev/tournament-results-sync`. The publish option requires a clean dataset,
an empty Git staging area, and the dashboard repository as `origin`. It uses
your existing Git credentials. A rejected push leaves the commit locally
for review and retry. Update your development checkout before syncing if the
remote branch has advanced.

PowerShell users can run the same review flow with
`.\.venv\Scripts\python.exe -X utf8 .	ournament_browser.py --year 2026 --review`.
Add `--tournament` to narrow the review to one event.

On Windows, Chromium's profile lives in
`%LOCALAPPDATA%\.badminton-tournamentsoftware`. It is created with an
owner-only Windows access control list and the importer rejects an existing
profile with broader permissions or a profile path that is a junction or link.
Use a local drive supporting Windows ACLs. The browser uses its normal Windows
session storage.

### Linux and macOS

Install the optional browser dependencies on a machine with a graphical
desktop and a working Chromium sandbox:

```sh
python -m pip install -r requirements-browser.txt
python -m playwright install chromium
python tournament_browser.py --login
python tournament_browser.py --year 2026 --tournament "HNDRD Bay Badminton Championships" --dry-run
```

Sign in directly in the opened browser, using the site's normal login
and verification flow. Decline any offer to save your password in Chromium.
Return to the terminal and press Enter once signed in. The script checks that
it can open **My entries** before closing the browser. If the account menu
has a different accessible name, add `--profile-label "Your menu label"` to
both commands. Repeat `--login` when the website expires the session.

On Linux and macOS, Chromium keeps its dedicated profile in
`~/.badminton-tournamentsoftware/`. Both profile locations are outside the
repository and restricted to the local user. The CLI takes no credentials and does not
export browser state or save screenshots or traces. Keep the profile on
your machine and out of backups or uploads shared with others. The directory
is ignored by Git if copied into the checkout. Sign out in the browser or
remove the dedicated profile to end local reuse.

Use `--tournament` to narrow a preview or omit it to try the visible entries
for the selected year. If the tournament page omits the scoring format, the
adapter validates each completed score against both supported point targets.
If exactly one target cannot be established, narrow the run to the tournament
and supply its confirmed `--points-to-win 15` or `21`. Use
`--consolation-games-to-win 1` where the organizer specifies one-game
consolation. After reviewing the dry run, replace `--dry-run` with `--apply`
to append validated results locally. `--dataset` can point to a copy for
testing. Expired login, challenges and access denials stop automated retrieval.

The Surface dry run reported 11 played HNDRD matches (8 wins, 3 losses) and two
byes. Exact stage lookup and year-wide pagination were exercised with
simulated Chromium pages. The test draw stage names are synthetic. Run this
read-only check on the Surface to verify round labels against the live draw
pages:

```powershell
.\.venv\Scripts\python.exe -X utf8 .	ournament_browser.py --year 2026 --tournament "HNDRD Bay Badminton Championships" --dry-run
```

Compare the preview with the corresponding linked draws. When the preview
reports an unresolved stage, the visible match and its round header in a
sanitized DOM snippet can help extend the parser. Keep authentication state,
headers, and browser profile files out of shared fixtures.

Enable the browser tests locally with:

```sh
BADMINTON_BROWSER_TEST=1 python -m unittest discover -s tests -v
```

The browser adapter accepts a Playwright page and returns the existing feed
format, so the retrieval and merge can be tested separately. The Actions
workflow uses only offline fixtures and tests on Windows, macOS and Linux.
To run the browser suite from Windows PowerShell after installing Chromium:

```powershell
$env:BADMINTON_BROWSER_TEST = "1"
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v
Remove-Item Env:BADMINTON_BROWSER_TEST
```

Live cloud use requires validating the
signed-in flow and confirming the provider permits unattended execution and
offers a suitable runner authentication method. No authenticated session
is transferred to GitHub, and scheduled retrieval remains disabled.
