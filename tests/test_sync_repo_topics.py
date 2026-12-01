"""Offline unit tests for tools/sync_repo_topics.py."""
import unittest

import sync_repo_topics


SAMPLE_WORK = {
    "sections": [
        {
            "id": "memory-security",
            "title": "AI Security",
            "summary": "Summary",
            "items": [
                {
                    "id": "ai-sec-gate",
                    "title": "ai-sec-gate",
                    "short_title": "ai-sec-gate",
                    "activity": "built",
                    "tags": ["ai-security", "python", "rust"],
                    "description": "Desc",
                    "links": [
                        {"text": "ai-sec-gate", "url": "https://github.com/rctruta/ai-sec-gate"},
                        {"text": "external", "url": "https://github.com/apache/datafusion"},
                    ],
                }
            ],
        }
    ]
}

SAMPLE_TAXONOMY = {
    "concepts": {
        "ai-security": {},
        "python": {},
        "rust": {},
        "sql": {},
    }
}


class TestSyncRepoTopics(unittest.TestCase):
    def test_adds_missing_removes_stale_taxonomy_and_preserves_non_taxonomy_topics(self):
        live = {
            "rctruta/ai-sec-gate": ["portfolio", "ai-security", "sql", "static-analysis"],
        }
        writes = []
        report = sync_repo_topics.sync_topics(
            work_doc=SAMPLE_WORK,
            taxonomy=SAMPLE_TAXONOMY,
            owner="rctruta",
            apply=True,
            fetcher=live.__getitem__,
            updater=lambda repo, topics: writes.append((repo, topics)),
        )
        self.assertEqual(1, len(report))
        entry = report[0]
        self.assertEqual(["python", "rust"], entry["missing"])
        self.assertEqual(["sql"], entry["stale_taxonomy"])
        self.assertEqual(["static-analysis"], entry["preserved_extra"])
        self.assertTrue(entry["applied"])
        self.assertEqual(
            [("rctruta/ai-sec-gate", ["ai-security", "portfolio", "python", "rust", "static-analysis"])],
            writes,
        )

    def test_aligned_repo_makes_no_writes(self):
        live = {
            "rctruta/ai-sec-gate": ["portfolio", "ai-security", "python", "rust", "static-analysis"],
        }
        writes = []
        report = sync_repo_topics.sync_topics(
            work_doc=SAMPLE_WORK,
            taxonomy=SAMPLE_TAXONOMY,
            owner="rctruta",
            apply=True,
            fetcher=live.__getitem__,
            updater=lambda repo, topics: writes.append((repo, topics)),
        )
        self.assertTrue(report[0]["in_sync"])
        self.assertEqual([], writes)

    def test_over_20_topics_blocks_update(self):
        extra = [f"extra-{i}" for i in range(18)]
        live = {"rctruta/ai-sec-gate": ["portfolio", *extra]}
        writes = []
        report = sync_repo_topics.sync_topics(
            work_doc=SAMPLE_WORK,
            taxonomy=SAMPLE_TAXONOMY,
            owner="rctruta",
            apply=True,
            fetcher=live.__getitem__,
            updater=lambda repo, topics: writes.append((repo, topics)),
        )
        self.assertTrue(report[0]["too_many"])
        self.assertFalse(report[0]["applied"])
        self.assertEqual([], writes)


if __name__ == "__main__":
    unittest.main()
