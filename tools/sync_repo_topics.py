"""Check or sync GitHub repository topics from data/work.yaml (one-way SSOT).

Reads every repository owned by `site.author.github` (in config.yaml) linked in
`data/work.yaml` and ensures its GitHub topics include `"portfolio"` plus every
taxonomy tag assigned in `data/work.yaml` — while removing stale taxonomy tags
no longer assigned to that project and preserving non-taxonomy GitHub discovery
topics (up to GitHub's 20-topic limit).

Usage:
  .venv/bin/python tools/sync_repo_topics.py --check
  .venv/bin/python tools/sync_repo_topics.py --apply
"""
import argparse
import json
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from contracts import content_document, taxonomy_document  # noqa: E402
from sync_oss import PORTFOLIO_TOPIC, default_author_from_config, normalize_github_repo_url  # noqa: E402

MAX_GITHUB_TOPICS = 20


def collect_expected_topics(work_doc, owner):
    """Map `{owner/repo: set(required_topics)}` from data/work.yaml."""
    owner_prefix = f"{owner.lower()}/"
    expected = {}
    for section in work_doc["sections"]:
        for item in section["items"]:
            for link in item.get("links", []):
                norm_repo = normalize_github_repo_url(link.get("url"))
                if norm_repo and norm_repo.startswith(owner_prefix):
                    bucket = expected.setdefault(norm_repo, {PORTFOLIO_TOPIC})
                    bucket.update(item["tags"])
    return expected


def compute_topic_plan(required, live, taxonomy_ids):
    """Compute desired topic set and drift details without mutating anything.

    Policy:
    - All `required` topics (`portfolio` + `work.yaml` tags) must be present.
    - Any topic in `taxonomy_ids` that is NOT in `required` is treated as stale
      and removed so GitHub stays aligned with `work.yaml`.
    - Non-taxonomy GitHub discovery topics (e.g. `static-analysis`) are preserved.
    """
    required_set = {t.lower() for t in required}
    live_set = {t.lower() for t in live}
    taxonomy_set = {t.lower() for t in taxonomy_ids}

    missing = sorted(required_set - live_set)
    stale_taxonomy = sorted((live_set & taxonomy_set) - required_set)
    preserved_extra = sorted(live_set - taxonomy_set - required_set)
    desired = sorted(required_set | set(preserved_extra))
    return {
        "missing": missing,
        "stale_taxonomy": stale_taxonomy,
        "preserved_extra": preserved_extra,
        "desired": desired,
        "in_sync": not missing and not stale_taxonomy,
        "too_many": len(desired) > MAX_GITHUB_TOPICS,
    }


def gh_fetch_topics(full_name):
    out = subprocess.check_output(  # noqa: S603 (trusted gh CLI, list args)
        ["gh", "api", f"repos/{full_name}/topics", "--jq", ".names"],  # noqa: S607
        text=True,
    )
    return json.loads(out)


def gh_put_topics(full_name, topics):
    payload = json.dumps({"names": list(topics)})
    cmd = [
        "gh",
        "api",
        "-X",
        "PUT",
        f"repos/{full_name}/topics",
        "--input",
        "-",
    ]
    subprocess.run(  # noqa: S603 (trusted gh CLI, list args)
        cmd,
        input=payload,
        text=True,
        check=True,
        stdout=subprocess.DEVNULL,
    )


def sync_topics(
    work_doc=None,
    taxonomy=None,
    owner=None,
    apply=False,
    fetcher=gh_fetch_topics,
    updater=gh_put_topics,
):
    resolved_owner = owner or default_author_from_config()
    doc = work_doc or content_document("work")
    tax = taxonomy or taxonomy_document()
    taxonomy_ids = set(tax["concepts"].keys())
    expected = collect_expected_topics(doc, resolved_owner)

    report = []
    for full_name in sorted(expected):
        live = fetcher(full_name)
        plan = compute_topic_plan(expected[full_name], live, taxonomy_ids)
        entry = {"repo": full_name, **plan, "applied": False}
        if apply and not plan["in_sync"] and not plan["too_many"]:
            updater(full_name, plan["desired"])
            entry["applied"] = True
        report.append(entry)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="Audit GitHub repo topics against data/work.yaml (default, read-only)",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Push aligned topic sets from data/work.yaml to GitHub via gh CLI",
    )
    parser.add_argument("--owner", default=None, help="GitHub owner (defaults to config.yaml)")
    args = parser.parse_args()

    try:
        report = sync_topics(owner=args.owner, apply=args.apply)
    except subprocess.CalledProcessError as exc:
        sys.exit(f"gh API command failed (exit {exc.returncode}). Check `gh auth status`.")

    drifted = [r for r in report if not r["in_sync"]]
    over_limit = [r for r in report if r["too_many"]]

    if not drifted:
        print(f"All {len(report)} portfolio repos are aligned with data/work.yaml.")
        return

    for r in drifted:
        status = "UPDATED" if r["applied"] else ("OVER-LIMIT" if r["too_many"] else "DRIFT")
        parts = []
        if r["missing"]:
            parts.append(f"+add {r['missing']}")
        if r["stale_taxonomy"]:
            parts.append(f"-remove {r['stale_taxonomy']}")
        if r["too_many"]:
            parts.append(f"({len(r['desired'])}/{MAX_GITHUB_TOPICS} topics — trim extra topics first)")
        print(f"[{status}] {r['repo']}: {'; '.join(parts)}")

    if over_limit or not args.apply:
        sys.exit(1)


if __name__ == "__main__":
    main()
