"""Generate writing.html from data/writing.yaml using Jinja2 templates."""
import json
import pathlib
from model import load_articles, load_taxonomy, load_work_sections
from page import render_template, AUTHOR, SUBSTACK_RSS

ROOT = pathlib.Path(__file__).resolve().parent.parent

vocab = load_taxonomy()
articles = load_articles(vocab)
sections = load_work_sections(vocab)
years = sorted({a.date[:4] for a in articles}, reverse=True)

work_labels = {item.id: item.short_title for sec in sections for item in sec.items}
concepts = vocab.source.concepts


def primary_topic_for(article):
    for cid in article.tags:
        if concepts[cid].facet == "discipline":
            return cid
    return article.tags[0]


article_topics = {a.id: primary_topic_for(a) for a in articles}
topic_counts = {}
for tid in article_topics.values():
    topic_counts[tid] = topic_counts.get(tid, 0) + 1

topics = [
    {
        "id": cid,
        "label": concepts[cid].label,
        "note": concepts[cid].scope_note or "",
        "count": topic_counts[cid],
    }
    for cid in concepts
    if cid in topic_counts
]

writing_meta = {
    "years": years,
    "topics": topics,
    "works": work_labels,
    "total": len(articles),
}

subnav_html = "\n".join(f'  <a href="#y{y}">{y}</a>' for y in years)
extra_head = f'\n<link rel="alternate" type="application/rss+xml" title="{AUTHOR} &mdash; Substack Feed" href="{SUBSTACK_RSS}">'

doc = render_template(
    template_name="writing.html",
    title=f"{AUTHOR} — Writing",
    here_page="writing",
    generator_name="build_writing.py",
    source_yaml="writing.yaml",
    subnav_html=subnav_html,
    extra_head=extra_head,
    articles=articles,
    years=years,
    topics=topics,
    article_topics=article_topics,
    work_labels=work_labels,
    writing_meta_json=json.dumps(writing_meta, ensure_ascii=False),
)

(ROOT / "writing.html").write_text(doc, encoding="utf-8")
print(f"writing.html: {len(articles)} pieces, {years[-1]}-{years[0]}, {len(topics)} topics")
