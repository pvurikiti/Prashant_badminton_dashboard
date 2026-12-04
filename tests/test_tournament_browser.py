import argparse
from html import escape
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

from sync_results import plan
from tournament_browser import BrowserImportError, discover, go, exact_round, schedule_round, bracket_rounds, local_profile, parse_match, retrieve

ROOT = Path(__file__).resolve().parents[1]
HOST = "https://www.tournamentsoftware.com"
TOURNAMENT = "/tournament/1EB36537-8088-4C57-87B2-6DB1B834C292"
FIXTURE = ROOT / "tests/fixtures/2026_hndrd_bay.json"
PLAYER = "Prashant Vurikiti"
OTHER = "/tournament/a4c41815-b52f-4f18-a739-124567891234"
DRAW_NUMBERS = {"DXD": 19, "EMD": 21, "EMS": 23}
# Explicit synthetic stage labels exercise DOM association, not actual HNDRD stages.
TEST_STAGES = ("Quarter final", "Semi final", "Round of 16", "Round of 32", "Final",
               "Round of 16", "Quarter final", "Semi final", "Final", "Quarter final", "Semi final")


def match_html(match):
    players = match.get("side_a", ["Bye"]) + match.get("side_b", ["Bye"])
    player_links = "".join(
        f'<div><a href="{TOURNAMENT}/player/{i}">{escape(name)}</a></div>'
        if name != "Bye" else "<div>Bye</div>"
        for i, name in enumerate(players)
    )
    winner = match.get("side_" + match.get("winner", "a").lower(), [])
    marker = "W" if any(name.startswith(PLAYER) for name in winner) else "L"
    score = " ".join(str(point) for game in match.get("games", []) for point in game)
    return (
        f'<li><div><a href="{TOURNAMENT}/draw/{DRAW_NUMBERS[match["event"]]}">{match["event"]}</a></div>'
        f'{player_links}<div>{marker}</div><div>{score}</div>'
        '<a href="/head-2-head">H2H</a><div>Fri 11/27/2026 9:30 AM</div></li>'
    )


class BrowserParsingTests(unittest.TestCase):
    def test_consolation_and_walkover(self):
        row = {"event": "DXD", "players": [PLAYER, "A", "B", "C"],
               "text": f"DXD\nConsolation semi final\n{PLAYER}\nA\nB\nC\nW\nWalkover\nH2H"}
        match = parse_match(row, {PLAYER.casefold()}, 15, 1)
        self.assertEqual((match["status"], match["round"], match["winner"]),
                         ("walkover", "Consolation semi final", "A"))

    def test_draw_evidence_requires_exact_scores_and_unique_stage(self):
        match = {"side_a": [PLAYER], "side_b": ["Opponent"], "games": [[15, 9], [15, 11]]}
        evidence = {"names": ["Opponent", PLAYER], "text": ["9-15, 11-15"],
                    "labels": ["Consolation Draw", "QF"]}
        self.assertEqual(exact_round([{**evidence, "names": ["", "Opponent"]}, evidence], match), "Consolation quarter final")
        self.assertIsNone(exact_round([{**evidence, "text": ["9-15, 12-15"]}], match))
        self.assertIsNone(exact_round([evidence, {**evidence, "labels": ["SF"]}], match))

    def test_schedule_round_requires_unique_event_and_teams(self):
        match = {"event": "DXD", "side_a": [PLAYER, "Partner"], "side_b": ["Opponent A", "Opponent B"]}
        card = {"names": ["Opponent B", "Opponent A", "Vurikiti, Prashant", "Partner"],
                "text": "DXD • Round of 32\nOpponent B\nOpponent A\nVurikiti, Prashant\nPartner"}
        self.assertEqual(schedule_round([card], match), "Round of 32")
        self.assertIsNone(schedule_round([card, card], match))
        self.assertIsNone(schedule_round([{**card, "text": "EMD • Final"}], match))
        self.assertIsNone(schedule_round([{**card, "names": ["Opponent B", "Other", PLAYER, "Partner"]}], match))

    def test_schedule_plain_text_names(self):
        match = {"event": "EMD", "side_a": [PLAYER, "Partner Name"], "side_b": ["Opponent A", "Opponent B"]}
        card = {"event": "EMD", "stage": "Semi final",
                "text": "EMD • Semi final\nVurikiti, Prashant\nPartner Name\n15 15\nOpponent B\nOpponent A\n8 10"}
        self.assertEqual(schedule_round([card], match), "Semi final")
        self.assertIsNone(schedule_round([card, card], match))
        self.assertIsNone(schedule_round([{**card, "text": card["text"].replace("Opponent A", "Opponent AA")}], match))
        self.assertIsNone(schedule_round([{**card, "event": "DXD"}], match))

    def test_verified_bracket_column_with_reverse_sides(self):
        match = {"status": "completed", "side_a": [PLAYER, "Partner"], "side_b": ["A", "B"],
                 "games": [[15, 9], [15, 11]], "winner": "A"}
        empty = {"teams": [], "winner": [], "text": ""}
        card = {"teams": [["A [3/4]", "B"], ["Partner", PLAYER]], "winner": [False, True],
                "text": "A [3/4]\nB\nPartner\nPrashant Vurikiti\nW\n9\n15\n11\n15"}
        columns = [{"x": i * 100, "matches": [empty] * (64 // (2 ** (i + 1)))} for i in range(6)]
        columns[0]["matches"][0] = {"teams": [[""], ["A"]], "winner": [False, True], "text": ""}
        columns[3]["matches"][0] = card
        data = {"size": 64, "columns": columns}
        self.assertEqual(bracket_rounds(data, match), "Quarter final")
        self.assertIsNone(bracket_rounds({"size": 64, "columns": columns[1:]}, match))
        self.assertIsNone(bracket_rounds(data, {**match, "games": [[15, 8], [15, 11]]}))
        self.assertIsNone(bracket_rounds(data, {**match, "winner": "B"}))

    def test_missing_winner_stops(self):
        row = {"event": "EMS", "players": [PLAYER, "Opponent"],
               "text": f"EMS\n{PLAYER}\nOpponent\n15–10 15–13\nH2H"}
        with self.assertRaisesRegex(BrowserImportError, "win/loss"):
            parse_match(row, {PLAYER.casefold()}, 15, 2)


@unittest.skipUnless(os.getenv("BADMINTON_BROWSER_TEST") == "1", "optional Playwright DOM integration")
class BrowserWorkflowTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        context = sync_playwright()
        self.playwright = context.start()
        self.addCleanup(self.playwright.stop)
        self.browser_path = os.getenv("BADMINTON_CHROMIUM") or shutil.which("chromium")
        self.browser = self.playwright.chromium.launch(executable_path=self.browser_path)
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page()
        self.page.set_default_timeout(2_000)
        self.visited = []
        self.fixture = json.loads(FIXTURE.read_text())["tournaments"][0]
        self.summary = "Win-Loss 8-3 (11)"
        self.args = argparse.Namespace(year=2026, profile_label=None, tournament="HNDRD Bay",
                                       player=PLAYER, alias=[], points_to_win=None,
                                       consolation_games_to_win=2)
        self.page.route("**/*", self.serve_fixture)

    def serve_fixture(self, route):
        path = route.request.url.removeprefix(HOST)
        self.visited.append(path)
        title = escape(self.fixture["name"])
        if path == "/":
            body = """
            <button aria-label="Account" onclick="document.querySelector('nav').hidden=false">Account</button>
            <nav hidden><a href="/user/entries">My entries</a></nav>
            """
        elif path == "/user/entries":
            body = """<h1>My entries</h1><select aria-label="Year"
            onchange="location.href='/user/entries?year='+this.value">
            <option selected>2025</option><option>2026</option></select>"""
        elif path == "/user/entries?year=2026":
            body = (f'<h1>My entries</h1><a href="{TOURNAMENT}">{title}</a>'
                    '<a href="/user/entries?year=2026&amp;page=2" rel="next">Next</a>')
        elif path == "/user/entries?year=2026&page=2":
            body = (f'<h1>My entries</h1><a href="{TOURNAMENT}">{title}</a>'
                    f'<a href="{OTHER}">Second event</a><button disabled>Next page</button>')
        elif path == OTHER:
            body = "<h2>Second event</h2><p>Tournament cancelled</p>"
        elif path == TOURNAMENT:
            body = f"""<h2>{title}</h2><div>F &amp; K Tournaments | Milpitas, U.S.A. Nov 27 to Nov 29</div>
            <a href="{TOURNAMENT}/players">Players</a><p>All events will be playing 3x15.</p>"""
        elif path == TOURNAMENT + "/players":
            # Only the tournament-local search can reveal a result.
            body = f"""<input aria-label="Search players"
            oninput="document.querySelector('#player').hidden=this.value.length === 0">
            <a id="player" hidden href="{TOURNAMENT}/player/134">{PLAYER}</a>"""
        elif path == TOURNAMENT + "/player/134":
            matches = "".join(match_html(match) for match in self.fixture["matches"])
            body = f"<div>{self.summary}</div><ul>{matches}</ul>"
        elif path.startswith(TOURNAMENT + "/draw/"):
            draw = int(path.rsplit("/", 1)[1])
            rows = []
            for match, stage in zip(self.fixture["matches"], TEST_STAGES):
                if DRAW_NUMBERS[match["event"]] != draw:
                    continue
                teams = match["side_a"] + match["side_b"]
                players = "".join(f'<a href="{TOURNAMENT}/player/{i}">{escape(name)}</a><br>'
                                  for i, name in enumerate(teams))
                score = ", ".join(f"{a}-{b}" for a, b in match["games"])
                rows.append(f"<section><h3>{stage}</h3><article>{players}{score}</article></section>")
            body = "<h2>Main Draw</h2>" + "".join(rows)
        elif path == "/blocked":
            route.fulfill(status=403, content_type="text/html", body="<h1>Access denied</h1>")
            return
        else:
            route.abort()
            return
        route.fulfill(content_type="text/html", body=f"<!doctype html><main>{body}</main>")

    def test_my_entries_to_results_matches_existing_fixture(self):
        go(self.page, HOST + "/")
        feed = retrieve(self.page, self.args)
        history = json.loads((ROOT / "badminton_data.json").read_text())
        report = plan(history, feed, PLAYER)
        expected = plan(history, {"version": 1, "tournaments": [self.fixture]}, PLAYER)
        for record, stage in zip(expected["new_records"], TEST_STAGES):
            record["round"] = stage
        self.assertEqual(report, expected)
        self.assertEqual(len(report["new_records"]), 11)
        self.assertEqual(plan(history + report["new_records"], feed, PLAYER)["new_records"], [])
        self.assertEqual(self.visited, ["/", "/user/entries", "/user/entries?year=2026",
                                       "/user/entries?year=2026&page=2", TOURNAMENT,
                                       TOURNAMENT + "/players", TOURNAMENT + "/player/134",
                                       *(TOURNAMENT + f"/draw/{draw}" for draw in (19, 21, 23))])

    def test_scans_all_pages_in_selected_year(self):
        self.args.tournament = None
        go(self.page, HOST + "/")
        feed = retrieve(self.page, self.args)
        self.assertEqual(len(feed["tournaments"]), 2)
        self.assertEqual(feed["tournaments"][1]["status"], "cancelled")
        self.assertEqual(self.visited.count(TOURNAMENT), 1)

    def test_partial_results_stop_the_batch(self):
        self.summary = "Win-Loss 9-3 (12)"
        go(self.page, HOST + "/")
        with self.assertRaisesRegex(BrowserImportError, "published win/loss totals"):
            retrieve(self.page, self.args)

    def test_access_denial_stops(self):
        with self.assertRaisesRegex(BrowserImportError, "HTTP 403"):
            go(self.page, HOST + "/blocked")

    def test_profile_reuses_local_session(self):
        with tempfile.TemporaryDirectory() as directory, patch("pathlib.Path.home", return_value=Path(directory)), patch.dict(
            os.environ, {"LOCALAPPDATA": directory}
        ):
            with local_profile() as profile:
                if os.name == "nt":
                    self.assertEqual(profile.parent, Path(directory).resolve())
                else:
                    self.assertEqual(profile.stat().st_mode & 0o777, 0o700)
                first = self.playwright.chromium.launch_persistent_context(
                    str(profile), executable_path=self.browser_path, headless=True
                )
                try:
                    first.add_cookies([{"url": HOST, "name": "local_test_session", "value": "fake",
                                        "expires": int(time.time()) + 3600, "secure": True, "httpOnly": True}])
                finally:
                    first.close()
            with local_profile() as profile:
                second = self.playwright.chromium.launch_persistent_context(
                    str(profile), executable_path=self.browser_path, headless=True
                )
                try:
                    self.assertEqual([c["value"] for c in second.cookies(HOST)
                                      if c["name"] == "local_test_session"], ["fake"])
                finally:
                    second.close()

    def test_unknown_tournament_stops(self):
        go(self.page, HOST + "/")
        with self.assertRaisesRegex(BrowserImportError, "No My entries tournament"):
            discover(self.page, 2026, None, "unknown", PLAYER)


if __name__ == "__main__":
    unittest.main()
