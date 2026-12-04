"""Read Tournament Software's visible My entries and match pages with Playwright."""

import argparse
from contextlib import contextmanager
from datetime import date, timedelta
import json
from pathlib import Path
import re
import sys
from subprocess import CalledProcessError
from urllib.parse import parse_qs, urljoin, urlsplit

from sync_files import file_lock, private_profile_directory
from sync_review import review
from sync_results import MONTHS, clean, dataset_lock, key, name_key, plan, replace_dataset, round_label, score_label

HOME = "https://www.tournamentsoftware.com/"
HOSTS = {"www.tournamentsoftware.com", "tournamentsoftware.com"}
PLAYER = re.compile(r"/(?:tournament/[^/]+/player/\d+|sport/player\.aspx)/?$", re.I)
DRAW = re.compile(r"/(?:tournament/[^/]+/draw/\d+|sport/draw\.aspx)/?$", re.I)
SCHEDULE = re.compile(r"/(?:tournament/[^/]+/matches(?:/\d{8}|/\d{4}-\d{2}-\d{2})?|sport/matches\.aspx)/?$", re.I)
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
    go(page, "https://www.tournamentsoftware.com/user/entries")
    page.get_by_text("My entries", exact=True).filter(visible=True).first.wait_for()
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


def entry_page(page):
    # Allow both full navigation and a year control that updates the list in place.
    page.wait_for_load_state("domcontentloaded")
    scope = page_root(page)
    scope.locator('a[href*="/tournament/" i]:visible, a[href*="/sport/tournament" i]:visible').or_(
        visible(scope.get_by_text(NO_ENTRIES))
    ).first.wait_for(state="visible")
    check_page(page)
    entries = entry_links(page)
    if not entries and not visible(scope.get_by_text(NO_ENTRIES)).count():
        raise BrowserImportError("My entries did not expose recognized tournament links.")
    return entries


def discover(page, year, profile_label, tournament_filter, player):
    my_entries(page, profile_label, player)
    select_year(page, year)
    entries = {}
    seen = set()
    while True:
        current = entry_page(page)
        fingerprint = (page.url, tuple(current))
        if fingerprint in seen:
            raise BrowserImportError("My entries pagination repeated a page.")
        seen.add(fingerprint)
        for identifier, entry in current.items():
            entries.setdefault(identifier, entry)
        scope = page_root(page)
        next_page = visible(scope.locator('a[rel="next"]')).or_(
            named_control(scope, re.compile(r"^Next(?: page)?$", re.I))
        )
        if not next_page.count():
            break
        control = one(next_page, "next entries page")
        if (not control.is_enabled() or control.get_attribute("aria-disabled") == "true"
                or control.locator('xpath=ancestor::*[@aria-disabled="true" or contains(concat(" ", normalize-space(@class), " "), " disabled ")]').count()):
            break
        href = control.get_attribute("href")
        if href:
            if not same_site(urljoin(page.url, href)):
                raise BrowserImportError("My entries pagination points off-site.")
        prior = list(current)
        origin = page.evaluate("performance.timeOrigin")
        control.click()
        page.wait_for_function(
            r"""({origin, prior}) => performance.timeOrigin !== origin || [...document.links]
                .filter(a => a.getClientRects().length)
                .some(a => /\/tournament\/|\/sport\/tournament/i.test(a.href)
                   && !prior.some(id => a.href.toLowerCase().includes(id)))""",
            arg={"origin": origin, "prior": prior},
        )
        check_page(page)
    if tournament_filter:
        entries = {identifier: link for identifier, link in entries.items()
                   if tournament_filter.casefold() in link["name"].casefold()}
        if not entries:
            raise BrowserImportError("No My entries tournament matched --tournament.")
    return entries


def open_players(page, identifier, names, player):
    candidates = named_control(page, re.compile(r"^Players$", re.I))
    if candidates.count() == 1:
        candidates.click()
    else:
        links = set()
        for link in visible_links(page):
            href = link["href"]
            if not same_site(href):
                continue
            parsed = urlsplit(href)
            path = parsed.path.lower().rstrip("/")
            if path == f"/tournament/{identifier}/players":
                links.add(href)
            elif path == "/sport/players.aspx" and parse_qs(parsed.query).get("id", [""])[0].lower() == identifier:
                links.add(href)
        if len(links) != 1:
            raise BrowserImportError("Could not identify a unique Players page.")
        go(page, next(iter(links)))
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
        surname = player.split(",")[0].strip() if "," in player else player.split()[-1]
        if field.count() == 1:
            field.fill(surname)
        for attempt in range(30):
            if player_links():
                break
            page.wait_for_timeout(500)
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
                draw: draw[0].href,
                players: players.map(a => a.innerText.trim()),
                text: parent.innerText
            };
        }
        return null;
    });
}"""


def full_line(text, pattern):
    return re.search(rf"^(?:{pattern})$", text, re.I | re.M)


ROUND_PATTERN = (r"(?:consolation\s+|(?:main draw|finals bracket)\s*[-:]\s*)?"
                 r"(?:round (?:of )?\d+|R(?:128|64|32|16)|QF|SF|F|quarter[ -]?finals?|"
                 r"semi[ -]?finals?|finals?|group [^\n]+)(?:\s+\([^\n]+\))?")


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
    labels = {round_label(line) for line in lines if full_line(line, ROUND_PATTERN)}
    if len(labels) > 1:
        raise BrowserImportError("A match row has multiple round labels.")
    if any("consolation" in line.casefold() for line in lines):
        labels = {label if label.casefold().startswith("consolation") else f"Consolation {label.lower()}"
                  for label in labels}
        unknown = "Consolation unknown round"
    else:
        unknown = "Unknown round"
    round_name = next(iter(labels), unknown)
    winner = player_side if markers[0] == "W" else 1 - player_side
    games = [list(pair) for pair in zip(tokens[::2], tokens[1::2])]
    return {"status": "walkover" if walkover else "completed",
            "event": clean(row["event"]), "round": round_name,
            "side_a": players[:halfway], "side_b": players[halfway:],
            "winner": "AB"[winner], "games": games,
            "points_to_win": points,
            "games_to_win": consolation_games if round_name.casefold().startswith("consolation") else 2}


# Only use labeled containers and table headers. A draw's name or column position
# alone does not establish a match's round.
DRAW_EVIDENCE = r"""() => {
    const shown = el => el.getClientRects().length && getComputedStyle(el).visibility === "visible";
    const players = el => [...el.querySelectorAll("a[href]")].filter(a => shown(a) &&
        /\/(?:tournament\/[^/]+\/player\/\d+|sport\/player\.aspx)\/?$/i.test(new URL(a.href).pathname));
    const heading = el => el.querySelector(":scope > :is(h1,h2,h3,h4,h5,h6,[role=heading],header)");
    const root = document.querySelector("main") || document.body;
    const headings = [...root.querySelectorAll("h1,h2,h3,h4,h5,h6,[role=heading]")].filter(shown);
    return [...root.querySelectorAll("tr, td, li, div, article, section, [role=row]")].filter(shown).flatMap(el => {
        const links = players(el);
        if (![2, 4].includes(links.length)) return [];
        const names = links.map(a => a.innerText.trim());
        const labels = new Set();
        for (let parent = el; parent && parent !== root; parent = parent.parentElement) {
            const label = heading(parent);
            if (label && shown(label)) labels.add(label.innerText.trim());
            const labelled = parent.getAttribute("aria-labelledby");
            if (labelled) for (const id of labelled.split(/\s+/)) {
                const node = document.getElementById(id);
                if (node && shown(node)) labels.add(node.innerText.trim());
            }
            if (parent.matches("td")) {
                const table = parent.closest("table");
                const linked = (parent.getAttribute("headers") || "").split(/\s+/);
                for (const id of linked) {
                    const cell = document.getElementById(id);
                    if (cell && shown(cell)) labels.add(cell.innerText.trim());
                }
                for (const row of table?.tHead?.rows || []) {
                    if (parent.colSpan !== 1 || [...row.cells].some(cell => cell.colSpan !== 1 || cell.rowSpan !== 1))
                        continue;
                    const header = row.cells[parent.cellIndex];
                    if (header && shown(header)) labels.add(header.innerText.trim());
                }
            }
        }
        const text = el.innerText.split(/\r?\n/).map(line => line.trim());
        const scoreLines = [...el.querySelectorAll("[class~='score'], [class~='match-score'], [aria-label='Score' i]")]
            .filter(node => shown(node) && !node.parentElement.closest("[class~='score'], [class~='match-score'], [aria-label='Score' i]"))
            .map(node => node.innerText.trim());
        return [{names, labels: [...labels], text, scoreLines}];
    });
}"""


def candidate_names(values):
    """Incomplete or placeholder draw entries are not evidence for a played match."""
    if any(not isinstance(value, str) or not value.strip() for value in values):
        return None
    try:
        normalized = [name_key(value) for value in values]
    except ValueError:
        return None
    return normalized if all(normalized) else None


def exact_round(evidence, match):
    teams = [sorted(map(name_key, match[side])) for side in ("side_a", "side_b")]
    games = tuple((a, b) for a, b in match["games"])
    labels = set()
    for candidate in evidence:
        names = candidate_names(candidate["names"])
        if names is None:
            continue
        size = len(teams[0])
        sides = [sorted(names[:size]), sorted(names[size:])]
        if sides == teams:
            expected = games
        elif sides == teams[::-1]:
            expected = tuple((b, a) for a, b in games)
        else:
            continue
        scores = tuple((int(a), int(b)) for line in candidate["text"] if
                       re.fullmatch(r"(?:\d{1,2}\s*[-–]\s*\d{1,2}[,; ]*)+", line)
                       for a, b in re.findall(r"(\d{1,2})\s*[-–]\s*(\d{1,2})", line))
        if not scores:
            # Some layouts render scores as separate cells inside an explicit score element.
            numeric = " ".join(candidate.get("scoreLines", []))
            if re.fullmatch(r"(?:\d{1,2}[\s,;–-]*)+", numeric):
                points = [int(point) for point in re.findall(r"\d{1,2}", numeric)]
                if len(points) % 2 == 0:
                    scores = tuple(zip(points[::2], points[1::2]))
        if expected:
            if scores != expected:
                continue
        elif scores or not any(full_line(line, r"walkover|w/o") for line in candidate["text"]):
            continue
        source_labels = candidate["labels"] + candidate["text"]
        stages = {round_label(label) for label in source_labels if full_line(label, ROUND_PATTERN)}
        consolation = any(re.fullmatch(r"consolation(?: draw| bracket)?", label, re.I)
                          for label in source_labels)
        if consolation:
            stages = {stage if stage.casefold().startswith("consolation") else f"Consolation {stage.lower()}"
                      for stage in stages}
        labels.update(stages)
    return next(iter(labels)) if len(labels) == 1 else None


# Schedule cards explicitly pair the event and stage in a header, e.g.
# "Open MS • Round of 64". Use only the smallest visible card around its H2H.
SCHEDULE_CARDS = r"""() => {
    // Some schedules render players as plain text and H2H as an icon.
    // Anchor to the visible event/round header rather than either link.
    const root = document.querySelector("main") || document.body;
    const shown = el => el.getClientRects().length && getComputedStyle(el).visibility === "visible";
    const stage = "(?:(?:consolation|main draw|finals bracket)\\s*[-:]?\\s*)?(?:round\\s+(?:of\\s+)?\\d+|quarter[ -]?finals?|semi[ -]?finals?|finals?|R(?:128|64|32|16)|QF|SF|F|group\\s+[A-Z0-9]+)(?:\\s+\\([^\\n]+\\))?";
    const header = new RegExp("^([^\\n•·]{1,80}?)\\s*(?:[•·]\\s*|\\s+)" + "(" + stage + ")$", "i");
    const nodes = [...root.querySelectorAll("*")].flatMap(el => {
        if (!el.textContent || el.textContent.length > 200 || !shown(el)) return [];
        const text = (el.innerText || "").trim();
        const match = text.match(header);
        return match ? [{el, event: match[1].trim(), stage: match[2].trim()}] : [];
    });
    const headers = nodes.filter(node => !nodes.some(other =>
        other.el !== node.el && node.el.contains(other.el)));
    return headers.map(node => {
        let card = node.el;
        for (let parent = card.parentElement; parent && parent !== root; parent = parent.parentElement) {
            if (headers.some(other => other.el !== node.el && parent.contains(other.el))) break;
            card = parent;
        }
        return {event: node.event, stage: node.stage, text: card.innerText};
    });
}"""


def roster_key(sides):
    return tuple(sorted(tuple(sorted(map(name_key, side))) for side in sides))


def event_key(value):
    return re.sub(r"[\W_]+", "", value.casefold())


def text_roster_matches(text, match):
    """Require every complete player name, with the same two team groupings."""
    normalized = " " + key(text.replace("'", "").replace("’", "")) + " "
    expected = match["side_a"] + match["side_b"]
    found = []
    for player in expected:
        canonical = name_key(player)
        words = canonical.split()
        variants = {canonical}
        if len(words) > 1:
            variants.add(" ".join([words[-1], *words[:-1]]))
        positions = {hit.start() for variant in variants
                     for hit in re.finditer(r"(?<!\w)" + re.escape(variant) + r"(?!\w)", normalized)}
        if len(positions) != 1:
            return False
        found.append((next(iter(positions)), player))
    if len({position for position, _ in found}) != len(expected):
        return False
    ordered = [name for _, name in sorted(found)]
    size = len(match["side_a"])
    return roster_key([ordered[:size], ordered[size:]]) == roster_key([match["side_a"], match["side_b"]])


def schedule_round(cards, match):
    """Use a unique explicit event/stage and exact team pairing, never match order."""
    wanted = roster_key([match["side_a"], match["side_b"]])
    size = len(match["side_a"])
    matching = []
    for card in cards:
        if "event" in card and "stage" in card:
            if event_key(card["event"]) != event_key(match["event"]):
                continue
            if not re.fullmatch(ROUND_PATTERN, card["stage"], re.I):
                continue
            if text_roster_matches(card["text"], match):
                matching.append(round_label(card["stage"]))
            continue
        # Support the older structured evidence format used in fixtures.
        names = card.get("names", [])
        if len(names) != size * 2 or candidate_names(names) is None or roster_key([names[:size], names[size:]]) != wanted:
            continue
        headers = set()
        for label in re.finditer(r"([^\n•·]+?)\s*[•·]\s*([^\n•·]+)", card["text"]):
            event, stage = (part.strip() for part in label.groups())
            if event_key(event) == event_key(match["event"]) and re.fullmatch(ROUND_PATTERN, stage, re.I):
                headers.add(round_label(stage))
        if len(headers) == 1:
            matching.append(next(iter(headers)))
        elif headers:
            return None
    return matching[0] if len(matching) == 1 else None


def schedule_href(page, identifier):
    urls = {link["href"] for link in visible_links(page)
            if related_page(link["href"], identifier, SCHEDULE)
            and link["name"].casefold() == "matches"}
    return next(iter(urls)) if len(urls) == 1 else None


def read_schedule(page, href, identifier, tournament, inspect_player=None):
    """Read each displayed date tab, requiring the corresponding date heading."""
    go(page, href)
    if not related_page(page.url, identifier, SCHEDULE):
        raise BrowserImportError("The Matches tab redirected outside the tournament schedule.")
    start = date.fromisoformat(tournament["start_date"])
    end = date.fromisoformat(tournament["end_date"])
    cards = []
    for offset in range((end - start).days + 1):
        day = start + timedelta(days=offset)
        # The heading has the full date, while tabs have weekday/day/month.
        heading = re.compile(rf"^{day:%A},?\s+{day:%B}\s+0?{day.day},?\s+{day.year}$", re.I)
        date_label = re.compile(rf"^(?:{day:%a}|{day:%A})\s+0?{day.day}\s+(?:{day:%b}|{day:%B})$", re.I)
        current = page.get_by_text(heading).filter(visible=True)
        if not current.count():
            control = named_control(page, date_label)
            if not control.count():
                control = page.get_by_text(date_label).filter(visible=True)
            if control.count() != 1:
                print(f"Schedule date tab not uniquely identified: {day}", file=sys.stderr)
                return []
            control.click()
            current.first.wait_for(state="visible")
        check_page(page)
        if not related_page(page.url, identifier, SCHEDULE):
            raise BrowserImportError("A schedule date redirected outside the tournament.")
        if inspect_player:
            search = visible(page.locator('input').filter(visible=True))
            candidates = [field for field in search.all()
                          if re.search(r"search.*player", " ".join(
                              field.get_attribute(attr) or "" for attr in ("placeholder", "aria-label", "title")), re.I)]
            if len(candidates) != 1:
                raise BrowserImportError("Could not identify a unique Matches player search field.")
            field = candidates[0]
            field.fill(inspect_player)
            # The site filters after a short debounce. This is a diagnostic only,
            # not a completeness check or an import.
            page.wait_for_timeout(1800)
            check_page(page)
        # Wait for the matching date heading, then read only rendered match cards.
        daily = []
        for attempt in range(10):
            daily = page.evaluate(SCHEDULE_CARDS)
            if daily:
                break
            page.wait_for_timeout(500)
        if not daily:
            lines = page.locator("body").inner_text().splitlines()
            stage_lines = [line.strip()[:120] for line in lines
                           if re.search(r"\b(?:round of|quarter.?final|semi.?final|final)\b", line, re.I)]
            print(f"Visible round text samples: {stage_lines[:8]}", file=sys.stderr)
        print(f"Schedule {day}: {len(daily)} labeled match cards", file=sys.stderr)
        if inspect_player:
            print(f"\n--- {day} ---")
            # Capture only visible schedule text, not page HTML, cookies or profile data.
            text = page.locator("body").inner_text()
            text = re.split(r"\bMatch schedule\b", text, maxsplit=1, flags=re.I)[-1]
            lines = text.splitlines()
            names = [i for i, line in enumerate(lines)
                     if inspect_player.casefold() in line.casefold()]
            if names:
                indices = set()
                for index in names:
                    indices.update(range(max(0, index - 10), min(len(lines), index + 16)))
                print("\n".join(lines[i] for i in sorted(indices)))
            else:
                print("No matching player name visible. Schedule sample:")
                print("\n".join(lines[:25]))
            target = re.compile(r"(?<!\w)" + re.escape(inspect_player) + r"(?!\w)", re.I)
            own = [card for card in daily if target.search(card["text"])]
            print(f"Recognized personal cards: {len(own)}")
            for card in own:
                print(json.dumps(card, ensure_ascii=False))
            if own:
                print("End of personal card evidence.")
        cards.extend(daily)
    return cards


def validate_scoring(match, consolation_games):
    if match["status"] != "completed":
        return
    match["games_to_win"] = consolation_games if match["round"].casefold().startswith("consolation") else 2
    if match["points_to_win"] is not None:
        return
    winner = int(match["winner"] == "B")
    formats = []
    for target in (15, 21):
        try:
            score_label(match["games"], winner, 0, target, match["games_to_win"])
        except ValueError:
            continue
        formats.append(target)
    if len(formats) != 1:
        raise BrowserImportError("Could not verify the scoring format from the completed scores. Set --points-to-win for this tournament.")
    match["points_to_win"] = formats[0]


# The live draw diagnostic confirmed these selectors. Scope to the bracket:
# the chronological list below it contains duplicate matches without round data.
BRACKET_ROUNDS = r"""() => {
    const shown = el => el.getClientRects().length && getComputedStyle(el).visibility === "visible";
    const lines = document.body.innerText.split(/\r?\n/).map(x => x.trim());
    const sizes = [...new Set(lines.filter(x => /^Size\s+\d+$/i.test(x)).map(x => +x.match(/\d+/)[0]))];
    const size = sizes.length === 1 ? sizes[0] : null;
    const elimination = lines.some(x => /^Elimination$/i.test(x));
    // The observed slides are siblings; do not assume a particular outer
    // wrapper or require horizontal viewport visibility.
    const slides = [...document.querySelectorAll("swiper-slide.bracket-round__item")].filter(shown);
    const parents = [...new Set(slides.map(s => s.parentElement))];
    const groups = parents.map(parent => slides.filter(s => s.parentElement === parent));
    const diagnostics = {size, elimination, groups: groups.map(g => g.map(slide => ({
        wrappers: slide.querySelectorAll(".bracket-round__match-group-wrapper").length,
        matches: slide.querySelectorAll(".match").length
    })))};
    if (!size || !elimination) return {diagnostics};
    const eligible = groups.filter(g => g.length === Math.log2(size) && g.every((slide,i) =>
        slide.querySelectorAll(".bracket-round__match-group-wrapper").length === Math.max(1,size / 2**(i+2))
        && slide.querySelectorAll(".match").length === size / 2**(i+1)));
    if (eligible.length !== 1) return {diagnostics};
    const columns = eligible[0].map(slide => ({
        x: slide.getBoundingClientRect().x,
        matches: [...slide.querySelectorAll(".match")].map(card => {
            const sides = [...card.querySelectorAll(".match__row-wrapper > .match__row")];
            const teams = sides.map(side => [...side.querySelectorAll(".match__row-title-value-content .nav-link__value")].map(n => n.innerText.trim()));
            const body = card.querySelector(".match__body");
            return {teams, winner: sides.map(side => side.classList.contains("has-won")),
                    text: body ? body.innerText : ""};
        })
    }));
    return {size, columns, diagnostics};
}"""


def bracket_rounds(data, match):
    """Map a complete elimination bracket to a uniquely verified match."""
    if not data or match["status"] != "completed":
        return None
    size = data["size"]
    columns = data["columns"]
    if not isinstance(size, int) or size < 2 or size & (size - 1):
        return None
    if len(columns) != size.bit_length() - 1:
        return None
    if any(a["x"] >= b["x"] for a, b in zip(columns, columns[1:])):
        return None
    # Full slot counts include byes. Refuse shortened or nonstandard layouts.
    if any(len(column["matches"]) != size // (2 ** (i + 1))
           for i, column in enumerate(columns)):
        return None
    expected = [sorted(map(name_key, match[side])) for side in ("side_a", "side_b")]
    games = [tuple(pair) for pair in match["games"]]
    winner = int(match["winner"] == "B")
    found = []
    for i, column in enumerate(columns):
        for card in column["matches"]:
            normalized = [candidate_names(team) for team in card["teams"]]
            if len(normalized) != 2 or any(team is None or not team for team in normalized):
                continue
            teams = [sorted(team) for team in normalized]
            if teams == expected:
                scores, winning_side = games, winner
            elif teams == expected[::-1]:
                scores, winning_side = [(b, a) for a, b in games], 1 - winner
            else:
                continue
            if card["winner"] != [winning_side == 0, winning_side == 1]:
                continue
            # In the observed match body, game scores follow the team rows
            # as alternating A/B values; the date lives outside match__body.
            numbers = [int(n) for line in card["text"].splitlines()
                       if re.fullmatch(r"\d{1,2}(?:\s+\d{1,2})*", line.strip())
                       for n in line.split()]
            if list(zip(numbers[::2], numbers[1::2])) != scores or len(numbers) != 2 * len(scores):
                continue
            remaining = size // (2 ** i)
            found.append({2: "Final", 4: "Semi final", 8: "Quarter final"}.get(remaining, f"Round of {remaining}"))
    return found[0] if len(found) == 1 else None


def read_bracket(page):
    # Wait for the asynchronously rendered sibling slides, not the header.
    data = None
    for attempt in range(20):
        data = page.evaluate(BRACKET_ROUNDS)
        if data and data.get("columns"):
            size = data["size"]
            columns = data["columns"]
            if size > 1 and len(columns) == size.bit_length() - 1 and all(
                len(col["matches"]) == size // (2 ** (i + 1)) for i, col in enumerate(columns)
            ):
                print(f"Elimination bracket size {size}: {[len(c['matches']) for c in columns]} matches per round", file=sys.stderr)
                return data
        page.wait_for_timeout(500)
    print(f"Bracket layout not recognized: {json.dumps((data or {}).get('diagnostics', {}))}", file=sys.stderr)
    return None


def extract_results(page, names, points, consolation_games, tournament, identifier):
    check_page(page)
    summary = re.compile(
        r"Win\s*[-–—/]?\s*Loss\s*:?\s*(\d+)\s*[-–—]\s*(\d+)\s*\(\s*(\d+)\s*\)", re.I
    )
    summaries = set()
    for attempt in range(30):
        summaries = set(summary.findall(page.locator("body").inner_text()))
        if summaries:
            break
        page.wait_for_timeout(500)
    if len(summaries) != 1:
        raise BrowserImportError("Could not identify a unique win/loss summary.")
    wins, losses, played = map(int, summaries.pop())
    if wins + losses != played:
        raise BrowserImportError("Invalid win/loss summary.")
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
    schedule_url = schedule_href(page, identifier)
    draws = {}
    # Prefer verified bracket structure for elimination draws. Do not infer
    # consolation rounds from the main bracket.
    for row, match in zip(rows, matches):
        if match["status"] not in {"completed", "walkover"} or not match["round"].casefold().endswith("unknown round"):
            continue
        href = row["draw"]
        if not related_page(href, identifier, DRAW):
            raise BrowserImportError("A player result points to a draw outside the tournament.")
        if href not in draws:
            go(page, href)
            if not related_page(page.url, identifier, DRAW):
                raise BrowserImportError("The draw redirected away from the tournament draw.")
            bracket = read_bracket(page)
            draws[href] = (bracket, page.evaluate(DRAW_EVIDENCE))
        bracket, explicit = draws[href]
        stage = None
        if not match["round"].casefold().startswith("consolation"):
            stage = bracket_rounds(bracket, match)
        if not stage:
            stage = exact_round(explicit, match)
        if stage and (not match["round"].casefold().startswith("consolation")
                      or stage.casefold().startswith("consolation")):
            match["round"] = stage
            print(f"Draw round: {match['event']} - {stage}", file=sys.stderr)
    # Use explicit daily schedule labels only for rounds still unresolved.
    if schedule_url and any(m["round"].casefold().endswith("unknown round") for m in recordable):
        schedule = read_schedule(page, schedule_url, identifier, tournament)
        pairings = [(event_key(m["event"]), roster_key([m["side_a"], m["side_b"]])) for m in recordable]
        for match in recordable:
            if not match["round"].casefold().endswith("unknown round"):
                continue
            pairing = (event_key(match["event"]), roster_key([match["side_a"], match["side_b"]]))
            stage = schedule_round(schedule, match) if pairings.count(pairing) == 1 else None
            if stage and (not match["round"].casefold().startswith("consolation")
                          or stage.casefold().startswith("consolation")):
                match["round"] = stage
                print(f"Schedule round: {match['event']} - {stage}", file=sys.stderr)
    for match in recordable:
        validate_scoring(match, consolation_games)
    return matches


# Read only rendered bracket text and layout metadata for the selected player.
BRACKET_INSPECT = r"""(player) => {
    const root = document.querySelector("main") || document.body;
    const normalize = s => s.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
    const target = normalize(player);
    const reversed = target.split(" ").slice(-1).concat(target.split(" ").slice(0,-1)).join(" ");
    const shown = el => el.getClientRects().length && getComputedStyle(el).visibility === "visible";
    const own = el => {
        const text = normalize(el.innerText || "");
        return text === target || text === reversed || (text.startsWith(target + " ") && /^\d+$/.test(text.slice(target.length+1))) || (text.startsWith(reversed + " ") && /^\d+$/.test(text.slice(reversed.length+1)));
    };
    const nodes = [...root.querySelectorAll("*")].filter(el =>
        shown(el) && !el.closest('header,nav,.masthead,.masthead__user,.dropdown') && own(el));
    const leaves = nodes.filter(el => !nodes.some(other => el !== other && el.contains(other)));
    const describe = el => {
        const r = el.getBoundingClientRect();
        const className = typeof el.className === "string" ? el.className : "";
        const text = (el.innerText || "").trim();
        return {tag: el.tagName, className: className.slice(0,160), x: Math.round(r.x),
                y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height),
                children: el.children.length, siblings: el.parentElement?.children.length || 0,
                text: text.length <= 320 ? text : null};
    };
    return {
        header: (root.innerText || "").split("\n").map(x=>x.trim()).filter(x =>
            /^(?:elimination|size\s+\d+|round robin|group|draw|consolation|matches)$/i.test(x)).slice(0,20),
        playerText: (root.innerText || "").split("\n").map(x=>x.trim()).filter(x =>
            x.toLowerCase().includes(target.split(" ").slice(-1)[0])).slice(0,20),
        bracketHints: [...root.querySelectorAll('[class*="bracket" i],[class*="draw" i],[class*="round" i]')].filter(shown).slice(0,25).map(el => ({tag:el.tagName, className:String(el.className).slice(0,160), children:el.children.length})),
        matches: leaves.slice(0,10).map(el => {
            const chain = [];
            for (let parent = el; parent && parent !== root && chain.length < 12; parent = parent.parentElement) {
                chain.push(describe(parent));
            }
            return chain;
        })
    };
}"""


def inspect_draws(page, args, identifier, entry):
    go(page, entry["href"])
    names = {name_key(name) for name in (args.player, *args.alias)}
    open_players(page, identifier, names, args.player)
    # Match result cards are the already-validated source of the draw URLs.
    page.get_by_text(re.compile(r"^Win\s*[-–—/]?\s*Loss", re.I)).first.wait_for()
    rows = page.evaluate(MATCH_ROWS)
    if any(row is None for row in rows):
        raise BrowserImportError("Could not read draw links from the player results.")
    draws = {row["draw"]: row["event"] for row in rows
             if row["draw"] and related_page(row["draw"], identifier, DRAW)}
    if not draws:
        raise BrowserImportError("No matching draw links found.")
    for href, event in draws.items():
        go(page, href)
        if not related_page(page.url, identifier, DRAW):
            raise BrowserImportError("The draw redirected outside the tournament.")
        evidence = None
        for attempt in range(30):
            evidence = page.evaluate(BRACKET_INSPECT, args.player)
            if evidence["matches"]:
                break
            page.wait_for_timeout(500)
        print("\nDRAW:", event, urlsplit(page.url).path)
        print(json.dumps(evidence, ensure_ascii=False))
        if not evidence["matches"]:
            # The bracket might render in a same-site child frame.
            for frame in page.frames:
                if frame == page.main_frame or not same_site(frame.url):
                    continue
                print("FRAME:", urlsplit(frame.url).path)
                print(json.dumps(frame.evaluate(BRACKET_INSPECT, args.player), ensure_ascii=False))
            print("No bracket entries identified; account header excluded.")
        print("END DRAW")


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
        open_players(page, identifier, names, args.player)
        tournament["matches"] = extract_results(page, names, points, args.consolation_games_to_win, tournament, identifier)
        tournaments.append(tournament)
    return {"version": 1, "tournaments": tournaments}


@contextmanager
def local_profile():
    profile = private_profile_directory()
    with file_lock(profile / ".sync.lock", timeout=0):
        yield profile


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
    mode.add_argument("--inspect-draws", action="store_true", help="inspect visible bracket structure without importing data")
    mode.add_argument("--inspect-matches", action="store_true", help="inspect visible personal match schedule without changing data")
    mode.add_argument("--login", action="store_true", help="sign in interactively in the local browser")
    mode.add_argument("--apply", action="store_true", help="append results after successful validation")
    mode.add_argument("--dry-run", action="store_true", help="preview only (default)")
    mode.add_argument("--review", action="store_true", help="preview and prompt before applying or publishing")
    parser.add_argument("--year", type=int, default=date.today().year)
    parser.add_argument("--prompt-year", action="store_true", help="ask for a year before launching the browser")
    parser.add_argument("--tournament", help="filter titles discovered in My entries")
    parser.add_argument("--profile-label", help="exact accessible label of your profile menu")
    parser.add_argument("--player", default="Prashant Vurikiti")
    parser.add_argument("--alias", action="append", default=[])
    parser.add_argument("--points-to-win", type=int, choices=(15, 21))
    parser.add_argument("--consolation-games-to-win", type=int, choices=(1, 2), default=2)
    parser.add_argument("--dataset", type=Path, default=Path(__file__).with_name("badminton_data.json"))
    args = parser.parse_args(argv)
    if args.prompt_year:
        try:
            args.year = int(input("Tournament year (YYYY): ").strip())
        except (EOFError, ValueError):
            parser.exit(1, "Enter a four-digit year.\n")
    if not 1900 <= args.year <= 9998:
        parser.error("year must be between 1900 and 9998")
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
                if args.inspect_draws:
                    entries = discover(page, args.year, args.profile_label, args.tournament, args.player)
                    if not args.tournament or len(entries) != 1:
                        raise BrowserImportError("For draw inspection, select exactly one --tournament.")
                    identifier, entry = next(iter(entries.items()))
                    inspect_draws(page, args, identifier, entry)
                    return 0
                if args.inspect_matches:
                    entries = discover(page, args.year, args.profile_label, args.tournament, args.player)
                    if not args.tournament or len(entries) != 1:
                        raise BrowserImportError("For schedule inspection, select exactly one --tournament.")
                    identifier, entry = next(iter(entries.items()))
                    go(page, entry["href"])
                    tournament = tournament_metadata(page, args.year)
                    href = schedule_href(page, identifier)
                    if not href:
                        raise BrowserImportError("Could not locate a unique tournament Matches tab.")
                    read_schedule(page, href, identifier, tournament, inspect_player=args.player)
                    return 0
                feed = retrieve(page, args)
            finally:
                context.close()
        return review(feed, args) if args.review else import_feed(feed, args)
    except (BrowserImportError, EOFError, OSError, ValueError) as error:
        print(f"Browser synchronization stopped. {error}", file=sys.stderr)
    except CalledProcessError as error:
        print(f"Git operation failed ({error.returncode}). Check the working tree before retrying.", file=sys.stderr)
    except PlaywrightError:
        print("Browser synchronization stopped. A page or control was unavailable. Check login, "
              "the current site layout, and browser installation. See README.md.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
