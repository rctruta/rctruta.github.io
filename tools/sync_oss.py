"""Sync upstream OSS issues/PRs and `portfolio`-tagged repos from GitHub into data/work.yaml.

Queries GitHub's public REST/Search API for:
1. Live state updates on every entry already tracked in `upstream_issues`.
2. Newly opened external pull requests authored by the GitHub user in config.yaml.
3. Public, non-fork, non-archived repositories owned by the user carrying the
   `portfolio` topic that are not yet linked in `data/work.yaml`.

Derives organization display names and taxonomy tags dynamically from GitHub
repository metadata and PR changed files matched against `data/TAGS.yaml` —
no hardcoded repository tables.

Preserves all existing prose, comments, indentation, and curated fields untouched.
"""
import argparse
import base64
import http.client
from http.client import HTTPSConnection
import json
import os
import pathlib
import re
import sys
import time
import urllib.error
import urllib.parse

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


ALLOWED_API_HOSTS = frozenset({"api.github.com"})
TRANSIENT_HTTP_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_DELAY_SECONDS = 30.0


def _retry_delay_seconds(attempt, base_delay, retry_after_header=None):
    if retry_after_header:
        try:
            parsed = float(str(retry_after_header).strip())
            if parsed >= 0:
                return min(parsed, MAX_RETRY_DELAY_SECONDS)
        except ValueError:
            pass
    return min(float(base_delay) * (2**attempt), MAX_RETRY_DELAY_SECONDS)


def github_get(url, token=None, max_attempts=4, base_delay=1.0, sleep_fn=time.sleep):
    parsed = urllib.parse.urlsplit(str(url))
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in ALLOWED_API_HOSTS:
        raise ValueError(f"Only https://api.github.com URLs are permitted, got {url!r}")
    req_path = parsed.path or "/"
    if parsed.query:
        req_path = f"{req_path}?{parsed.query}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "portfolio-oss-sync",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        conn = HTTPSConnection(host, port=parsed.port or 443, timeout=20)
        try:
            conn.request("GET", req_path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            if resp.status in TRANSIENT_HTTP_STATUS and attempt < attempts - 1:
                delay = _retry_delay_seconds(
                    attempt, base_delay, resp.getheader("Retry-After")
                )
                sleep_fn(delay)
                continue
            if resp.status >= 400:
                raise urllib.error.HTTPError(
                    str(url), resp.status, resp.reason, resp.headers, None
                )
            if resp.status >= 300:
                raise urllib.error.URLError(
                    f"Unexpected redirect HTTP {resp.status} from {host}"
                )
            return json.loads(body.decode("utf-8"))
        except urllib.error.URLError:
            raise
        except (http.client.HTTPException, OSError, TimeoutError) as exc:
            if attempt < attempts - 1:
                sleep_fn(_retry_delay_seconds(attempt, base_delay))
                continue
            raise urllib.error.URLError(str(exc)) from exc
        finally:
            conn.close()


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


PORTFOLIO_TOPIC = "portfolio"

SECTION_TOPIC_MAP = {
    "ai-security": "memory-security",
    "memory-security": "memory-security",
    "security": "memory-security",
    "ai-evaluation": "agent-evaluation",
    "agent-evaluation": "agent-evaluation",
    "benchmarking": "benchmarking",
    "data-engineering": "data-engineering",
}

SECTION_DEFAULT_TAG = {
    "memory-security": "ai-security",
    "agent-evaluation": "ai-evaluation",
    "benchmarking": "benchmarking",
    "data-engineering": "data-modeling",
}


def normalize_github_repo_url(url):
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    if parsed.hostname not in {"github.com", "www.github.com"}:
        return None
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 2:
        return None
    repo_name = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    return f"{parts[0].lower()}/{repo_name.lower()}"


def fetch_owned_repos(author, fetcher):
    url = f"{API_BASE}/users/{author}/repos?type=owner&sort=updated&per_page=100"
    return fetcher(url) or []


def resolve_section_id(topics, valid_section_ids):
    for topic in topics:
        target = SECTION_TOPIC_MAP.get(topic.lower())
        if target and target in valid_section_ids:
            return target
    if "data-engineering" in valid_section_ids:
        return "data-engineering"
    return next(iter(valid_section_ids))


def extract_readme_summary(markdown_text):
    """Return the first prose paragraph from a README, skipping headings and badges."""
    paragraph = []
    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if not line:
            if paragraph:
                break
            continue
        if (
            line.startswith(("#", "[![", "![", "<", "---", "===", "```"))
            and not paragraph
        ):
            continue
        paragraph.append(line)
    return " ".join(paragraph).strip()


def fetch_readme_summary(full_name, fetcher):
    """Best-effort fallback to the first prose paragraph of a repo's README."""
    try:
        data = fetcher(f"{API_BASE}/repos/{full_name}/readme")
    except Exception:
        return ""
    if not isinstance(data, dict) or not data.get("content"):
        return ""
    try:
        decoded = base64.b64decode(data["content"]).decode("utf-8", errors="ignore")
    except Exception:
        return ""
    return extract_readme_summary(decoded)


def discover_portfolio_repos(full_doc, existing_ids, author, taxonomy_lookup, fetcher):
    """Return (additions_by_section, changes_summary) for new `portfolio`-tagged repos."""
    linked_repos = set()
    for section in full_doc["sections"]:
        for item in section["items"]:
            for link in item.get("links", []):
                norm_repo = normalize_github_repo_url(link.get("url"))
                if norm_repo:
                    linked_repos.add(norm_repo)

    valid_section_ids = [s["id"] for s in full_doc["sections"]]
    used_ids = set(existing_ids)
    additions = {}
    changes = []

    for repo in fetch_owned_repos(author, fetcher):
        if repo.get("fork") or repo.get("archived") or repo.get("private"):
            continue
        topics = [t.lower() for t in (repo.get("topics") or [])]
        if PORTFOLIO_TOPIC not in topics:
            continue

        full_name = repo.get("full_name", "")
        if not full_name or full_name.lower() in linked_repos:
            continue

        name = repo["name"]
        desc = (repo.get("description") or "").strip() or fetch_readme_summary(full_name, fetcher)
        section_id = resolve_section_id(topics, valid_section_ids)

        candidates = [name, *re.split(r"[-_./]+", name)]
        if repo.get("language"):
            candidates.append(repo["language"])
        candidates.extend(t for t in topics if t != PORTFOLIO_TOPIC)

        tags = []
        for raw in candidates:
            if not raw:
                continue
            cid = taxonomy_lookup.get(norm(raw))
            if cid and cid not in tags:
                tags.append(cid)
        if not tags:
            fallback = SECTION_DEFAULT_TAG.get(section_id, "data-quality")
            tags = [fallback]

        base_id = slugify(name)
        entry_id = base_id
        suffix = 2
        while entry_id in used_ids:
            entry_id = f"{base_id}-{suffix}"
            suffix += 1
        used_ids.add(entry_id)
        linked_repos.add(full_name.lower())

        links = [{"text": name, "url": repo["html_url"]}]
        homepage = (repo.get("homepage") or "").strip()
        if homepage.startswith(("http://", "https://")) and homepage.rstrip("/") != repo["html_url"].rstrip("/"):
            links.append({"text": "Live Demo", "url": homepage})

        entry = {
            "id": entry_id,
            "title": f"{name} — {desc}" if desc else name,
            "short_title": name,
            "activity": "built",
            "tags": tags,
            "description": desc or f"Public repository for {name}.",
            "links": links,
        }
        additions.setdefault(section_id, []).append(entry)
        changes.append(
            f"added portfolio repo {full_name} -> section={section_id!r}, tags={tags}"
        )

    return additions, changes


def format_project_entry(entry):
    lines = [
        f"      - id: {entry['id']}",
        f"        title: {json.dumps(entry['title'], ensure_ascii=False)}",
        f"        short_title: {json.dumps(entry['short_title'], ensure_ascii=False)}",
        f"        activity: {entry['activity']}",
        f"        tags: [{', '.join(entry['tags'])}]",
        "        description: |",
    ]
    for desc_line in entry["description"].splitlines():
        lines.append(f"          {desc_line}" if desc_line.strip() else "")
    lines.append("        links:")
    for link in entry["links"]:
        lines.append(f"          - text: {json.dumps(link['text'], ensure_ascii=False)}")
        lines.append(f"            url: {json.dumps(link['url'], ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


def insert_projects_into_head(head, additions_by_section):
    """Insert formatted project blocks at the top of their section's `items:` list."""
    updated = head
    for section_id, entries in additions_by_section.items():
        pattern = re.compile(
            rf"(^  - id: {re.escape(section_id)}\n(?:    .+\n)*?    items:\n)",
            re.MULTILINE,
        )
        match = pattern.search(updated)
        if not match:
            raise ValueError(f"Could not locate items: block for section {section_id!r}")
        block = "".join(format_project_entry(e) for e in entries)
        updated = updated[: match.end()] + block + updated[match.end() :]
    return updated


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
    for issue in existing_issues:
        existing_ids.add(issue["id"])

    active_fetcher = fetcher or (lambda url: github_get(url, token=token))
    taxonomy = taxonomy_document()
    taxonomy_lookup = build_taxonomy_lookup(taxonomy)

    repo_additions, repo_changes = discover_portfolio_repos(
        full_doc, existing_ids, resolved_author, taxonomy_lookup, active_fetcher
    )
    for entries in repo_additions.values():
        for entry in entries:
            existing_ids.add(entry["id"])

    updated_issues, issue_changes = sync_entries(
        existing_issues, existing_ids, resolved_author, active_fetcher, taxonomy=taxonomy
    )

    changes = repo_changes + issue_changes
    if not changes:
        return changes

    new_head = insert_projects_into_head(head, repo_additions) if repo_additions else head
    new_tail = format_upstream_issues(updated_issues) if issue_changes else tail
    new_text = new_head + new_tail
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
