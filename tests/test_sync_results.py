from collections import Counter
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sync_results import FIELDS, plan, score_label

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/2026_hndrd_bay.json"
DATASET = ROOT / "badminton_data.json"
PLAYER = "Prashant Vurikiti"


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.history = json.loads(DATASET.read_text())
        self.feed = json.loads(FIXTURE.read_text())
        self.event = self.feed["tournaments"][0]
        self.match = self.event["matches"][0]

    def test_published_event(self):
        report = plan(self.history, self.feed, PLAYER)
        rows = report["new_records"]
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["skipped"], {"bye": 2})
        self.assertEqual(Counter(row["result"] for row in rows), {"Win": 8, "Loss": 3})
        self.assertEqual(Counter(row["event"] for row in rows), {"DXD": 5, "EMD": 4, "EMS": 2})
        self.assertTrue(all(tuple(row) == FIELDS for row in rows))
        self.assertEqual(rows[0]["opponents"], "Tue Le & Chonlakorn Rattanawong")
        self.assertEqual(rows[1]["score"], "16-14, 11-15, 15-13")
        self.assertEqual(rows[-1]["score"], "12-15, 8-15")
        self.assertEqual(rows[-1]["partner"], "None")
        self.assertEqual(rows[-1]["date"], "Nov 27 2026 to Nov 29 2026")

    def test_duplicate_normalization_and_conflict(self):
        before = plan(self.history, self.feed, PLAYER)["new_records"]
        self.event["name"] = "HNDRD Bay Badminton Championships ’26"
        self.match["event"] = "Mixed Doubles (XD D)"
        self.match["side_a"][0] = "  VURIKITI, Práshant "
        self.match["side_b"].reverse()
        report = plan(self.history + before, self.feed, PLAYER)
        self.assertEqual(report["new_records"], [])
        self.assertEqual(report["skipped"]["duplicate"], 11)
        self.match["games"][0] = [15, 12]
        report = plan(self.history + before, self.feed, PLAYER)
        self.assertIn("conflicting result", report["errors"][0])
        self.assertEqual(report["new_records"], [])

    def test_generic_main_draw_matches_a_single_detailed_stage(self):
        self.event["matches"] = [self.match]
        row, = plan(self.history, self.feed, PLAYER)["new_records"]
        row["round"] = "Round of 32"
        report = plan(self.history + [row], self.feed, PLAYER)
        self.assertEqual(report["skipped"], {"duplicate": 1})
        ambiguous = {**row, "round": "Round of 16"}
        report = plan(self.history + [row, ambiguous], self.feed, PLAYER)
        self.assertIn("ambiguous match", report["errors"][0])
        self.match["round"] = "Consolation round of 32"
        self.assertEqual(len(plan(self.history + [row], self.feed, PLAYER)["new_records"]), 1)

    def test_unknown_round_can_identify_a_duplicate_but_cannot_create_a_record(self):
        self.event["matches"] = [self.match]
        self.match["round"] = "Quarter final"
        row, = plan(self.history, self.feed, PLAYER)["new_records"]
        self.match["round"] = "Unknown round"
        report = plan(self.history, self.feed, PLAYER)
        self.assertEqual(report["new_records"], [])
        self.assertIn("round unavailable", report["errors"][0])
        self.assertEqual(report["unresolved_rounds"][0]["score"], row["score"])
        self.assertEqual(plan(self.history + [row], self.feed, PLAYER)["skipped"], {"duplicate": 1})
        self.match["games"][0] = [15, 12]
        self.assertIn("conflicting result", plan(self.history + [row], self.feed, PLAYER)["errors"][0])

    def test_same_score_for_a_different_known_stage_requires_review(self):
        self.event["matches"] = [self.match]
        self.match["round"] = "Quarter final"
        row, = plan(self.history, self.feed, PLAYER)["new_records"]
        self.match["round"] = "Semi final"
        report = plan(self.history + [row], self.feed, PLAYER)
        self.assertEqual(report["new_records"], [])
        self.assertIn("different historical round", report["errors"][0])

    def test_consolation_walkover_and_skips(self):
        self.match.update(round="Cons. QF", status="walkover", games=[])
        self.event["matches"] = [
            self.match, {"status": "incomplete"}, {"status": "scheduled"},
            {"status": "retired"}, {"status": "bye"},
        ]
        self.feed["tournaments"].append({"status": "cancelled"})
        report = plan(self.history, self.feed, PLAYER)
        self.assertEqual(report["errors"], [])
        row, = report["new_records"]
        self.assertEqual((row["round"], row["score"], row["result"]),
                         ("Consolation quarter final", "Walkover", "Win"))
        self.assertEqual(sum(report["skipped"].values()), 5)

    def test_matching_requires_full_name_or_explicit_alias(self):
        self.event["matches"] = [self.match]
        self.match["side_a"][0] = "P Vurikiti"
        self.assertEqual(plan(self.history, self.feed, PLAYER)["skipped"], {"other player": 1})
        self.assertEqual(len(plan(self.history, self.feed, PLAYER, ["P Vurikiti"])["new_records"]), 1)
        self.match["side_b"][0] = PLAYER
        self.assertTrue(plan(self.history, self.feed, PLAYER, ["P Vurikiti"])["errors"])

    def test_scoring(self):
        self.assertEqual(score_label([[30, 29], [24, 22]], 0, 1, 21, 2), "29-30, 22-24")
        self.assertEqual(score_label([[21, 20]], 0, 0, 15, 1), "21-20")
        for invalid in (
            [[21, 20], [21, 15]], [[22, 15], [21, 19]], [[21, 19]],
            [[21, 0], [21, 0], [0, 21]], [[0, 21], [0, 21]],
            [[True, 21], [21, 12]], [[15, -1], [15, 4]],
        ):
            with self.subTest(games=invalid), self.assertRaises(ValueError):
                score_label(invalid, 0, 0, 21, 2)

    def test_cli_preview_apply_rerun_and_preservation(self):
        original = DATASET.read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory) / "history.json"
            dataset.write_bytes(original)
            command = [sys.executable, str(ROOT / "sync_results.py"), str(FIXTURE),
                       "--dataset", str(dataset)]
            preview = subprocess.run(command, check=True, capture_output=True)
            self.assertEqual(dataset.read_bytes(), original)
            expected = json.loads(preview.stdout)["new_records"]
            subprocess.run(command + ["--apply"], check=True, capture_output=True)
            updated = dataset.read_bytes()
            self.assertEqual(json.loads(updated), self.history + expected)
            again = subprocess.run(command + ["--apply"], check=True, capture_output=True)
            self.assertEqual(json.loads(again.stdout)["new_records"], [])
            self.assertEqual(dataset.read_bytes(), updated)

    def test_concurrent_applies_do_not_duplicate_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory) / "history.json"
            dataset.write_bytes(DATASET.read_bytes())
            command = [sys.executable, str(ROOT / "sync_results.py"), str(FIXTURE),
                       "--dataset", str(dataset), "--apply"]
            with subprocess.Popen(command, stdout=subprocess.PIPE) as first:
                second = subprocess.run(command, check=True, capture_output=True, timeout=10)
                stdout, _ = first.communicate(timeout=10)
            self.assertEqual(first.returncode, 0)
            counts = sorted(len(json.loads(out)["new_records"]) for out in (stdout, second.stdout))
            self.assertEqual(counts, [0, 11])
            self.assertEqual(len(json.loads(dataset.read_text())), len(self.history) + 11)

    def test_existing_legacy_aliases(self):
        first = self.history[0]
        self.event.update(name="2026 HNDRD Aggie Open", start_date="2026-11-15",
                          end_date="2026-11-15", matches=[self.match])
        self.match.update(event="D Men Doubles", side_a=[PLAYER, "VISH RAMESH"],
                          side_b=list(reversed(first["opponents"].split(" & "))),
                          round="main draw", games=[[21, 17], [21, 11]], points_to_win=21)
        report = plan(self.history, self.feed, PLAYER)
        self.assertEqual(report["skipped"], {"duplicate": 1})

    def test_invalid_batch_never_writes(self):
        invalid = copy.deepcopy(self.feed)
        invalid["tournaments"][0]["matches"][1]["games"] = [[4, 4]]
        with tempfile.TemporaryDirectory() as directory:
            feed = Path(directory) / "feed.json"
            feed.write_text(json.dumps(invalid))
            dataset = Path(directory) / "history.json"
            original = DATASET.read_bytes()
            dataset.write_bytes(original)
            run = subprocess.run([sys.executable, str(ROOT / "sync_results.py"), str(feed),
                                  "--dataset", str(dataset), "--apply"], capture_output=True)
            self.assertEqual(run.returncode, 1)
            self.assertTrue(json.loads(run.stdout)["new_records"])
            self.assertEqual(dataset.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
