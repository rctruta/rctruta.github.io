"""Verification tests for vendored <bench-plot> study embeds and /studies/explorer/ Capsule Explorer."""

from __future__ import annotations

import json
import re
import unittest

from . import ROOT
from benchplot_schema import BenchPlotCatalog, BenchPlotCube


class TestBenchPlotIntegration(unittest.TestCase):
    def test_all_four_studies_embed_valid_benchplot_cubes(self) -> None:
        expected = {
            "clickbench-parquet-vs-lance": ("81c8db87", {"duration", "init", "rss"}),
            "bluesky-row-group-scaling": ("04495d5c", {"duration", "init", "rss"}),
            "parquet-variant": ("014fb8f6", {"duration"}),
            "quack-protocol": ("b8e2bfaf", {"duration"}),
        }
        for slug, (want_cid, want_metrics) in expected.items():
            page = (ROOT / "studies" / slug / "index.html").read_text(encoding="utf-8")
            self.assertRegex(page, r'src="\.\./benchplot\.js\?v=[0-9a-f]{8}"')
            blocks = re.findall(
                r'<bench-plot[^>]*><script type="application/json">(.*?)</script></bench-plot>',
                page,
                re.S,
            )
            self.assertGreaterEqual(len(blocks), 1, f"Missing embedded <bench-plot> cube in {slug}")
            self.assertIn('class="benchplot-credit"', page)
            self.assertIn("https://pypi.org/project/benchplot/", page)
            found_ids = set()
            for raw in blocks:
                cube = BenchPlotCube.model_validate_json(raw.replace("<\\/", "</"))
                if cube.meta is None:
                    self.fail(f"Missing meta on embedded bench-plot cube in {slug}")
                found_ids.add(cube.meta.cube_id)
                if cube.meta.cube_id == want_cid:
                    metric_keys = {m.key for m in cube.metrics}
                    self.assertTrue(
                        want_metrics.issubset(metric_keys),
                        f"{slug} ({want_cid}) missing expected metrics {want_metrics - metric_keys}",
                    )
                    self.assertIsNotNone(cube.meta.seal_sha256)
            self.assertIn(want_cid, found_ids)

    def test_clickbench_benchplot_marks_lance_constant_over_rg(self) -> None:
        page = (ROOT / "studies" / "clickbench-parquet-vs-lance" / "index.html").read_text(encoding="utf-8")
        m = re.search(
            r'<bench-plot[^>]*><script type="application/json">(.*?)</script></bench-plot>',
            page,
            re.S,
        )
        if m is None:
            self.fail("Missing ClickBench embedded bench-plot cube")
        cube = BenchPlotCube.model_validate_json(m.group(1).replace("<\\/", "</"))
        lance = next(s for s in cube.series if s.id == "lance")
        self.assertEqual(lance.constant_over, ["rg"])
        self.assertIsNotNone(lance.constant_note)

    def test_capsule_explorer_catalog_cubes_pagefind_and_sitemap(self) -> None:
        exp_dir = ROOT / "studies" / "explorer"
        index_html = (exp_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn('<bench-plot id="capsule-benchplot" sync-hash></bench-plot>', index_html)
        self.assertNotIn("sqlbenchdag Capsules", index_html)
        self.assertIn('src="../../pagefind/pagefind-ui.js"', index_html)

        catalog = BenchPlotCatalog.model_validate_json((exp_dir / "catalog.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(catalog.cubes), 5)
        ids = {c.cube_id for c in catalog.cubes}
        self.assertTrue({"81c8db87", "04495d5c", "014fb8f6", "461beee8", "b8e2bfaf"}.issubset(ids))

        for entry in catalog.cubes:
            cube_path = exp_dir / entry.cube_path
            self.assertTrue(cube_path.is_file(), f"Missing catalog cube file: {cube_path}")
            cube = BenchPlotCube.model_validate_json(cube_path.read_text(encoding="utf-8"))
            if cube.meta is None:
                self.fail(f"Missing meta in catalog cube {cube_path}")
            self.assertEqual(cube.meta.cube_id, entry.cube_id)

        studies_index = (ROOT / "studies.html").read_text(encoding="utf-8")
        self.assertIn('href="studies/explorer/index.html"', studies_index)

        sitemap = (ROOT / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("/studies/explorer/</loc>", sitemap)

        manifest = json.loads((ROOT / "pagefind" / "build-manifest.json").read_text(encoding="utf-8"))
        self.assertIn("studies/explorer/index.html", manifest["inputs"])


if __name__ == "__main__":
    unittest.main()
