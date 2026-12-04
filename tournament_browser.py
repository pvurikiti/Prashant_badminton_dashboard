"""Read Tournament Software's visible My entries and match pages with Playwright."""

import argparse
from contextlib import contextmanager
from datetime import date
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
from urllib.parse import parse_qs, urlsplit

from sync_results import MONTHS, clean, dataset_lock, name_key, plan, replace_dataset

HOME = "https://www.tournamentsoftware.com/"
HOSTS = {"www.tournamentsoftware.com", "tournamentsoftware.com"}
PLAYER = re.compile(r"/(?:tournament/[^/]+/player/\d+|sport/player\.aspx)/?$", re.I)
DRAW = re.compile(r"/(?:tournament/[^/]+/draw/\d+|sport/draw\.aspx)/?$", re.I)
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
NO_ENTRIES = re.compile(r"^(?:you (?:have|do not have) )?no entries(?: found)?[.!]?$", re.I)
CHALLENGE = re.compile(r"^(?:access denied|forbidden|verify you are human|just a moment|"
                       r"too many requests|attention required)[.!…]*$", re.I)


class BrowserImportError(Exception):
    """The browser could not verify a safe or complete import."""


def same_site(url):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and parsed.hostname in HOSTS
            and parsed.username is None and parsed.password is None and parsed.port is None)


def tournament_id(url):
    parsed = urlsplit(url)
    route = parsed.path.rstrip("/").split("/")
    if len(route) == 3 and route[1].lower() == "tournament":
        value = route[2]
    elif parsed.path.lower() in {"/sport/tournament", "/sport/tournament.aspx"}:
        value = parse_qs(parsed.query).get("id", [""])[0]
    else:
        return None
    return value.lower() if UUID.fullmatch(value) else None


def related_page(url, tournament, pattern):
    if not same_site(url):
        return False
    parsed = urlsplit(url)
    if not pattern.fullmatch(parsed.path):
        return False
    path = parsed.path.split("/")
    return (path[2].lower() == tournament if path[1].lower() == "tournament"
            else parse_qs(parsed.query).get("id", [""])[0].lower() == tournament)


def check_page(page, response=None):
    if not same_site(page.url):
        raise BrowserImportError("Navigation left Tournament Software.")
    if response is not None and response.status >= 400:
        raise BrowserImportError(f"Tournament Software returned HTTP {response.status}.")
    if (CHALLENGE.fullmatch(page.title().strip())
            or page.get_by_role("heading", name=CHALLENGE).count()
            or page.locator('iframe[src*="captcha"]:visible, iframe[title*="challenge" i]:visible').count()):
        raise BrowserImportError("Tournament Software requires verification or denied access.")
    if page.locator('input[type="password"]:visible').count():
        raise BrowserImportError("Sign in interactively with --login before retrieving results.")


def go(page, url):
    if not same_site(url):
        raise BrowserImportError("Refusing to follow an off-site link.")
    response = page.goto(url, wait_until="domcontentloaded")
    check_page(page, response)


def one(locator, label):
    if locator.count() != 1:
        raise BrowserImportError(f"Expected one visible {label}.")
    return locator


def visible(locator):
    return locator.filter(visible=True)


def named_control(scope, name):
    return visible(scope.get_by_role("link", name=name).or_(
        scope.get_by_role("button", name=name)
    ).or_(scope.get_by_role("tab", name=name)))


def my_entries(page, profile_label, player):
    link = named_control(page, re.compile(r"^My entries$", re.I))
    if not link.count():
        profile = named_control(page, re.compile(rf"^{re.escape(profile_label)}$", re.I) if profile_label else
                                re.compile(rf"^(?:My profile|Profile|My account|Account|Account menu|{re.escape(player)})$", re.I))
        if profile.count() != 1:
            raise BrowserImportError("Profile menu not found. Sign in or set --profile-label to its visible label.")
        profile.click()
    link.first.wait_for(state="visible")
    one(link, "My entries control").click()
    page.get_by_role("heading", name=re.compile(r"^My entries$", re.I)).first.wait_for()
    check_page(page)


def page_root(page):
    root = visible(page.get_by_role("main"))
    return root.first if root.count() == 1 else page


def visible_links(scope):
    return scope.locator("a[href]:visible").evaluate_all(
        "(links) => links.map(a => ({name: a.innerText.trim(), href: a.href}))"
    )


def entry_links(page):
    tournaments = {}
    for link in visible_links(page_root(page)):
        href = link["href"]
        identifier = tournament_id(href)
        if same_site(href) and identifier and link["name"]:
            tournaments.setdefault(identifier, link)
    return tournaments


def select_year(page, year):
    scope = page_root(page)
    choices = scope.locator("select:visible").filter(has=page.get_by_role("option", name=str(year), exact=True))
    prior = list(entry_links(page))
    origin = page.evaluate("performance.timeOrigin")
    if choices.count() == 1:
        select = choices.first
        if select.locator("option:checked").inner_text().strip() == str(year):
            return
        select.select_option(label=str(year))
    else:
        control = one(named_control(scope, re.compile(rf"^{year}$")), f"{year} year control")
        if (control.get_attribute("aria-current") in {"page", "true"}
                or control.get_attribute("aria-selected") == "true"
                or control.get_attribute("aria-pressed") == "true"):
            return
        control.click()
    # A year change may replace the document or update the entries asynchronously.
    # Wait for the old links to disappear before interpreting the new year.
    if prior:
        page.wait_for_function(
            """({origin, prior}) => performance.timeOrigin !== origin || ![...document.links]
                .filter(a => a.getClientRects().length)
                .some(a => prior.some(id => a.href.toLowerCase().includes(id)))""",
            arg={"origin": origin, "prior": prior},
        )


def discover(page, year, profile_label, tournament_filter, player):
    my_entries(page, profile_label, player)
    select_year(page, year)
    # Allow both full navigation and a year control that updates the list in place.
    page.wait_for_load_state("domcontentloaded")
    scope = page_root(page)
    scope.locator('a[href*="/tournament/" i]:visible, a[href*="/sport/tournament" i]:visible').or_(
        visible(scope.get_by_text(NO_ENTRIES))
    ).first.wait_for(state="visible")
    check_page(page)
    entries = entry_links(page)
    if not entries and not scope.get_by_text(NO_ENTRIES).count():
        raise BrowserImportError("My entries did not expose recognized tournament links.")
    if tournament_filter:
        entries = {identifier: link for identifier, link in entries.items()
                   if tournament_filter.casefold() in link["name"].casefold()}
        if not entries:
            raise BrowserImportError("No My entries tournament matched --tournament.")
    return entries


def open_players(page, identifier, names, player):
    candidates = named_control(page, re.compile(r"^Players$", re.I))
    one(candidates, "Players tab").click()
    page.wait_for_load_state("domcontentloaded")
    check_page(page)

    def player_links():
        return {link["href"] for link in visible_links(page_root(page))
                if link["name"] and related_page(link["href"], identifier, PLAYER)
                and name_key(link["name"]) in names}

    links = player_links()
    if not links:
        field = visible(page_root(page).get_by_role(
            "textbox", name=re.compile(r"(?:search|find|filter).*players?|player.*(?:search|name)", re.I)
        ).or_(page_root(page).get_by_placeholder(re.compile(r"^Search players?$", re.I))))
        if field.count() == 1:
            field.fill(player)
        pattern = re.compile(r"^\s*(?:" + "|".join(re.escape(name) for name in names)
                             + r")(?:\s+\[\d+(?:\/\d+)?\])?\s*$", re.I)
        visible(page_root(page).get_by_role("link", name=pattern)).first.wait_for()
        links = player_links()
    if len(links) != 1:
        raise BrowserImportError("The Players tab did not identify exactly one matching player.")
    go(page, next(iter(links)))


def tournament_metadata(page, year):
    # Both tournament and player pages render the metadata in the site header.
    title = page.get_by_role("heading", level=2).first
    title.wait_for()
    text = page.locator("body").inner_text()
    month = "|".join(MONTHS)
    header = re.search(
        rf"\|\s*(?P<location>[^|\n]+?)\s+(?P<first>{month})\s+(?P<start>\d{{1,2}})"
        rf"(?:\s+to\s+(?:(?P<last>{month})\s+)?(?P<end>\d{{1,2}}))?(?=\s|$)", text, re.I
    )
    if not header:
        raise BrowserImportError("Could not read the tournament dates and location from its header.")
    first_month = MONTHS.index(header["first"].title()) + 1
    last_month = MONTHS.index(header["last"].title()) + 1 if header["last"] else first_month
    start = date(year, first_month, int(header["start"]))
    end = date(year + (last_month < first_month), last_month, int(header["end"] or header["start"]))
    return {"name": clean(title.inner_text()), "location": clean(header["location"]),
            "start_date": start.isoformat(), "end_date": end.isoformat(), "status": "completed"}


# Locate match containers by the public draw + H2H links instead of hardcoding CSS class names.
# Only inspect rendered DOM text and user-visible links. No API requests or stored page HTML.
MATCH_ROWS = r"""() => {
    const shown = el => el.getClientRects().length && getComputedStyle(el).visibility === "visible";
    const anchors = el => [...el.querySelectorAll("a[href]")].filter(shown);
    const route = (a, kind) => new RegExp(
        "/(?:tournament/[^/]+/" + kind + "/[0-9]+|sport/" + kind + "\\.aspx)/?$", "i"
    ).test(new URL(a.href).pathname);
    return anchors(document).filter(a => /^h2h$/i.test(a.innerText.trim())).map(h2h => {
        for (let parent = h2h.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
            const links = anchors(parent);
            if (links.filter(a => /^h2h$/i.test(a.innerText.trim())).length !== 1) break;
            const draw = links.filter(a => route(a, "draw"));
            if (draw.length !== 1) continue;
            const players = links.filter(a => route(a, "player"));
            return {
                event: draw[0].innerText.trim(),
                players: players.map(a => a.innerText.trim()),
                text: parent.innerText
            };
        }
        return null;
    });
}"""


def full_line(text, pattern):
    return re.search(rf"^(?:{pattern})$", text, re.I | re.M)


def parse_match(row, names, points, consolation_games):
    lines = [line.strip() for line in row["text"].splitlines() if line.strip()]
    text = "\n".join(lines)
    normalized = [name_key(player) for player in row["players"]]
    selected = [i for i, name in enumerate(normalized) if name in names]
    if len(selected) != 1:
        raise BrowserImportError("A match row did not identify exactly one selected player.")
    for marker, status in ((r"bye", "bye"), (r"cancelled|canceled", "cancelled"),
                           (r"retired|retirement", "retired"), (r"disqualified", "disqualified"),
                           (r"not played|scheduled|in progress|incomplete", "incomplete")):
        if full_line(text, marker):
            return {"status": status}
    players = row["players"]
    if len(players) not in {2, 4}:
        raise BrowserImportError("A match row has an incomplete or unrecognized team roster.")
    halfway = len(players) // 2
    player_side = int(selected[0] >= halfway)
    markers = [line.upper() for line in lines if line.upper() in {"W", "L"}]
    walkover = full_line(text, r"walkover|w/o")
    last_player = max((i for i, line in enumerate(lines) if line in players), default=-1)
    if last_player < 0:
        raise BrowserImportError("Could not locate the player names in the rendered match row.")
    score_end = next((i for i, line in enumerate(lines) if line.casefold() == "h2h"), len(lines))
    score_area = lines[last_player + 1:score_end]
    tokens = []
    for line in score_area:
        if re.fullmatch(r"\d{1,2}(?:[\s,\-–]+\d{1,2})*", line):
            tokens.extend(int(number) for number in re.findall(r"\d+", line))
    if not markers and not tokens and not walkover:
        return {"status": "incomplete"}
    if len(markers) != 1:
        raise BrowserImportError("A match row lacks a unique player win/loss marker.")
    if len(tokens) % 2 or (not tokens and not walkover):
        raise BrowserImportError("A match row has an unrecognized score.")
    round_pattern = (r"(?:consolation\s+)?(?:main draw|round of \d+|quarter[ -]?final|"
                     r"semi[ -]?final|final)(?:\s+\([^\n]+\))?|group [^\n]+")
    round_match = full_line(text, round_pattern)
    if not round_match and any("consolation" in line.casefold() for line in lines):
        raise BrowserImportError("A consolation row has an unrecognized round label.")
    round_name = round_match[0] if round_match else "Main Draw"
    winner = player_side if markers[0] == "W" else 1 - player_side
    return {"status": "walkover" if walkover else "completed",
            "event": clean(row["event"]), "round": round_name,
            "side_a": players[:halfway], "side_b": players[halfway:],
            "winner": "AB"[winner], "games": list(zip(tokens[::2], tokens[1::2])),
            "points_to_win": points,
            "games_to_win": consolation_games if round_name.casefold().startswith("consolation") else 2}


def extract_results(page, names, points, consolation_games, tournament):
    summary = re.compile(r"^Win[\s–\/-]+Loss\s+\d+\s*[-–]\s*\d+\s*\(\d+\)$", re.I)
    page.get_by_text(summary).first.wait_for()
    check_page(page)
    text = page.get_by_text(summary).first.inner_text()
    wins, losses, played = map(int, re.findall(r"\d+", text))
    rows = page.evaluate(MATCH_ROWS)
    if any(row is None for row in rows):
        raise BrowserImportError("The match list contains an unrecognized result container.")
    start = date.fromisoformat(tournament["start_date"])
    end = date.fromisoformat(tournament["end_date"])
    for row in rows:
        for month, day, year in re.findall(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", row["text"]):
            if not start <= date(int(year), int(month), int(day)) <= end:
                raise BrowserImportError("A match date is outside the selected tournament dates.")
    matches = [parse_match(row, names, points, consolation_games) for row in rows]
    recordable = [match for match in matches if match["status"] in {"completed", "walkover"}]
    actual_wins = sum(any(name_key(name) in names for name in match[f"side_{match['winner'].lower()}"])
                      for match in recordable)
    if len(recordable) != played or actual_wins != wins or played - actual_wins != losses:
        raise BrowserImportError("Parsed results disagree with the player's published win/loss totals.")
    # Return the same JSON-compatible score pairs accepted by the local feed contract.
    for match in recordable:
        match["games"] = [list(pair) for pair in match["games"]]
    return matches


def retrieve(page, args):
    names = {name_key(name) for name in (args.player, *args.alias)}
    entries = discover(page, args.year, args.profile_label, args.tournament, args.player)
    tournaments = []
    for identifier, entry in entries.items():
        go(page, entry["href"])
        if page.get_by_text(re.compile(r"^(?:Tournament )?cancelled$", re.I)).filter(visible=True).count():
            tournaments.append({"status": "cancelled"})
            continue
        tournament = tournament_metadata(page, args.year)
        notice = re.search(r"\b(?:3\s*[x×]\s*|best of three to\s+)(15|21)\b",
                           page.locator("body").inner_text(), re.I)
        points = int(notice[1]) if notice else args.points_to_win
        if points is None:
            raise BrowserImportError(f"Verify the scoring format for {tournament['name']} and set --points-to-win.")
        open_players(page, identifier, names, args.player)
        tournament["matches"] = extract_results(page, names, points, args.consolation_games_to_win, tournament)
        tournaments.append(tournament)
    return {"version": 1, "tournaments": tournaments}


@contextmanager
def local_profile():
    home = Path.home().resolve()
    repo = Path(__file__).resolve().parent
    if home == repo or repo in home.parents or any(
        (parent / ".git").is_file() or (parent / ".git" / "HEAD").is_file()
        for parent in (home, *home.parents)
    ):
        raise BrowserImportError("The browser profile must live outside a Git checkout.")
    profile = home / ".badminton-tournamentsoftware"
    profile.mkdir(mode=0o700, exist_ok=True)
    info = profile.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise BrowserImportError("The browser profile must be a private, owner-only directory (mode 0700).")
    directory = os.open(profile, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BrowserImportError("Another browser import is using the local profile.") from error
        yield profile
    finally:
        os.close(directory)


def import_feed(feed, args):
    dataset = args.dataset.resolve()
    if args.apply:
        with dataset_lock(dataset):
            history = json.loads(dataset.read_text(encoding="utf-8"))
            report = plan(history, feed, args.player, args.alias)
            if report["new_records"] and not report["errors"]:
                replace_dataset(dataset, history + report["new_records"])
    else:
        report = plan(json.loads(dataset.read_text(encoding="utf-8")), feed, args.player, args.alias)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return int(bool(report["errors"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--login", action="store_true", help="sign in interactively in the local browser")
    mode.add_argument("--apply", action="store_true", help="append results after successful validation")
    mode.add_argument("--dry-run", action="store_true", help="preview only (default)")
    parser.add_argument("--year", type=int, default=date.today().year)
    parser.add_argument("--tournament", help="filter titles discovered in My entries")
    parser.add_argument("--profile-label", help="exact accessible label of your profile menu")
    parser.add_argument("--player", default="Prashant Vurikiti")
    parser.add_argument("--alias", action="append", default=[])
    parser.add_argument("--points-to-win", type=int, choices=(15, 21))
    parser.add_argument("--consolation-games-to-win", type=int, choices=(1, 2), default=2)
    parser.add_argument("--dataset", type=Path, default=Path(__file__).with_name("badminton_data.json"))
    args = parser.parse_args(argv)
    try:
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
    except ImportError:
        parser.exit(1, "Install the optional browser requirements first. See README.md.\n")
    try:
        with local_profile() as profile, sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                str(profile), headless=False, chromium_sandbox=True, locale="en-US",
                ignore_default_args=["--password-store=basic", "--use-mock-keychain"],
            )
            context.set_default_timeout(15_000)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                if args.login:
                    page.goto(HOME, wait_until="domcontentloaded")
                    input("Sign in in the browser and return to Tournament Software. Press Enter when done. ")
                    check_page(page)
                    my_entries(page, args.profile_label, args.player)
                    print("My entries is accessible. The session is saved in your private local browser profile.")
                    return 0
                go(page, HOME)
                feed = retrieve(page, args)
            finally:
                context.close()
        return import_feed(feed, args)
    except (BrowserImportError, EOFError, OSError, ValueError) as error:
        print(f"Browser synchronization stopped. {error}", file=sys.stderr)
    except PlaywrightError:
        print("Browser synchronization stopped. A page or control was unavailable. Check login, "
              "the current site layout, and browser installation. See README.md.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
