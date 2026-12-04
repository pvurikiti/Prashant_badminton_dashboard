import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from sync_review import BRANCH, git, review, verify_publish_target

ROOT = Path(__file__).resolve().parents[1]


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.dataset = self.root / "badminton_data.json"
        shutil.copyfile(ROOT / self.dataset.name, self.dataset)
        self.before = self.dataset.read_bytes()
        self.args = argparse.Namespace(dataset=self.dataset, player="Prashant Vurikiti", alias=[])
        self.feed = json.loads((ROOT / "tests/fixtures/2026_hndrd_bay.json").read_text(encoding="utf-8"))

    def run_review(self, answer):
        with redirect_stdout(io.StringIO()), patch("builtins.input", side_effect=answer):
            return review(self.feed, self.args)

    def test_default_exit_and_local_apply(self):
        self.assertEqual(self.run_review(lambda _: ""), 0)
        self.assertEqual(self.dataset.read_bytes(), self.before)
        self.assertEqual(self.run_review(lambda _: "a"), 0)
        rows = json.loads(self.dataset.read_bytes())
        self.assertEqual(rows[:266], json.loads(self.before))
        self.assertEqual(len(rows), 277)

    def test_stale_review_never_overwrites_dataset(self):
        def concurrent_update(_):
            self.dataset.write_bytes(self.before + b"\n")
            return "a"

        with self.assertRaisesRegex(ValueError, "changed after preview"):
            self.run_review(concurrent_update)
        self.assertEqual(self.dataset.read_bytes(), self.before + b"\n")

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_publish_refuses_main_and_pushes_only_approved_dataset(self):
        git(self.root, "init", "-b", "main")
        git(self.root, "config", "user.name", "Fixture User")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "add", self.dataset.name)
        git(self.root, "commit", "-m", "Baseline")
        with self.assertRaisesRegex(ValueError, "Switch to"):
            self.run_review(lambda _: "p")
        self.assertEqual(self.dataset.read_bytes(), self.before)
        git(self.root, "switch", "-c", BRANCH)
        remote = self.root / "test-remote.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        git(self.root, "remote", "add", "origin", str(remote))
        with self.assertRaisesRegex(ValueError, "single push URL"):
            verify_publish_target(self.dataset)
        with patch("sync_review.ORIGINS", {str(remote).removesuffix(".git")}):
            (self.root / "unrelated.txt").write_text("untouched", encoding="utf-8")
            self.assertEqual(self.run_review(lambda _: "p"), 0)
        self.assertEqual(git(self.root, "show", "--pretty=format:", "--name-only", "HEAD"), self.dataset.name)
        self.assertEqual(git(remote, "rev-parse", BRANCH), git(self.root, "rev-parse", "HEAD"))
        self.assertEqual(len(json.loads(git(self.root, "show", f"main:{self.dataset.name}"))), 266)
