"""Review and optionally publish a locally retrieved tournament batch."""

from collections import Counter
import json
from pathlib import Path
import subprocess

from sync_results import dataset_lock, plan, replace_dataset

BRANCH = "dev/tournament-results-sync"
REPOSITORY = "pvurikiti/Prashant_badminton_dashboard"
ORIGINS = {
    f"https://github.com/{REPOSITORY}",
    f"git@github.com:{REPOSITORY}",
    f"ssh://git@github.com/{REPOSITORY}",
}


def git(root, *args):
    result = subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True,
        encoding="utf-8", errors="replace",
    )
    return result.stdout.strip()


def verify_publish_target(dataset):
    root = dataset.parent
    if dataset.name != "badminton_data.json" or Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("Publishing requires the dashboard dataset at the repository root.")
    git(root, "ls-files", "--error-unmatch", "--", dataset.name)
    if git(root, "branch", "--show-current") != BRANCH:
        raise ValueError(f"Switch to {BRANCH} before publishing.")
    urls = git(root, "remote", "get-url", "--all", "--push", "origin").splitlines()
    if len(urls) != 1 or urls[0].removesuffix(".git").casefold() not in {url.casefold() for url in ORIGINS}:
        raise ValueError("Origin must have a single push URL for the dashboard's GitHub repository.")
    if git(root, "diff", "--cached", "--name-only"):
        raise ValueError("Finish or unstage existing staged changes before publishing.")


def review(feed, args):
    dataset = args.dataset.resolve()
    before = dataset.read_bytes()
    history = json.loads(before)
    report = plan(history, feed, args.player, args.alias)
    additions = report["new_records"]
    counts = Counter(row["result"] for row in additions)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"New matches: {len(additions)} ({counts['Win']} wins, {counts['Loss']} losses).")
    if report["errors"] or not additions:
        return int(bool(report["errors"]))

    choice = input("[Enter] Exit without changes   [A] Apply locally   [P] Apply, commit and push to the development branch: ").strip().lower()
    if choice not in {"a", "p"}:
        return 0

    with dataset_lock(dataset):
        if dataset.read_bytes() != before:
            raise ValueError("The dataset changed after preview. Run synchronization again.")
        if choice == "p":
            verify_publish_target(dataset)
            if git(dataset.parent, "status", "--porcelain", "--", dataset.name):
                raise ValueError("The dataset already has local changes. Review those before publishing.")
        replace_dataset(dataset, history + additions)
        if choice == "p":
            try:
                git(dataset.parent, "commit", "--only", "-m", "Sync badminton tournament results",
                    "--", dataset.name)
            except subprocess.CalledProcessError as error:
                raise ValueError(f"Saved locally, but Git could not commit the dataset: {error.stderr.strip()}") from error
            try:
                subprocess.run(["git", "-C", str(dataset.parent), "push",
                                "origin", f"HEAD:refs/heads/{BRANCH}"], check=True)
            except subprocess.CalledProcessError as error:
                raise ValueError(
                    f"Saved and committed locally. The push failed ({error.returncode}); "
                    f"inspect Git's output by retrying: git push origin HEAD:refs/heads/{BRANCH}"
                ) from error
            print(f"Published dataset updates to {BRANCH}.")
        else:
            print("Saved the approved matches locally.")
    return 0
