"""Sync upstream OSS issues and PRs from GitHub into data/work.yaml.

Queries GitHub's public REST/Search API for:
1. Live state updates on every entry already tracked in `upstream_issues`.
2. Newly opened external pull requests authored by the GitHub user in config.yaml.

Derives organization display names and taxonomy tags dynamically from GitHub
repository metadata (`/repos/{owner}/{repo}`, `/users/{owner}`) matched against
`data/TAGS.yaml` (and existing curated entries in `data/work.yaml`) — no
hardcoded repository tables.

Preserves all human-authored prose, comments, `sections:`, `org`, `tags`,
`resolution`, and `work_id` fields untouched.
"""
import argparse
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from config_loader import load_config  # noqa: E402
from contracts import norm, taxonomy_document  # noqa: E402

WORK_YAML = ROOT / "data" / "work.yaml"
DISCOVERY_SINCE = "2026-04-01"
API_BASE = "https://api.github.com"

KEY_ORDER = (
    "id",
    "org",
    "repo",
    "number",
    "title",
    "url",
    "date",
    "state",
    "closed_date",
    "resolution",
    "tags",
    "pr_number",
    "pr_url",
    "work_id",
)


def default_author_from_config():
    """Extract the GitHub username from config.yaml (site.author.github)."""
    github_url = load_config()["site"]["author"]["github"]
    parts = [p for p in urllib.parse.urlsplit(github_url).path.split("/") if p]
    if not parts:
        raise ValueError(f"Could not extract GitHub username from {github_url!r}")
    return parts[0]


def github_get(url, token=None):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "portfolio-oss-sync",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def iso_date(timestamp):
    if not timestamp:
        return None
    return str(timestamp)[:10]


def repo_from_api_url(repo_url):
    # https://api.github.com/repos/owner/name -> owner/name
    parts = urllib.parse.urlsplit(repo_url).path.strip("/").split("/")
    if len(parts) >= 3 and parts[0] == "repos":
        return f"{parts[1]}/{parts[2]}"
    raise ValueError(f"Unexpected repository_url: {repo_url!r}")


def slugify(text):
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "item"


def build_taxonomy_lookup(taxonomy):
    """Map normalized concept IDs, labels, alternate labels, and search terms to concept IDs."""
    lookup = {}
    for cid, concept in taxonomy["concepts"].items():
        lookup[norm(cid)] = cid
        lookup[norm(concept["label"])] = cid
        for alt in concept.get("alternate_labels", []):
            lookup.setdefault(norm(alt), cid)
        for term in concept.get("search_terms", []):
            lookup.setdefault(norm(term), cid)
    return lookup


EXT_LANGUAGE = {
    ".rs": "rust",
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "javascript",
    ".sql": "sql",
    ".slt": "sql",
}


def resolve_repo_metadata(repo, pr_number, existing_issues, taxonomy_lookup, fetcher, cache):
    """Derive (org, tags) dynamically from GitHub repo/owner metadata and PR changed files."""
    repo_key = repo.lower()
    if repo_key not in cache:
        repo_info = fetcher(f"{API_BASE}/repos/{repo}")
        owner = repo.split("/", 1)[0]
        existing_org = next(
            (item["org"] for item in existing_issues if item["repo"].lower() == repo_key),
            None,
        )
        if existing_org:
            org = existing_org
        else:
            owner_info = fetcher(f"{API_BASE}/users/{owner}")
            org = (owner_info.get("name") or "").strip() or owner
        cache[repo_key] = (org, repo_info)
    else:
        org, repo_info = cache[repo_key]

    # Match repo name + actual languages touched in this PR (not noisy repo-wide topics).
    candidates = []
    if repo_info.get("name"):
        candidates.append(repo_info["name"])
        candidates.extend(re.split(r"[-_./]+", repo_info["name"]))

    pr_files = fetcher(f"{API_BASE}/repos/{repo}/pulls/{pr_number}/files") or []
    file_langs = []
    for f in pr_files:
        ext = pathlib.Path(f.get("filename", "")).suffix.lower()
        lang = EXT_LANGUAGE.get(ext)
        if lang and lang not in file_langs:
            file_langs.append(lang)

    if file_langs:
        candidates.extend(file_langs)
    elif repo_info.get("language"):
        candidates.append(repo_info["language"])

    tags = []
    for raw in candidates:
        if not raw:
            continue
        cid = taxonomy_lookup.get(norm(raw))
        if cid and cid not in tags:
            tags.append(cid)

    if not tags:
        existing_tags = next(
            (list(item["tags"]) for item in existing_issues if item["repo"].lower() == repo_key),
            None,
        )
        tags = existing_tags or ["data-quality"]

    return org, tags


def fetch_pr_state(repo, number, fetcher):
    data = fetcher(f"{API_BASE}/repos/{repo}/pulls/{number}")
    if data.get("merged_at"):
        return "merged", iso_date(data["merged_at"])
    if data.get("state") == "closed":
        return "closed", iso_date(data.get("closed_at"))
    return "open", None


def fetch_issue_state(repo, number, fetcher):
    data = fetcher(f"{API_BASE}/repos/{repo}/issues/{number}")
    if data.get("pull_request"):
        return fetch_pr_state(repo, number, fetcher)
    if data.get("state") == "closed":
        return "closed", iso_date(data.get("closed_at"))
    return "open", None


def search_external_prs(author, since, fetcher):
    query = f"author:{author} is:pr -user:{author} created:>={since}"
    encoded = urllib.parse.quote(query, safe="")
    url = f"{API_BASE}/search/issues?q={encoded}&sort=created&order=desc&per_page=100"
    result = fetcher(url)
    return result.get("items", [])


def sync_entries(
    existing_issues, existing_ids, author, fetcher, taxonomy=None, since=DISCOVERY_SINCE
):
    """Return (updated_list, changes_summary) without mutating inputs."""
    updated = [dict(item) for item in existing_issues]
    changes = []
    taxonomy_lookup = build_taxonomy_lookup(taxonomy or taxonomy_document())
    repo_cache = {}

    # Track every repo#number already covered (either as primary number or linked pr_number).
    tracked_keys = set()
    used_ids = set(existing_ids)
    for item in updated:
        used_ids.add(item["id"])
        tracked_keys.add((item["repo"].lower(), int(item["number"])))
        if item.get("pr_number"):
            tracked_keys.add((item["repo"].lower(), int(item["pr_number"])))

    # 1. Refresh live state of every tracked entry.
    for item in updated:
        repo = item["repo"]
        if item.get("pr_number"):
            new_state, new_closed = fetch_pr_state(repo, item["pr_number"], fetcher)
        else:
            new_state, new_closed = fetch_issue_state(repo, item["number"], fetcher)

        old_state = item["state"]
        old_closed = item.get("closed_date")
        if new_state != old_state or (new_closed and new_closed != old_closed):
            item["state"] = new_state
            if new_closed:
                item["closed_date"] = new_closed
            elif new_state == "open":
                item.pop("closed_date", None)
            changes.append(
                f"updated {repo}#{item['number']}: {old_state} -> {new_state}"
                + (f" ({new_closed})" if new_closed else "")
            )

    # 2. Discover newly opened external PRs.
    for pr in search_external_prs(author, since, fetcher):
        repo = repo_from_api_url(pr["repository_url"])
        number = int(pr["number"])
        if (repo.lower(), number) in tracked_keys:
            continue

        pr_state, closed_date = fetch_pr_state(repo, number, fetcher)
        org, tags = resolve_repo_metadata(
            repo, number, updated, taxonomy_lookup, fetcher, repo_cache
        )
        repo_name = repo.split("/", 1)[1]

        base_id = f"pr-{slugify(repo_name)}-{number}"
        entry_id = base_id
        suffix = 2
        while entry_id in used_ids:
            entry_id = f"{base_id}-{suffix}"
            suffix += 1
        used_ids.add(entry_id)
        tracked_keys.add((repo.lower(), number))

        entry = {
            "id": entry_id,
            "org": org,
            "repo": repo,
            "number": number,
            "title": pr["title"].strip(),
            "url": pr["html_url"],
            "date": iso_date(pr["created_at"]),
            "state": pr_state,
            "tags": list(tags),
        }
        if closed_date:
            entry["closed_date"] = closed_date
        updated.append(entry)
        changes.append(
            f"added {repo}#{number} ({pr_state}, org={org!r}, tags={tags}): {entry['title']}"
        )

    # Sort reverse-chronologically by date, then number descending.
    updated.sort(key=lambda item: (item["date"], int(item["number"])), reverse=True)
    return updated, changes


def _yaml_scalar(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    text = str(value)
    if re.fullmatch(r"[A-Za-z0-9_./:@+-]+", text) and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    if "'" not in text and '"' in text:
        return f"'{text}'"
    return json.dumps(text, ensure_ascii=False)


def format_upstream_issues(issues):
    lines = ["upstream_issues:"]
    for item in issues:
        ordered_keys = [k for k in KEY_ORDER if k in item] + [
            k for k in item if k not in KEY_ORDER
        ]
        for idx, key in enumerate(ordered_keys):
            prefix = "  - " if idx == 0 else "    "
            val = item[key]
            if key == "tags":
                rendered = "[" + ", ".join(val) + "]"
            elif key in {"date", "closed_date", "resolution"}:
                rendered = json.dumps(str(val), ensure_ascii=False)
            elif key == "title":
                rendered = f"'{val}'" if "'" not in str(val) else json.dumps(str(val), ensure_ascii=False)
            elif key in {"id", "org", "repo", "url", "pr_url", "state", "work_id"}:
                rendered = str(val) if key in {"id", "repo", "url", "pr_url", "state", "work_id"} else (
                    str(val) if re.fullmatch(r"[A-Za-z0-9 ._-]+", str(val)) else json.dumps(str(val), ensure_ascii=False)
                )
            else:
                rendered = _yaml_scalar(val)
            lines.append(f"{prefix}{key}: {rendered}")
    return "\n".join(lines) + "\n"


def split_work_yaml(text):
    marker = "\nupstream_issues:\n"
    idx = text.find(marker)
    if idx == -1:
        raise ValueError("data/work.yaml is missing top-level 'upstream_issues:' section")
    head = text[: idx + 1]
    tail = text[idx + 1 :]
    return head, tail


def sync_file(work_path=WORK_YAML, author=None, token=None, dry_run=False, fetcher=None):
    resolved_author = author or default_author_from_config()
    raw = work_path.read_text(encoding="utf-8")
    head, tail = split_work_yaml(raw)
    full_doc = yaml.safe_load(raw)
    existing_ids = {s["id"] for s in full_doc["sections"]}
    for section in full_doc["sections"]:
        for item in section["items"]:
            existing_ids.add(item["id"])
    existing_issues = (yaml.safe_load(tail) or {}).get("upstream_issues", [])

    active_fetcher = fetcher or (lambda url: github_get(url, token=token))
    updated, changes = sync_entries(
        existing_issues, existing_ids, resolved_author, active_fetcher
    )

    if not changes:
        return changes

    new_text = head + format_upstream_issues(updated)
    if not dry_run:
        work_path.write_text(new_text, encoding="utf-8")
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--author",
        default=None,
        help="GitHub username to sync (defaults to site.author.github in config.yaml)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print planned changes without writing")
    args = parser.parse_args()

    token = os.environ.get("GITHUB_TOKEN") or None
    try:
        changes = sync_file(author=args.author, token=token, dry_run=args.dry_run)
    except urllib.error.HTTPError as exc:
        sys.exit(f"GitHub API error {exc.code}: {exc.reason}")
    except urllib.error.URLError as exc:
        sys.exit(f"Network error contacting GitHub API: {exc.reason}")

    if not changes:
        print("sync_oss: no upstream changes.")
        return
    for line in changes:
        print(f"sync_oss: {line}")


if __name__ == "__main__":
    main()
