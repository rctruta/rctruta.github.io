"""Generate index.html from data/home.yaml, config.yaml, work.yaml, writing.yaml, and teaching.yaml."""
import html
import json
import pathlib
from urllib.parse import urlparse
from build_studies import load_and_validate_study_specs
from config_loader import load_config
from model import (
    count_testimonials,
    load_articles,
    load_home,
    load_taxonomy,
    load_upstream_issues,
    load_work_sections,
)
from page import render_template, AUTHOR, SITE_URL, SITE_IMAGE
from bio import as_html as bio_as_html

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONFIG = load_config()
A = CONFIG["site"]["author"]
INLINE_CHILD_LIMIT = 4

ICONS = {
    "linkedin": ("LinkedIn", "fill",
                 "M20.45 20.45h-3.56v-5.57c0-1.33-.02-3.04-1.85-3.04-1.85 0-2.13 1.45-2.13 2.94v5.67H9.35V9h3.41v1.56h.05a3.74 3.74 0 0 1 3.37-1.85c3.6 0 4.27 2.37 4.27 5.46v6.28zM5.34 7.43a2.07 2.07 0 1 1 0-4.14 2.07 2.07 0 0 1 0 4.14zm1.78 13.02H3.55V9h3.57v11.45zM22.22 0H1.77C.79 0 0 .77 0 1.72v20.56C0 23.23.79 24 1.77 24h20.45c.98 0 1.78-.77 1.78-1.72V1.72C24 .77 23.2 0 22.22 0z"),
    "github": ("GitHub", "fill",
               "M12 .3a12 12 0 0 0-3.79 23.4c.6.11.82-.26.82-.58l-.01-2.04c-3.34.73-4.04-1.61-4.04-1.61-.55-1.39-1.34-1.76-1.34-1.76-1.09-.75.08-.73.08-.73 1.2.08 1.84 1.24 1.84 1.24 1.07 1.83 2.81 1.3 3.5.99.11-.78.42-1.31.76-1.61-2.67-.3-5.47-1.33-5.47-5.93 0-1.31.47-2.38 1.24-3.22-.13-.3-.54-1.52.11-3.18 0 0 1.01-.32 3.3 1.23a11.5 11.5 0 0 1 6.01 0c2.29-1.55 3.3-1.23 3.3-1.23.65 1.66.24 2.88.12 3.18.77.84 1.23 1.91 1.23 3.22 0 4.61-2.8 5.62-5.48 5.92.43.37.81 1.1.81 2.22l-.01 3.29c0 .32.21.7.82.58A12 12 0 0 0 12 .3"),
    "substack": ("Substack", "fill",
                 "M22.539 8.242H1.46V5.406h21.08v2.836zM1.46 10.812V24L12 18.11 22.54 24V10.812H1.46zM22.54 0H1.46v2.836h21.08V0z"),
}
MAIL_ICON = '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-10 7L2 7"/>'
CAL_ICON = '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>'

vocab = load_taxonomy()
home = load_home()
sections = load_work_sections(vocab)
articles = load_articles(vocab)
upstream_issues = load_upstream_issues()


def _primary_repo_url(item) -> str | None:
    for lnk in item.links or []:
        parsed = urlparse(lnk.url)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != "github.com":
            continue
        parts = [seg for seg in parsed.path.split("/") if seg]
        if len(parts) == 2:
            return lnk.url
    return None


def _live_demo_url(item) -> str | None:
    for lnk in item.links or []:
        if (lnk.text or "").strip().lower() == "live demo":
            parsed = urlparse(lnk.url)
            if parsed.scheme == "https" and parsed.hostname:
                return lnk.url
    return None


def _build_case_study_cards(sections, articles, featured_ids=None, study_meta_by_work_id=None):
    articles_by_work = {}
    for art in articles:
        for wid in art.work_ids or []:
            articles_by_work.setdefault(wid, []).append(art)

    study_map = study_meta_by_work_id or {}
    children_by_parent = {}
    top_by_id = {}
    default_order = []
    for sec in sections:
        for item in sec.items:
            study_info = study_map.get(item.id)
            study_url = study_info["url"] if study_info else None
            study_kind = study_info["kind"] if study_info else None
            if item.parent_id:
                children_by_parent.setdefault(item.parent_id, []).append(
                    {
                        "item": item,
                        "section": sec,
                        "articles": articles_by_work.get(item.id, []),
                        "study_url": study_url,
                        "study_kind": study_kind,
                        "primary_url": study_url or f"work.html#{item.id}",
                    }
                )
            elif item.case_study is not None:
                entry = {
                    "item": item,
                    "section": sec,
                    "repo_url": _primary_repo_url(item),
                    "demo_url": _live_demo_url(item),
                    "articles": articles_by_work.get(item.id, []),
                    "study_url": study_url,
                    "study_kind": study_kind,
                }
                top_by_id[item.id] = entry
                default_order.append(entry)

    if featured_ids:
        top_cards = [top_by_id[wid] for wid in featured_ids if wid in top_by_id]
    else:
        default_order.sort(
            key=lambda c: (
                c["item"].case_study.order is None,
                c["item"].case_study.order if c["item"].case_study.order is not None else 999,
            )
        )
        top_cards = default_order

    for idx, card in enumerate(top_cards, start=1):
        pid = card["item"].id
        kids = children_by_parent.get(pid, [])
        if any(ch["item"].case_study and ch["item"].case_study.order is not None for ch in kids):
            kids.sort(
                key=lambda ch: (
                    ch["item"].case_study is None or ch["item"].case_study.order is None,
                    ch["item"].case_study.order if (ch["item"].case_study and ch["item"].case_study.order is not None) else 999,
                )
            )
        card["index_label"] = f"{idx:02d}"
        card["children"] = kids[:INLINE_CHILD_LIMIT]
        card["total_children"] = len(kids)
        card["has_interactive_studies"] = any(ch.get("study_url") for ch in kids)
        card["is_lead"] = bool(kids)
    return top_cards


def _github_kind(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != "github.com":
        return ""
    parts = [seg for seg in parsed.path.split("/") if seg]
    return parts[2] if len(parts) >= 4 else ""


def _build_upstream_summary(upstream_issues):
    merged_prs = [
        iss for iss in upstream_issues
        if iss.state == "merged" and (_github_kind(iss.url) == "pull" or bool(iss.pr_url))
    ]
    open_prs = [
        iss for iss in upstream_issues
        if iss.state == "open" and (_github_kind(iss.url) == "pull" or bool(iss.pr_url))
    ]
    issues_only = [
        iss for iss in upstream_issues
        if _github_kind(iss.url) == "issues" and not (iss.state == "merged" and iss.pr_url)
    ]
    repos = list(dict.fromkeys(iss.repo for iss in upstream_issues))
    return {
        "total": len(upstream_issues),
        "merged_prs": merged_prs,
        "merged_count": len(merged_prs),
        "open_pr_count": len(open_prs),
        "issue_count": len(issues_only),
        "repos": repos,
    }


def recognitions(sections):
    out = []
    for section in sections:
        for item in section.items:
            for r in getattr(item, "recognition", []) or []:
                out.append({"r": r, "item": item, "section": section})
    return sorted(out, key=lambda e: e["r"].date, reverse=True)


def address(key: str) -> str:
    url = (A.get(key) or "").strip()
    if not url:
        raise KeyError(f"site.author.{key} is missing from config.yaml but index.html links to it")
    return url


social = []
for key, (label, _, path) in ICONS.items():
    social.append(
        f'    <a href="{address(key)}" target="_blank" rel="noopener" aria-label="{label}" title="{label}">\n'
        f'      <svg viewBox="0 0 24 24" width="22" height="22" fill="currentColor"><path d="{path}"/></svg></a>'
    )
social.append(
    '    <a href="contact.html#form" aria-label="Send a message" title="Send a message">\n'
    f'      <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2">{MAIL_ICON}</svg></a>'
)
social.append(
    f'    <a href="{address("calendly")}" target="_blank" rel="noopener" aria-label="Book a call" title="Book a 30-minute call">\n'
    f'      <svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2">{CAL_ICON}</svg></a>'
)
social_html = "\n".join(social)

study_meta_by_work_id = {
    spec["work_id"]: {
        "url": f"studies/{spec['slug']}/index.html",
        "kind": spec.get("kind", "study"),
    }
    for spec in load_and_validate_study_specs()
}
case_cards = _build_case_study_cards(
    sections,
    articles,
    featured_ids=home.featured_work,
    study_meta_by_work_id=study_meta_by_work_id,
)
upstream_summary = _build_upstream_summary(upstream_issues)

base_url = SITE_URL.rstrip("/")
structured_works = []
for card in case_cards:
    item = card["item"]
    entry = {
        "@type": "SoftwareSourceCode" if card["repo_url"] else "CreativeWork",
        "name": item.short_title,
        "headline": item.title,
        "description": item.case_study.outcome,
        "url": f"{base_url}/work.html#{item.id}",
    }
    if card["repo_url"]:
        entry["codeRepository"] = card["repo_url"]
    structured_works.append(entry)

structured_data = {
    "@context": "https://schema.org",
    "@graph": [
        {
            "@type": "Person",
            "@id": f"{base_url}/#person",
            "name": AUTHOR,
            "url": f"{base_url}/",
            "image": SITE_IMAGE,
            "sameAs": [address("linkedin"), address("github"), address("substack"), address("orcid")],
            "jobTitle": home.job_title,
            "knowsAbout": [s.title for s in sections],
        },
        {
            "@type": "ItemList",
            "name": f"Selected Engineering Case Studies — {AUTHOR}",
            "itemListElement": [
                {"@type": "ListItem", "position": idx, "item": work}
                for idx, work in enumerate(structured_works, start=1)
            ],
        },
    ],
}

extra_head = (
    f'\n<meta name="google-site-verification" content="{html.escape(home.google_site_verification)}">'
    f'\n<script type="application/ld+json">\n{json.dumps(structured_data, indent=2)}\n</script>'
)

doc = render_template(
    template_name="index.html",
    title=AUTHOR,
    here_page="index",
    description=home.description,
    generator_name="build_index.py",
    source_yaml="home.yaml",
    extra_head=extra_head,
    home=home,
    bio_html=bio_as_html(home.bio),
    social_html=social_html,
    testimonial_count=count_testimonials(),
    recognitions=recognitions(sections),
    case_cards=case_cards,
    upstream_summary=upstream_summary,
)

(ROOT / "index.html").write_text(doc, encoding="utf-8")
print(
    f"index.html: {len(case_cards)} case study card(s), "
    f"{sum(c['total_children'] for c in case_cards)} nested study card(s), "
    f"{upstream_summary['merged_count']} merged upstream PR(s), "
    f"{count_testimonials()} testimonials."
)
