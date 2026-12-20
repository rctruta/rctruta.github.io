"""Offline unit tests for tools/sync_oss.py."""
import base64
import pathlib
import tempfile
import unittest
from unittest import mock
import urllib.error

import yaml

from contracts import schema_validate, taxonomy_document, validate_records
import sync_oss

SAMPLE_WORK_HEAD = """\
# yaml-language-server: $schema=../schemas/work.schema.json
sections:
  - id: memory-security
    title: "AI Security"
    summary: "Security summary."
    items:
      - id: existing-sec
        title: "Existing Security Project"
        short_title: "Existing Sec"
        activity: built
        tags: [ai-security]
        description: |
          Existing security prose.
        links:
          - text: "already-tracked"
            url: "https://github.com/rctruta/already-tracked"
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
            "https://api.github.com/users/rctruta/repos?type=owner&sort=updated&per_page=100": [],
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
            "https://api.github.com/users/rctruta/repos?type=owner&sort=updated&per_page=100": [],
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
            "https://api.github.com/users/rctruta/repos?type=owner&sort=updated&per_page=100": [],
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

    def test_discovers_portfolio_tagged_repo_and_ignores_forks_and_existing(self):
        responses = {
            "https://api.github.com/users/rctruta/repos?type=owner&sort=updated&per_page=100": [
                {
                    "name": "ai-sec-gate",
                    "full_name": "rctruta/ai-sec-gate",
                    "html_url": "https://github.com/rctruta/ai-sec-gate",
                    "description": "Standalone security posture verifier and AST analyzer for AI coding agents.",
                    "language": "Python",
                    "topics": ["portfolio", "ai-security", "pre-commit-gates"],
                    "fork": False,
                    "archived": False,
                    "private": False,
                },
                {
                    "name": "already-tracked",
                    "full_name": "rctruta/already-tracked",
                    "html_url": "https://github.com/rctruta/already-tracked",
                    "description": "Already linked in work.yaml",
                    "language": "Python",
                    "topics": ["portfolio", "ai-security"],
                    "fork": False,
                    "archived": False,
                    "private": False,
                },
                {
                    "name": "some-fork",
                    "full_name": "rctruta/some-fork",
                    "html_url": "https://github.com/rctruta/some-fork",
                    "description": "Forked repo should never be added",
                    "language": "Python",
                    "topics": ["portfolio"],
                    "fork": True,
                    "archived": False,
                    "private": False,
                },
                {
                    "name": "scratch-repro",
                    "full_name": "rctruta/scratch-repro",
                    "html_url": "https://github.com/rctruta/scratch-repro",
                    "description": "No portfolio topic",
                    "language": "Python",
                    "topics": ["python"],
                    "fork": False,
                    "archived": False,
                    "private": False,
                },
            ],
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
            changes = sync_oss.sync_file(work_path=path, fetcher=responses.__getitem__)
            self.assertEqual(1, len(changes))
            self.assertIn("added portfolio repo rctruta/ai-sec-gate", changes[0])

            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            schema_validate(doc, "work", "fixture.yaml")
            validate_records("work", doc, taxonomy_document())
            sec_items = doc["sections"][0]["items"]
            self.assertEqual(2, len(sec_items))
            self.assertEqual("ai-sec-gate", sec_items[0]["id"])
            self.assertEqual(["python", "ai-security", "pre-commit-gates"], sec_items[0]["tags"])

    def test_falls_back_to_readme_first_paragraph_when_description_is_blank(self):
        readme_md = (
            "# demo-tool\n\n"
            "[![CI](https://example.com/ci.svg)](https://example.com)\n\n"
            "Zero-dependency analyzer for catching semantic bugs.\n\n"
            "Second paragraph should not be included.\n"
        )
        responses = {
            "https://api.github.com/users/rctruta/repos?type=owner&sort=updated&per_page=100": [
                {
                    "name": "demo-tool",
                    "full_name": "rctruta/demo-tool",
                    "html_url": "https://github.com/rctruta/demo-tool",
                    "description": None,
                    "language": "Python",
                    "topics": ["portfolio", "ai-security"],
                    "fork": False,
                    "archived": False,
                    "private": False,
                }
            ],
            "https://api.github.com/repos/rctruta/demo-tool/readme": {
                "content": base64.b64encode(readme_md.encode("utf-8")).decode("ascii"),
                "encoding": "base64",
            },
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
            changes = sync_oss.sync_file(work_path=path, fetcher=responses.__getitem__)
            self.assertEqual(1, len(changes))
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
            added = doc["sections"][0]["items"][0]
            self.assertEqual(
                "Zero-dependency analyzer for catching semantic bugs.",
                added["description"].strip(),
            )

    def test_github_get_retries_transient_5xx_and_recovers(self):
        class _FakeResp:
            def __init__(self, status, reason, body, retry_after=None):
                self.status = status
                self.reason = reason
                self._body = body
                self.headers = {"Retry-After": retry_after} if retry_after else {}

            def read(self):
                return self._body

            def getheader(self, name, default=None):
                return self.headers.get(name, default)

        responses = [
            _FakeResp(503, "Service Unavailable", b"{}"),
            _FakeResp(504, "Gateway Timeout", b"{}", retry_after="2"),
            _FakeResp(200, "OK", b'{"ok": true}'),
        ]
        sleeps = []

        class _FakeConn:
            def __init__(self, host, port=443, timeout=20):
                self.closed = False

            def request(self, method, path, headers=None):
                pass

            def getresponse(self):
                return responses.pop(0)

            def close(self):
                self.closed = True

        with mock.patch.object(sync_oss, "HTTPSConnection", _FakeConn):
            result = sync_oss.github_get(
                "https://api.github.com/repos/apache/datafusion",
                max_attempts=4,
                base_delay=1.0,
                sleep_fn=sleeps.append,
            )
        self.assertEqual({"ok": True}, result)
        self.assertEqual([1.0, 2.0], sleeps)

    def test_github_get_does_not_retry_client_4xx_and_raises_after_exhausting_5xx(self):
        class _FakeResp:
            def __init__(self, status, reason):
                self.status = status
                self.reason = reason
                self.headers = {}

            def read(self):
                return b"{}"

            def getheader(self, name, default=None):
                return None

        calls = []

        def _make_conn(status, reason):
            class _FakeConn:
                def __init__(self, host, port=443, timeout=20):
                    calls.append(status)

                def request(self, method, path, headers=None):
                    pass

                def getresponse(self):
                    return _FakeResp(status, reason)

                def close(self):
                    pass

            return _FakeConn

        sleeps = []
        with mock.patch.object(sync_oss, "HTTPSConnection", _make_conn(404, "Not Found")):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                sync_oss.github_get(
                    "https://api.github.com/repos/apache/datafusion",
                    max_attempts=4,
                    sleep_fn=sleeps.append,
                )
        self.assertEqual(404, ctx.exception.code)
        self.assertEqual([404], calls)
        self.assertEqual([], sleeps)

        calls.clear()
        with mock.patch.object(sync_oss, "HTTPSConnection", _make_conn(503, "Service Unavailable")):
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                sync_oss.github_get(
                    "https://api.github.com/repos/apache/datafusion",
                    max_attempts=3,
                    base_delay=0.5,
                    sleep_fn=sleeps.append,
                )
        self.assertEqual(503, ctx2.exception.code)
        self.assertEqual([503, 503, 503], calls)
        self.assertEqual([0.5, 1.0], sleeps)


if __name__ == "__main__":
    unittest.main()
