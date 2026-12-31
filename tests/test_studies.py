"""Contract, schema, negative-path, and CSV-to-HTML parity tests for interactive empirical studies."""

from collections import Counter
import copy
import csv
import html
from html.parser import HTMLParser
import json
import re
import unittest
from urllib.parse import unquote, urlsplit

from pydantic import ValidationError

from . import ROOT
from build_studies import _interp, _render_csv_table, _safe_under, load_and_validate_study_specs
from config_loader import load_config
from contracts import ContractError, parse_yaml, read_document, schema_validate
from generated.study_schema import PortfolioStudyDocument


class _StudyPageParser(HTMLParser):
    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.ids: list[str] = []
        self.refs: list[str] = []
        self.expand_count = 0
        self._in_data = False
        self._in_scenario = False
        self.data_chunks: list[str] = []
        self.scenario_chunks: list[str] = []
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        attr_map = dict(attrs)
        if attr_map.get("id"):
            self.ids.append(attr_map["id"])
        if tag == "details" and "expand" in (attr_map.get("class") or "").split():
            self.expand_count += 1
        if tag == "script" and attr_map.get("id") == "study-data":
            self._in_data = True
        if tag == "script" and attr_map.get("id") == "scenario-data":
            self._in_scenario = True
        for key in ("href", "src"):
            if attr_map.get(key):
                self.refs.append(attr_map[key])

    def handle_endtag(self, tag: str):
        if tag == "script" and self._in_data:
            self._in_data = False
        if tag == "script" and self._in_scenario:
            self._in_scenario = False

    def handle_data(self, data: str):
        if self._in_data:
            self.data_chunks.append(data)
        if self._in_scenario:
            self.scenario_chunks.append(data)


class TestInteractiveStudies(unittest.TestCase):
    def test_studies_nav_position_hover_order_and_pages(self):
        config = load_config()
        nav = config["navigation"]
        self.assertEqual(nav[0]["id"], "studies", "Studies must lead the site navigation")
        self.assertEqual(nav[0]["href"], "studies.html")
        self.assertTrue(nav[0]["description"].strip())

        specs = load_and_validate_study_specs()
        self.assertGreaterEqual(len(specs), 3)
        # Verify newest-first descending chronological display order
        dates = [s["date"] for s in specs]
        self.assertEqual(dates, sorted(dates, reverse=True))
        # Verify permanent chronological numbers per kind
        by_slug = {s["slug"]: s for s in specs}
        self.assertEqual(by_slug["sqlbenchdag-manual"].get("kind", "study"), "manual")
        self.assertEqual(by_slug["sqlbenchdag-manual"]["number"], 2)
        self.assertEqual(by_slug["contribeross-manual"].get("kind", "study"), "manual")
        self.assertEqual(by_slug["contribeross-manual"]["number"], 1)
        self.assertEqual(by_slug["clickbench-parquet-vs-lance"].get("kind", "study"), "study")
        self.assertEqual(by_slug["clickbench-parquet-vs-lance"]["number"], 4)
        self.assertEqual(by_slug["bluesky-row-group-scaling"].get("kind", "study"), "study")
        self.assertEqual(by_slug["bluesky-row-group-scaling"]["number"], 3)
        self.assertEqual(by_slug["parquet-variant"].get("kind", "study"), "study")
        self.assertEqual(by_slug["parquet-variant"]["number"], 2)
        self.assertEqual(by_slug["quack-protocol"].get("kind", "study"), "study")
        self.assertEqual(by_slug["quack-protocol"]["number"], 1)

        writing_doc = read_document("writing")
        work_ids_with_articles = {wid for art in writing_doc for wid in art.get("work_ids", [])}

        nav_labels = [n["label"] for n in nav]
        spec_by_page = {ROOT / "studies" / s["slug"] / "index.html": s for s in specs}
        pages = [ROOT / "studies.html"] + list(spec_by_page.keys())
        for page_path in pages:
            self.assertTrue(page_path.is_file(), f"Missing generated study page: {page_path}")
            text = page_path.read_text(encoding="utf-8")
            parsed = _StudyPageParser(text)
            dups = [k for k, v in Counter(parsed.ids).items() if v > 1]
            self.assertEqual(dups, [], f"Duplicate IDs in {page_path}: {dups}")

            for label in nav_labels:
                self.assertIn(f">{label}<", text, f"Missing nav item {label!r} in {page_path}")

            if page_path != ROOT / "studies.html":
                spec = spec_by_page[page_path]
                doc_kind = spec.get("kind", "study")
                # OpenGraph, Twitter Card, and canonical metadata for link unfurls
                self.assertIn('<link rel="canonical" href="https://', text)
                self.assertIn('<meta property="og:title"', text)
                self.assertIn('<meta property="og:description"', text)
                self.assertIn('<meta property="og:image" content="https://', text)
                self.assertIn('<meta name="twitter:card" content="summary_large_image">', text)
                # Cache-busted study CSS and JS
                self.assertRegex(text, r'href="\.\./study\.css\?v=[0-9a-f]{8}"')
                self.assertRegex(text, r'src="\.\./study\.js\?v=[0-9a-f]{8}"')
                # Pagefind full-text indexing & search modal mounted on every study page
                self.assertIn('id="main" data-pagefind-body>', text)
                self.assertIn("data-search-open", text)
                self.assertIn('src="../../pagefind/pagefind-ui.js"', text)
                self.assertIn('bundlePath: "../../pagefind/"', text)
                # Embedded explorer & scenario JSON must be deterministically key-sorted across PYTHONHASHSEEDs
                raw_json = "".join(parsed.data_chunks)
                canonical_json = json.dumps(json.loads(raw_json), separators=(",", ":"), sort_keys=True).replace("</", "<\\/")
                self.assertEqual(raw_json, canonical_json, f"Non-deterministic JSON key ordering in {page_path}")
                if parsed.scenario_chunks:
                    raw_sc = "".join(parsed.scenario_chunks)
                    canon_sc = json.dumps(json.loads(raw_sc), separators=(",", ":"), sort_keys=True).replace("</", "<\\/")
                    self.assertEqual(raw_sc, canon_sc, f"Non-deterministic scenario JSON key ordering in {page_path}")
                # No seal pill cluttering the top nav
                nav_block = re.search(r'<nav class="top-nav".*?</nav>', text, re.S)
                self.assertIsNotNone(nav_block)
                self.assertNotIn("seal-pill", nav_block.group(0))
                # Every top-nav link carries its hover tooltip
                nav_unescaped = html.unescape(nav_block.group(0))
                for item in nav:
                    self.assertIn(f'data-tip="{item["description"]}"', nav_unescaped)
                # Three-part framing triad present on every page (respecting custom triad_labels)
                self.assertIn('id="claim-summary"', text)
                custom_triad = spec.get("triad_labels")
                if custom_triad:
                    self.assertIn(f"01 · {html.escape(custom_triad['first'])}", text)
                    self.assertIn(f"02 · {html.escape(custom_triad['second'])}", text)
                    self.assertIn(f"03 · {html.escape(custom_triad['third'])}", text)
                elif doc_kind == "manual":
                    self.assertIn("01 · Problem", text)
                    self.assertIn("02 · Graph Mechanism", text)
                    self.assertIn("03 · Proof &amp; Boundaries", text)
                else:
                    self.assertIn("01 · Hypothesis", text)
                    self.assertIn("02 · What Was Observed", text)
                    self.assertIn("03 · What Was Falsified / Bounded", text)
                # Auto-updating copyright year span present on every study page
                self.assertIn('<span data-copy-year>2026</span>', text)
                # Auto-joined essay present in Jump to bar whenever writing.yaml links work_id
                if spec["work_id"] in work_ids_with_articles:
                    self.assertIn("Substack Essay ↗", text)
                # Footer separates provenance from site links and omits Work Card
                self.assertIn('class="footer-prov"', text)
                self.assertIn('class="footer-site"', text)
                self.assertNotIn("Work Card", text)
                # Progressive-disclosure drawers + monotonic TOC numbers
                self.assertGreaterEqual(
                    parsed.expand_count, 2, f"Expected progressive-disclosure <details class='expand'> in {page_path}"
                )
                toc_nums = [int(m) for m in re.findall(r'<option value="[^"]+">(\d{2}) · ', text)]
                self.assertEqual(
                    toc_nums,
                    list(range(1, len(toc_nums) + 1)),
                    f"TOC chapter numbers not strictly monotonic in {page_path}: {toc_nums}",
                )

            for ref in parsed.refs:
                u = urlsplit(ref)
                if u.scheme in {"https", "http", "mailto", "tel"}:
                    continue
                if not u.path:
                    self.assertIn(unquote(u.fragment), parsed.ids, f"Broken local anchor {ref} in {page_path}")
                    continue
                target = (page_path.parent / unquote(u.path)).resolve()
                self.assertTrue(target.is_relative_to(ROOT.resolve()), f"Escaped root: {ref}")
                self.assertTrue(target.is_file(), f"Missing local target {ref} from {page_path}")

    def test_studies_index_uses_site_footer_and_package_neutral_header(self):
        text = (ROOT / "studies.html").read_text(encoding="utf-8")
        self.assertNotIn("sqlbenchdag · Empirical Studies", text)
        self.assertIn('<nav class="subnav"', text)
        self.assertIn("SQL Benchmark Studies", text)
        self.assertIn("Cloud (EC2 &amp; S3)", text)
        self.assertIn("Local (NVMe)", text)
        self.assertIn("Field Manuals", text)
        self.assertLess(
            text.index('id="sql-benchmark-studies"'),
            text.index('id="field-manuals"'),
            "SQL Benchmark Studies must lead Field Manuals on studies.html",
        )
        self.assertIn("SQLBenchDAG Capsule Explorer (benchplot)", text)
        self.assertIn("benchplot on GitHub", text)
        # Same footer as base.html (no Work / Writing links inside footer)
        footer_match = re.search(r"<footer[^>]*>.*?</footer>", text, re.S)
        self.assertIsNotNone(footer_match)
        self.assertNotIn("work.html", footer_match.group(0))
        self.assertNotIn("writing.html", footer_match.group(0))
        self.assertIn("contact.html", footer_match.group(0))

    def test_parquet_variant_study_parity_all_six_capsules(self):
        study_dir = ROOT / "studies" / "parquet-variant"
        page_text = (study_dir / "index.html").read_text(encoding="utf-8")
        parsed = _StudyPageParser(page_text)
        explorers = json.loads("".join(parsed.data_chunks))
        exp = explorers["variant-read-explorer"]

        self.assertNotIn("403 cells", page_text)
        self.assertIn("Explore 378 read cells", page_text)
        self.assertIn("Verify 6 capsules", page_text)
        self.assertIn("grouped-read-table", page_text)
        self.assertIn('colspan="5"', page_text)
        self.assertIn("Revision note (2026-12-15)", page_text)
        self.assertNotIn("Andrew Lamb", page_text)
        self.assertNotIn("Konstantin Tarasov", page_text)
        self.assertIn("Study 02 · December 2026", page_text)

        csv_cells = 0
        with (study_dir / "data" / "014fb8f6.csv").open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                csv_cells += 1
                q = row["Asset"].rsplit("_", 1)[-1].lower()
                codec, rg, shred = row["Partition"].split("_", 2)
                sig = f"{q}|{shred}|{rg}|{codec}"
                got = exp["records"][sig][row["Engine"]]["duration"]
                self.assertAlmostEqual(got, float(row["Duration"]), places=9)
        self.assertEqual(csv_cells, 378)

        native_cells = 0
        with (study_dir / "data" / "75e5b5b8.csv").open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                native_cells += 1
                q = row["Asset"].rsplit("_", 1)[-1].lower()
                sig = f"{q}|sparse|rg64k|snappy"
                got = exp["records"][sig]["duckdb_native"]["duration"]
                self.assertAlmostEqual(got, float(row["Duration"]), places=9)
        self.assertEqual(native_cells, 7)

        with (study_dir / "data" / "5dd448c0.csv").open("r", encoding="utf-8", newline="") as fh:
            write_map = {r["Partition"]: r for r in csv.DictReader(fh)}
        z_sparse = write_map["zstd3_rg256k_sparse"]
        self.assertIn(f"{float(z_sparse['Duration']):.3f} s", page_text)
        self.assertIn(f"{int(z_sparse['Output_Bytes']) / (1024 * 1024):.1f} MiB", page_text)

        with (study_dir / "data" / "7c48de15.csv").open("r", encoding="utf-8", newline="") as fh:
            fsync_map = {r["Partition"]: r for r in csv.DictReader(fh)}
        self.assertIn(f"{float(fsync_map['zstd3_rg64k_sparse']['Duration']):.3f} s", page_text)

        for cid in ("014fb8f6", "75e5b5b8", "5dd448c0", "7c48de15", "d60c474a", "02c9a581"):
            seal = (study_dir / "data" / f"{cid}.seal").read_text(encoding="utf-8").strip()
            self.assertEqual(len(seal), 64)
            self.assertIn(seal, page_text)

        for svg_name in (
            "shredding_architecture.svg",
            "read_comparison.svg",
            "write_frontier.svg",
            "rg_ucurve.svg",
        ):
            svg_path = study_dir / "figures" / svg_name
            self.assertTrue(svg_path.is_file(), f"Missing generated SVG: {svg_path}")
            self.assertIn("<svg", svg_path.read_text(encoding="utf-8"))

        # Verify write_frontier is embedded as an interactive inline SVG with all 18 points and separate legend row
        self.assertIn("data-scatter>", page_text)
        self.assertEqual(len(re.findall(r'class="scatter-pt', page_text)), 18)
        wf_svg = (study_dir / "figures" / "write_frontier.svg").read_text(encoding="utf-8")
        self.assertIn('y="28"', wf_svg)
        self.assertIn('cy="52"', wf_svg)
        self.assertNotIn('cy="24"', wf_svg)

    def test_quack_protocol_study_parity_all_four_capsules(self):
        study_dir = ROOT / "studies" / "quack-protocol"
        page_text = (study_dir / "index.html").read_text(encoding="utf-8")
        parsed = _StudyPageParser(page_text)
        explorers = json.loads("".join(parsed.data_chunks))
        self.assertIn("Study 01 · June 2026", page_text)

        scale_exp = explorers["quack-scale-explorer"]
        with (study_dir / "data" / "b8e2bfaf.csv").open("r", encoding="utf-8", newline="") as fh:
            mode_rows = list(csv.DictReader(fh))
        self.assertEqual(len(mode_rows), 12)
        eng_to_series = {"duckdb": "duckdb", "quack_pushdown": "quack_pushdown", "quack": "quack_attach"}
        for row in mode_rows:
            got = scale_exp["records"][row["Partition"]][eng_to_series[row["Engine"]]]["duration"]
            self.assertAlmostEqual(got, float(row["Duration"]), places=9)

        sel_exp = explorers["quack-selectivity-explorer"]
        with (study_dir / "data" / "461beee8.csv").open("r", encoding="utf-8", newline="") as fh:
            sel_rows = list(csv.DictReader(fh))
        self.assertEqual(len(sel_rows), 48)
        sel_eng_to_series = {
            "duckdb": "duckdb",
            "quack_pushdown": "quack_pushdown",
            "quack": "quack_attach",
            "postgres": "postgres",
        }
        for row in sel_rows:
            q = row["Asset"].split("_benchmark_", 1)[1].lower()
            sig = f"{row['Partition']}|{q}"
            got = sel_exp["records"][sig][sel_eng_to_series[row["Engine"]]]["duration"]
            self.assertAlmostEqual(got, float(row["Duration"]), places=9)

        for cid in ("902d1277", "b8e2bfaf", "25b0e134", "461beee8"):
            seal = (study_dir / "data" / f"{cid}.seal").read_text(encoding="utf-8").strip()
            self.assertEqual(len(seal), 64)
            self.assertIn(seal, page_text)

        svg_path = study_dir / "figures" / "quack_thread_probe.svg"
        self.assertTrue(svg_path.is_file())
        self.assertIn("<svg", svg_path.read_text(encoding="utf-8"))

    def test_contribeross_manual_parity_and_svgs(self):
        manual_dir = ROOT / "studies" / "contribeross-manual"
        page_text = (manual_dir / "index.html").read_text(encoding="utf-8")
        parsed = _StudyPageParser(page_text)
        self.assertIn("Manual 01 · December 2026", page_text)
        self.assertIn("SHA-256 · 2 Artifacts", page_text)

        scenarios = json.loads("".join(parsed.scenario_chunks))
        exp = scenarios["contribeross-preflight-scenarios"]
        self.assertEqual(len(exp["scenarios"]), 5)
        for sc in exp["scenarios"]:
            self.assertTrue(sc["verdict"])
            self.assertTrue(sc["measured"].endswith("c039a1b2)"))
            self.assertTrue(sc["command"])
            self.assertTrue(sc["cypher"])

        with (manual_dir / "data" / "c039a1b2.csv").open("r", encoding="utf-8", newline="") as fh:
            ops = list(csv.DictReader(fh))
        self.assertEqual(len(ops), 7)
        for row in ops:
            self.assertIn(f"{float(row['Duration']) * 1000:.2f} ms", page_text)

        with (manual_dir / "data" / "c039b2c3.csv").open("r", encoding="utf-8", newline="") as fh:
            tools = list(csv.DictReader(fh))
        self.assertEqual(len(tools), 14)
        for row in tools:
            self.assertIn(f"<code>{row['Tool']}</code>", page_text)

        for cid in ("c039a1b2", "c039b2c3"):
            seal = (manual_dir / "data" / f"{cid}.seal").read_text(encoding="utf-8").strip()
            self.assertEqual(len(seal), 64)
            self.assertIn(seal, page_text)

        for svg_name in (
            "contribeross_graph_schema.svg",
            "contribeross_dag_audit.svg",
            "contribeross_surfaces.svg",
        ):
            svg_path = manual_dir / "figures" / svg_name
            self.assertTrue(svg_path.is_file(), f"Missing generated SVG: {svg_path}")
            self.assertIn("<svg", svg_path.read_text(encoding="utf-8"))

        studies_index = (ROOT / "studies.html").read_text(encoding="utf-8")
        self.assertIn("Field Manuals", studies_index)
        self.assertIn("Open interactive manual &rarr;", studies_index)

    def test_sqlbenchdag_manual_parity_svgs_and_auto_year(self):
        manual_dir = ROOT / "studies" / "sqlbenchdag-manual"
        page_text = (manual_dir / "index.html").read_text(encoding="utf-8")
        parsed = _StudyPageParser(page_text)
        self.assertIn("Manual 02 · December 2026", page_text)
        self.assertIn("SHA-256 · 3 Artifacts", page_text)
        self.assertIn("CLI / Python Entrypoint", page_text)
        self.assertIn("Enforced Gate Invariant", page_text)
        self.assertNotIn("Relate Cypher Pattern", page_text)

        scenarios = json.loads("".join(parsed.scenario_chunks))
        exp = scenarios["sqlbenchdag-gate-scenarios"]
        self.assertEqual(exp["signal_prefix"], "Gate invariant")
        self.assertEqual(len(exp["scenarios"]), 6)
        for sc in exp["scenarios"]:
            self.assertTrue(sc["verdict"])
            self.assertTrue(sc["measured"].endswith("a40d01f1)"))
            self.assertTrue(sc["command"])
            self.assertTrue(sc["cypher"])

        with (manual_dir / "data" / "a40d01f1.csv").open("r", encoding="utf-8", newline="") as fh:
            gates = list(csv.DictReader(fh))
        self.assertEqual(len(gates), 6)
        for row in gates:
            self.assertIn(f"{float(row['Duration']) * 1000:.2f} ms", page_text)

        with (manual_dir / "data" / "a40d02f2.csv").open("r", encoding="utf-8", newline="") as fh:
            mcp_tools = list(csv.DictReader(fh))
        self.assertEqual(len(mcp_tools), 16)
        for row in mcp_tools:
            self.assertIn(f"<code>{row['Tool']}</code>", page_text)

        with (manual_dir / "data" / "a40d03f3.csv").open("r", encoding="utf-8", newline="") as fh:
            engines = list(csv.DictReader(fh))
        self.assertEqual(len(engines), 14)
        for row in engines:
            self.assertIn(f"<code>{row['Engine']}</code>", page_text)

        for cid in ("a40d01f1", "a40d02f2", "a40d03f3"):
            seal = (manual_dir / "data" / f"{cid}.seal").read_text(encoding="utf-8").strip()
            self.assertEqual(len(seal), 64)
            self.assertIn(seal, page_text)

        for svg_name in (
            "sqlbenchdag_pipeline.svg",
            "sqlbenchdag_capsule_contract.svg",
        ):
            svg_path = manual_dir / "figures" / svg_name
            self.assertTrue(svg_path.is_file(), f"Missing generated SVG: {svg_path}")
            self.assertIn("<svg", svg_path.read_text(encoding="utf-8"))

        # Verify auto-updating copyright year span and progressive enhancement across site pages
        for rel in ("index.html", "studies.html", "work.html", "studies/explorer/index.html", "studies/sqlbenchdag-manual/index.html"):
            txt = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn('<span data-copy-year>2026</span>', txt, f"Missing auto-year span in {rel}")
            self.assertIn("data-copy-year", txt)
            self.assertIn("getFullYear()", txt, f"Missing auto-year JS helper in {rel}")

    def test_generic_csv_table_and_security_guards(self):
        spec_path = ROOT / "data" / "studies" / "parquet-variant.yaml"
        valid = parse_yaml(spec_path.read_text(encoding="utf-8"), str(spec_path))

        bad_extra = copy.deepcopy(valid)
        bad_extra["unknown_field"] = True
        with self.assertRaisesRegex(ContractError, "unknown_field"):
            schema_validate(bad_extra, "study", "fixture.yaml")
        with self.assertRaises(ValidationError):
            PortfolioStudyDocument.model_validate(bad_extra)

        # Missing claim_summary fails schema
        bad_no_claim = copy.deepcopy(valid)
        del bad_no_claim["claim_summary"]
        with self.assertRaisesRegex(ContractError, "claim_summary"):
            schema_validate(bad_no_claim, "study", "fixture.yaml")

        # Generic CSV table renderer works with zero custom study code
        html_tbl = _render_csv_table(
            {
                "table_kind": "generic",
                "capsule": "aaaaaaaa",
                "title": "Generic Test",
                "columns": [
                    {"key": "Partition", "label": "Part", "format": "code"},
                    {"key": "Duration", "label": "Mean", "format": "sec"},
                ],
            },
            {"aaaaaaaa": [{"Partition": "p1", "Duration": "0.125"}]},
        )
        self.assertIn("<code>p1</code>", html_tbl)
        self.assertIn("125.0 ms", html_tbl)

        data_dir = ROOT / "studies" / "parquet-variant" / "data"
        with self.assertRaisesRegex(ContractError, "escapes"):
            _safe_under(data_dir, "../../../../config.yaml")

        with self.assertRaisesRegex(ContractError, "unknown metric placeholder"):
            _interp("Speedup is {nonexistent_metric}", {}, "fixture.yaml")

    def test_home_selected_work_nested_studies_link_to_study_pages(self):
        index_html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('<a href="studies.html">publish the experiment alongside the result</a>', index_html)
        sec_match = re.search(r'<section id="selected-work">.*?</section>', index_html, re.S)
        self.assertIsNotNone(sec_match)
        selected_work = sec_match.group(0)

        self.assertIn('href="studies.html">All interactive studies &rarr;</a>', selected_work)
        work_doc = read_document("work")
        parent_by_id = {
            item["id"]: item.get("parent_id")
            for sec in work_doc["sections"]
            for item in sec["items"]
        }
        manifest = json.loads((ROOT / "pagefind" / "build-manifest.json").read_text(encoding="utf-8"))
        for spec in load_and_validate_study_specs():
            study_href = f'studies/{spec["slug"]}/index.html'
            work_href = f'work.html#{spec["work_id"]}'
            if parent_by_id.get(spec["work_id"]):
                self.assertIn(f'class="cs-subcard-title" href="{study_href}"', selected_work)
                self.assertIn(f'<a href="{study_href}">Interactive study &rarr;</a>', selected_work)
                self.assertNotIn(work_href, selected_work)
            else:
                expected_label = "Interactive manual" if spec.get("kind") == "manual" else "Interactive study"
                self.assertIn(f'<a href="{study_href}">{expected_label} &rarr;</a>', selected_work)
            self.assertIn(study_href, manifest["inputs"])

        sitemap = (ROOT / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("/studies.html</loc>", sitemap)
        for spec in load_and_validate_study_specs():
            self.assertIn(f'/studies/{spec["slug"]}/</loc>', sitemap)


if __name__ == "__main__":
    unittest.main()
