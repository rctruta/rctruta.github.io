"""Offline unit tests for tools/sync_oss.py."""
import pathlib
import tempfile
import unittest

import yaml

from contracts import schema_validate, taxonomy_document, validate_records
import sync_oss

SAMPLE_WORK_HEAD = """\
# yaml-language-server: $schema=../schemas/work.schema.json
sections:
  - id: data-engineering
    title: "Data Engineering"
    summary: "Summary text."
    items:
      - id: sample-proj
        title: "Sample Project"
        short_title: "Sample Project"
        activity: built
        tags: [python]
        description: |
          Preserved multiline prose.
"""

SAMPLE_WORK_TAIL = """\
upstream_issues:
  - id: issue-datafusion-27673
    org: Apache DataFusion
    repo: apache/datafusion
    number: 27673
    title: 'Original curated title'
    url: https://github.com/apache/datafusion/issues/27673
    date: "2026-11-23"
    state: open
    tags: [datafusion, rust]
    pr_number: 27674
    pr_url: https://github.com/apache/datafusion/pull/27674
    work_id: sample-proj
"""


class TestSyncOss(unittest.TestCase):
    def _write_fixture(self, directory):
        path = pathlib.Path(directory) / "work.yaml"
        path.write_text(SAMPLE_WORK_HEAD + "\n" + SAMPLE_WORK_TAIL, encoding="utf-8")
        return path

    def test_default_author_comes_from_config(self):
        self.assertEqual("rctruta", sync_oss.default_author_from_config())

    def test_flips_open_to_merged_and_preserves_head_and_custom_fields(self):
        responses = {
            "https://api.github.com/repos/apache/datafusion/pulls/27674": {
                "state": "closed",
                "merged_at": "2026-11-28T12:56:18Z",
                "closed_at": "2026-11-28T12:56:18Z",
            },
            "https://api.github.com/search/issues?q=author%3Arctruta%20is%3Apr%20-user%3Arctruta%20created%3A%3E%3D2026-04-01&sort=created&order=desc&per_page=100": {
                "items": [
                    {
                        "number": 27674,
                        "title": "Should not duplicate already tracked PR",
                        "html_url": "https://github.com/apache/datafusion/pull/27674",
                        "created_at": "2026-11-23T13:01:28Z",
                        "repository_url": "https://api.github.com/repos/apache/datafusion",
                    }
                ]
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_fixture(tmp)
            changes = sync_oss.sync_file(work_path=path, fetcher=responses.__getitem__)
            self.assertEqual(1, len(changes))
            self.assertIn("open -> merged (2026-11-28)", changes[0])

            updated_text = path.read_text(encoding="utf-8")
            self.assertTrue(updated_text.startswith(SAMPLE_WORK_HEAD + "\n"))

            doc = yaml.safe_load(updated_text)
            schema_validate(doc, "work", "fixture.yaml")
            validate_records("work", doc, taxonomy_document())
            self.assertEqual(1, len(doc["upstream_issues"]))
            issue = doc["upstream_issues"][0]
            self.assertEqual("merged", issue["state"])
            self.assertEqual("2026-11-28", issue["closed_date"])
            self.assertEqual("Original curated title", issue["title"])
            self.assertEqual("sample-proj", issue["work_id"])

    def test_discovers_new_external_pr_using_github_repo_metadata(self):
        responses = {
            "https://api.github.com/repos/apache/datafusion/pulls/27674": {
                "state": "open",
                "merged_at": None,
                "closed_at": None,
            },
            "https://api.github.com/repos/duckdb/duckdb/pulls/999": {
                "state": "open",
                "merged_at": None,
                "closed_at": None,
            },
            "https://api.github.com/repos/duckdb/duckdb": {
                "name": "duckdb",
                "language": "C++",
                "topics": ["sql", "python", "analytics"],
            },
            "https://api.github.com/repos/duckdb/duckdb/pulls/999/files": [
                {"filename": "src/planner.rs"},
                {"filename": "test/query.slt"},
            ],
            "https://api.github.com/users/duckdb": {
                "login": "duckdb",
                "name": "DuckDB",
            },
            "https://api.github.com/search/issues?q=author%3Arctruta%20is%3Apr%20-user%3Arctruta%20created%3A%3E%3D2026-04-01&sort=created&order=desc&per_page=100": {
                "items": [
                    {
                        "number": 999,
                        "title": "fix: clarify planner error hint",
                        "html_url": "https://github.com/duckdb/duckdb/pull/999",
                        "created_at": "2026-11-29T10:00:00Z",
                        "repository_url": "https://api.github.com/repos/duckdb/duckdb",
                    }
                ]
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_fixture(tmp)
            changes = sync_oss.sync_file(work_path=path, fetcher=responses.__getitem__)
            self.assertEqual(1, len(changes))
            self.assertIn("added duckdb/duckdb#999", changes[0])

            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            schema_validate(doc, "work", "fixture.yaml")
            validate_records("work", doc, taxonomy_document())
            self.assertEqual(2, len(doc["upstream_issues"]))
            added = doc["upstream_issues"][0]
            self.assertEqual("pr-duckdb-999", added["id"])
            self.assertEqual("DuckDB", added["org"])
            self.assertEqual(["duckdb", "rust", "sql"], added["tags"])

    def test_noop_leaves_file_untouched(self):
        responses = {
            "https://api.github.com/repos/apache/datafusion/pulls/27674": {
                "state": "open",
                "merged_at": None,
                "closed_at": None,
            },
            "https://api.github.com/search/issues?q=author%3Arctruta%20is%3Apr%20-user%3Arctruta%20created%3A%3E%3D2026-04-01&sort=created&order=desc&per_page=100": {
                "items": []
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_fixture(tmp)
            before = path.read_text(encoding="utf-8")
            changes = sync_oss.sync_file(work_path=path, fetcher=responses.__getitem__)
            self.assertEqual([], changes)
            self.assertEqual(before, path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
