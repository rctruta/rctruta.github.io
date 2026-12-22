"""Generate work.html from data/work.yaml using Jinja2 templates."""
import pathlib
import re
from urllib.parse import urlparse
from model import load_articles, load_taxonomy, load_upstream_issues, load_work_sections
from page import render_template, AUTHOR


def _is_github_url(url: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == "github.com"
        and bool(parsed.path.strip("/"))
    )

ROOT = pathlib.Path(__file__).resolve().parent.parent

def main():
    vocab = load_taxonomy()
    sections = load_work_sections(vocab)
    upstream_issues = load_upstream_issues()
    articles = load_articles(vocab)
    articles_by_work = {}
    for art in articles:
        for wid in art.work_ids or []:
            articles_by_work.setdefault(wid, []).append(art)
    upstream_orgs = []
    seen_orgs = set()
    for issue in upstream_issues:
        if issue.org not in seen_orgs:
            seen_orgs.add(issue.org)
            upstream_orgs.append((issue.org, issue.id))
    work_short_titles = {item.id: item.short_title for sec in sections for item in sec.items}
    published_packages = []
    for sec in sections:
        for item in sec.items:
            if not item.packages:
                continue
            repo_url = next(
                (lnk.url for lnk in (item.links or []) if _is_github_url(lnk.url)),
                f"#{item.id}",
            )
            published_packages.append({"item": item, "repo_url": repo_url})
    published_packages.sort(
        key=lambda entry: (
            entry["item"].package_order is None,
            entry["item"].package_order or 0,
        )
    )
    section_tips = {
        sec.id: re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", sec.summary).strip()
        for sec in sections
    }

    doc = render_template(
        template_name="work.html",
        title=f"{AUTHOR} — Work",
        here_page="work",
        generator_name="build_work.py",
        source_yaml="work.yaml",
        subnav_html=None,
        sections=sections,
        published_packages=published_packages,
        upstream_issues=upstream_issues,
        upstream_orgs=upstream_orgs,
        work_short_titles=work_short_titles,
        articles_by_work=articles_by_work,
        section_tips=section_tips
    )

    (ROOT / "work.html").write_text(doc, encoding="utf-8")
    print(
        f"work.html: {len(sections)} sections across {sum(len(s.items) for s in sections)} projects"
        f" and {len(upstream_issues)} upstream issues generated."
    )


if __name__ == "__main__":
    main()
