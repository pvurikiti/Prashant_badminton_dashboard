"""Import a local, structured tournament results feed into the dashboard history."""

import argparse
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata

from sync_files import file_lock

FIELDS = ("tournament", "date", "location", "event", "partner", "round",
          "opponents", "score", "result")
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
SKIP_STATUSES = {"bye", "cancelled", "canceled", "scheduled", "in progress",
                 "incomplete", "retired", "disqualified", "not played"}


def clean(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonempty text")
    return " ".join(value.split())


def key(value):
    normalized = unicodedata.normalize("NFKD", clean(value).casefold())
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", normalized))


def unseeded(value):
    return re.sub(r"\s+\[\d+(?:/\d+)?\]$", "", clean(value))


def name_key(value):
    value = unseeded(value)
    if "," in value:
        last, first = value.split(",", 1)
        value = f"{first} {last}"
    return key(value.replace("'", "").replace("’", ""))


def tournament_key(value, year):
    value = clean(value)
    value = re.sub(rf"['’](?:u)?{year % 100:02d}\b", str(year), value, flags=re.I)
    return " ".join(part for part in key(value).split() if part != str(year))


def event_key(value):
    value = key(value)
    # Retain qualifiers (e.g. age group) when the label is outside the common forms.
    labels = {"men s doubles": "md", "mens doubles": "md", "men doubles": "md",
              "mixed doubles": "xd", "men s singles": "ms", "mens singles": "ms",
              "men singles": "ms", "singles": "ms"}
    for label, code in labels.items():
        value = re.sub(rf"\b{label}\b", code, value)
    for kind in ("md", "xd", "ms", "wd", "ws"):
        match = re.fullmatch(
            rf"(?:{kind} )?(?:([a-e]) ?{kind}|{kind} ([a-e]))", value
        )
        if match:
            return (match[1] or match[2]) + kind
    return value


def round_label(value):
    value = key(value)
    value = re.sub(r"^(?:main draw|finals bracket) (?=(?:round of|quarter|semi|final))", "", value)
    consolation = re.match(r"^(?:cons|consolation) ", value)
    if consolation:
        value = value[consolation.end():]
    value = re.sub(r"\br ?(128|64|32|16)\b", r"round of \1", value)
    value = re.sub(r"\b(?:qf|quarter ?finals?)\b", "quarter final", value)
    value = re.sub(r"\b(?:sf|semi ?finals?)\b", "semi final", value)
    if value in {"f", "finals"}:
        value = "final"
    if consolation:
        return "Consolation " + value
    return "Main Draw" if value == "main draw" else value.capitalize()


def date_label(day):
    return f"{MONTHS[day.month - 1]} {day.day} {day.year}"


def history_dates(value):
    start, separator, end = clean(value).partition(" to ")
    if not separator:
        day = datetime.strptime(start, "%b %d %Y").date()
        return day, day
    last = datetime.strptime(end, "%b %d %Y").date()
    if len(start.split()) == 2:
        first = datetime.strptime(f"{start} {last.year}", "%b %d %Y").date()
        if first > last:
            first = first.replace(year=last.year - 1)
    else:
        first = datetime.strptime(start, "%b %d %Y").date()
    if first > last:
        raise ValueError(f"invalid historical date range: {value}")
    return first, last


def identity(record, year):
    partner = record["partner"]
    return (
        tournament_key(record["tournament"], year),
        event_key(record["event"]),
        key(round_label(record["round"])),
        name_key(partner) if partner else "none",
        tuple(sorted(name_key(name) for name in record["opponents"].split("&"))),
    )


def score_label(games, winner, player_side, target, wins_required):
    if type(target) is not int or target not in {15, 21}:
        raise ValueError("points_to_win must be 15 or 21")
    if type(wins_required) is not int or wins_required not in {1, 2}:
        raise ValueError("games_to_win must be 1 or 2")
    if not isinstance(games, list) or not games:
        raise ValueError("completed match needs game scores")
    wins = [0, 0]
    formatted = []
    cap = {15: 21, 21: 30}[target]
    for pair in games:
        if wins_required in wins:
            raise ValueError("score contains a game after the match was decided")
        if (not isinstance(pair, list) or len(pair) != 2
                or any(type(points) is not int or points < 0 for points in pair)):
            raise ValueError("games must contain pairs of nonnegative integers")
        high, low = sorted(pair, reverse=True)
        if high != min(cap, max(target, low + 2)) or low >= high:
            raise ValueError("invalid or unfinished game score")
        wins[int(pair[1] > pair[0])] += 1
        formatted.append(f"{pair[player_side]}-{pair[1 - player_side]}")
    if wins[winner] != wins_required:
        raise ValueError("score does not establish the reported match winner")
    return ", ".join(formatted)


def team_names(team):
    if not isinstance(team, list) or len(team) not in {1, 2}:
        raise ValueError("team must contain one or two player names")
    names = [unseeded(name) for name in team]
    if any("&" in name or not name_key(name) or name_key(name) in {"bye", "tbd", "unknown"}
           for name in names):
        raise ValueError("invalid player name")
    return names


def extract_match(match, player_names, base):
    status = key(match["status"])
    if status in SKIP_STATUSES:
        return None, status
    if status not in {"completed", "walkover"}:
        raise ValueError(f"unknown match status: {status}")
    teams = [team_names(match["side_a"]), team_names(match["side_b"])]
    names = [name_key(name) for team in teams for name in team]
    sides = [i for i, team in enumerate(teams) for name in team
             if name_key(name) in player_names]
    if not sides:
        return None, "other player"
    if len(sides) != 1 or len(set(names)) != len(names) or len(teams[0]) != len(teams[1]):
        raise ValueError("ambiguous player or inconsistent teams")
    side = sides[0]
    if match["winner"] not in ("A", "B"):
        raise ValueError("winner must be A or B")
    winner = int(match["winner"] == "B")
    if status == "walkover":
        if match.get("games", []) != []:
            raise ValueError("walkover must have no game scores")
        score = "Walkover"
    else:
        score = score_label(match["games"], winner, side,
                            match.get("points_to_win", 21), match.get("games_to_win", 2))
    return {
        **base,
        "event": clean(match["event"]),
        "partner": next((name for name in teams[side] if name_key(name) not in player_names), "None"),
        "round": round_label(match["round"]),
        "opponents": " & ".join(teams[1 - side]),
        "score": score,
        "result": "Win" if side == winner else "Loss",
    }, None


def main_draw_identity(match_key):
    if not re.fullmatch(r"main draw|round of \d+|quarter final|semi final|final", match_key[2]):
        return None
    return match_key[:2] + match_key[3:]


def result_signature(record):
    return key(record["score"].replace("–", "-")), key(record["result"])


def plan(history, feed, player, aliases=()):
    if not isinstance(history, list) or any(
        not isinstance(row, dict) or set(row) != set(FIELDS) for row in history
    ):
        raise ValueError("dataset does not match the dashboard schema")
    if type(feed["version"]) is not int or feed["version"] != 1:
        raise ValueError("unsupported feed version")
    if not isinstance(feed["tournaments"], list):
        raise ValueError("tournaments must be a list")
    names = {name_key(name) for name in (player, *aliases)}
    if "" in names:
        raise ValueError("invalid player or alias")
    index = defaultdict(list)
    main_draw = defaultdict(list)
    pairings = defaultdict(list)
    titles = defaultdict(list)
    for row in history:
        start, end = history_dates(row["date"])
        match_key = identity(row, start.year)
        titles[match_key[0]].append((start, end, row["tournament"]))
        index[match_key].append((start, end, row))
        pairings[match_key[:2] + match_key[3:]].append((start, end, match_key[2], row))
        bracket_key = main_draw_identity(match_key)
        if bracket_key is not None:
            main_draw[bracket_key].append((start, end, match_key[2], row))
    additions, errors, unresolved, skipped = [], [], [], Counter()
    for i, tournament in enumerate(feed["tournaments"], 1):
        try:
            status = key(tournament["status"])
            if status in {"cancelled", "canceled"}:
                skipped["cancelled tournament"] += 1
                continue
            if status not in {"active", "completed"}:
                raise ValueError(f"unknown tournament status: {status}")
            start = date.fromisoformat(tournament["start_date"])
            end = date.fromisoformat(tournament["end_date"])
            if end < start:
                raise ValueError("tournament ends before it starts")
            title = clean(tournament["name"])
            title_key = tournament_key(title, start.year)
            if not title_key:
                raise ValueError("invalid tournament name")
            matching_titles = [existing for first, last, existing in titles[title_key]
                               if first.year == start.year and first <= end and start <= last]
            title = next(iter(matching_titles), title)
            titles[title_key].append((start, end, title))
            base = {"tournament": title, "date": date_label(start), "location": clean(tournament["location"])}
            if start != end:
                base["date"] += " to " + date_label(end)
            matches = tournament["matches"]
            if not isinstance(matches, list):
                raise ValueError("matches must be a list")
        except (KeyError, TypeError, ValueError) as error:
            errors.append(f"tournament {i}: {error}")
            continue
        for j, match in enumerate(matches, 1):
            try:
                row, reason = extract_match(match, names, base)
                if reason:
                    skipped[reason] += 1
                    continue
                match_key = identity(row, start.year)
                existing = [old for first, last, old in index[match_key]
                            if first.year == start.year and first <= end and start <= last]
                bracket_key = main_draw_identity(match_key)
                if not existing and bracket_key is not None:
                    existing = [
                        old for first, last, stage, old in main_draw[bracket_key]
                        if first.year == start.year and first <= end and start <= last
                        and "main draw" in (stage, match_key[2])
                    ]
                    if len(existing) > 1:
                        raise ValueError("ambiguous match with an unspecified main-draw round")
                unknown_round = match_key[2].endswith("unknown round")
                if not existing:
                    # Missing stages can establish a duplicate only for one matching pairing.
                    existing = [
                        old for first, last, stage, old in pairings[match_key[:2] + match_key[3:]]
                        if first.year == start.year and first <= end and start <= last
                        and (unknown_round or stage.endswith("unknown round"))
                        and (not match_key[2].startswith("consolation ") or stage.startswith("consolation ")
                             or stage == "unknown round")
                        and (stage != "consolation unknown round" or match_key[2].startswith("consolation ")
                             or match_key[2] == "unknown round")
                    ]
                    if len(existing) > 1:
                        raise ValueError("ambiguous match with an unverified round")
                if existing:
                    if all(result_signature(old) == result_signature(row) for old in existing):
                        skipped["duplicate"] += 1
                        continue
                    raise ValueError("conflicting result for an existing match")
                if unknown_round:
                    unresolved.append(row)
                    raise ValueError(f"round unavailable for {title}, {row['event']} vs {row['opponents']}")
                same_score = [
                    old for first, last, stage, old in pairings[match_key[:2] + match_key[3:]]
                    if first.year == start.year and first <= end and start <= last
                    and stage.startswith("consolation ") == match_key[2].startswith("consolation ")
                    and result_signature(old) == result_signature(row)
                ]
                if same_score:
                    raise ValueError(f"matching teams and score under a different historical round: {same_score[0]['round']}")
                index[match_key].append((start, end, row))
                pairings[match_key[:2] + match_key[3:]].append((start, end, match_key[2], row))
                if bracket_key is not None:
                    main_draw[bracket_key].append((start, end, match_key[2], row))
                additions.append(row)
            except (KeyError, TypeError, ValueError) as error:
                errors.append(f"tournament {i}, match {j}: {error}")
    report = {"new_records": additions, "skipped": dict(skipped), "errors": errors}
    if unresolved:
        report["unresolved_rounds"] = unresolved
    return report


def replace_dataset(path, rows):
    output = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp = Path(output.name)
    try:
        with output:
            if os.name != "nt":
                os.chmod(temp, stat.S_IMODE(path.stat().st_mode))
            json.dump(rows, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        # Windows requires the temporary file handle to be closed before replacement.
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def dataset_lock(path):
    return file_lock(path.with_name(path.name + ".sync.lock"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("feed", type=Path)
    parser.add_argument("--dataset", type=Path, default=Path(__file__).with_name("badminton_data.json"))
    parser.add_argument("--player", default="Prashant Vurikiti")
    parser.add_argument("--alias", action="append", default=[])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="preview changes (default)")
    mode.add_argument("--apply", action="store_true", help="append validated records")
    args = parser.parse_args(argv)
    path = args.dataset.resolve()
    try:
        feed = json.loads(args.feed.read_text(encoding="utf-8"))
        # Hold the lock across read, merge and replacement.
        with dataset_lock(path) if args.apply else nullcontext():
            history = json.loads(path.read_text(encoding="utf-8"))
            report = plan(history, feed, args.player, args.alias)
            if args.apply and report["new_records"] and not report["errors"]:
                replace_dataset(path, history + report["new_records"])
    except (OSError, KeyError, TypeError, ValueError) as error:
        report = {"new_records": [], "skipped": {}, "errors": [str(error)]}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
