import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import local_ai
from local_ai import Analyst, analyze


class LocalTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.item = {"title": "Minutes", "received": 5, "link": "example"}
        self.ctx = {"status": "ok", "items": [self.item]}

    def test_revision(self):
        classify = Mock(side_effect=["B", "A"])
        first = analyze(self.db, self.ctx, classify)
        self.assertEqual(analyze(self.db, self.ctx, classify), first)
        self.item.update(received=6, title="New statement")
        new = analyze(self.db, self.ctx, classify)
        self.assertNotEqual(first[0]["topic"], new[0]["topic"])
        self.assertEqual(classify.call_count, 2)

    def test_skip_untrusted_or_stale(self):
        classify = Mock()
        for status in ("error", "stale", "unavailable"):
            self.ctx["status"] = status
            self.assertEqual(analyze(self.db, self.ctx, classify), [])
        classify.assert_not_called()
        for title in ("", "a" * 401, "<|im_end|>"):
            self.assertEqual(Analyst.__call__(None, title), "D")

    def test_invalid_output(self):
        with self.assertRaises(ValueError):
            analyze(self.db, self.ctx, lambda _: "BUY")
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM fed_topics").fetchone()[0], 0
        )

    def test_download_integrity(self):
        from io import BytesIO

        with TemporaryDirectory() as folder:
            target = Path(folder) / "model.gguf"
            with (
                patch.object(local_ai, "MODEL", target),
                patch.object(local_ai, "urlopen", return_value=BytesIO(b"incomplete")),
            ):
                with self.assertRaises(ValueError):
                    local_ai.prepare()
                self.assertEqual(list(target.parent.iterdir()), [])

    def test_summary_distinguishes_failure_from_quiet_day(self):
        result = {"received": 0, "error": None, "items": 15, "added": 0}
        self.assertIn("нет публикаций", local_ai.summary(result, "ok", []))
        result["error"] = "HTTPError"
        text = local_ai.summary(result, "error", [])
        self.assertIn("HTTPError", text)
        self.assertNotIn("нет публикаций", text)

    def test_disagreement_is_visible(self):
        for title, label in local_ai.EXAMPLES:
            self.assertEqual(local_ai.review(title, label), local_ai.LABELS[label])
            other = "B" if label == "A" else "A"
            self.assertIn("Проверить вручную", local_ai.review(title, other))
