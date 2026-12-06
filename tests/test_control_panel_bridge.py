"""Control Panel bridge methods: app status rows, RAG index status, and command guards."""
import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HV = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HV))


def _load():
    spec = importlib.util.spec_from_file_location("hv_app", HV / "hypervisor-app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


APP = _load()


class RagIndexStatusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "rag.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_database(self):
        status = APP._rag_index_status(self.db)
        self.assertTrue(status["ok"])
        self.assertFalse(status["exists"])
        self.assertIsNone(status["last_indexed"])

    def test_counts_and_last_index_time(self):
        conn = sqlite3.connect(self.db)
        conn.executescript(
            "CREATE TABLE doc_hashes (path TEXT PRIMARY KEY, content_hash TEXT, indexed_at TEXT);"
            "CREATE TABLE chunks (id INTEGER PRIMARY KEY, path TEXT, content TEXT);"
            "INSERT INTO doc_hashes VALUES ('a.md', 'x', '2026-12-01T09:00'), ('b.md', 'y', '2026-12-03T10:30');"
            "INSERT INTO chunks (path, content) VALUES ('a.md', '1'), ('a.md', '2'), ('b.md', '3');")
        conn.commit()
        conn.close()
        status = APP._rag_index_status(self.db)
        self.assertTrue(status["ok"])
        self.assertEqual(status["documents"], 2)
        self.assertEqual(status["chunks"], 3)
        self.assertEqual(status["last_indexed"], "2026-12-03T10:30")
        self.assertGreater(status["db_bytes"], 0)

    def test_unreadable_database_reports_error(self):
        self.db.write_bytes(b"not a database" * 100)
        self.assertFalse(APP._rag_index_status(self.db)["ok"])


class AppBridgeTest(unittest.TestCase):
    def setUp(self):
        self.api = APP.HypervisorAPI(watcher=None)

    def test_status_rows_carry_command_flags(self):
        rows = {row["id"]: row for row in self.api.app_status()}
        self.assertIn("mcp", rows)
        self.assertTrue(rows["hypervisor"]["is_self"])
        self.assertTrue(rows["hypervisor"]["has_test"])
        self.assertFalse(rows["hyperline"]["has_test"])
        self.assertTrue(rows["hyperline"]["has_build"])
        self.assertFalse(rows["mcp"]["has_build"])
        for row in rows.values():
            self.assertIn("last_error", row)

    def test_icons_cover_every_app(self):
        icons = self.api.app_icons()
        self.assertIn("hyperline", icons)
        self.assertNotIn("mcp", icons)
        self.assertIn("cp-app-icon", icons["hypervisor"])

    def test_commands_refuse_unknown_and_missing(self):
        self.assertFalse(self.api.rebuild_app("nope")["ok"])
        self.assertIn("no test command", self.api.run_app_tests("hyperline")["error"])
        self.assertFalse(self.api.open_app_folder("nope")["ok"])


if __name__ == "__main__":
    unittest.main()
