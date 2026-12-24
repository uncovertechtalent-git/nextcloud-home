"""Tests for deck-redact-history.py: the fake Deck API for the cards, SQLite in place of the database.

Run:  python3 -m unittest scripts/test_deck_redact_history.py
Issue ids, titles and texts are made up.
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deckfake  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
MIRROR = os.path.join(HERE, "beads-board.py")
SCRIPT = os.path.join(HERE, "deck-redact-history.py")
SECRET = "the old full text"
FAKE_DB = r'''
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
for stmt in [s.strip() for s in sys.stdin.read().split(";\n") if s.strip()]:
    for row in db.execute(stmt.rstrip(";")):
        print("\t".join(str(x) for x in row))
db.commit()
'''
ISSUES = [
    {"id": "demo-r1", "title": "Restricted open", "status": "open", "priority": 1, "issue_type": "task", "labels": ["seat:ciso"]},
    {"id": "demo-r2", "title": "Restricted closed", "status": "closed", "closed_at": "2026-01-01T00:00:00Z", "priority": 2,
     "issue_type": "task", "labels": ["seat:chro"]},
    {"id": "demo-o1", "title": "Open, not restricted", "status": "open", "priority": 2, "issue_type": "task", "labels": ["seat:cio"]},
]


class RedactHistoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.port = deckfake.serve()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pw = os.path.join(self.tmp.name, "pw")
        with open(self.pw, "w") as f:
            f.write("not-a-real-password\n")
        self.fake_db = os.path.join(self.tmp.name, "fakedb.py")
        with open(self.fake_db, "w") as f:
            f.write(FAKE_DB)
        self.db = os.path.join(self.tmp.name, "nc.sqlite")
        deckfake.Handler.st = self.st = deckfake.State()
        # The mirror makes the cards; the closed one was a card on board CHRO that is archived now.
        self.cli(MIRROR, [dict(ISSUES[0]), dict(ISSUES[1], status="open", closed_at=None), ISSUES[2]])
        self.cli(MIRROR, ISSUES)
        self.ids = {c["title"].split(" · ")[0]: c["id"] for c in self.st.cards.values()}
        self.assertTrue(self.st.cards[self.ids["demo-r2"]]["archived"])
        self.st.add_comment(self.ids["demo-r1"], "[CISO] a comment that stays")
        db = sqlite3.connect(self.db)
        db.execute("CREATE TABLE oc_deck_cards (id INTEGER PRIMARY KEY, description_prev TEXT)")
        db.execute("CREATE TABLE oc_activity (activity_id INTEGER PRIMARY KEY, type TEXT, object_type TEXT, object_id INTEGER, subjectparams TEXT)")
        for iid, cid in self.ids.items():
            db.execute("INSERT INTO oc_deck_cards VALUES (?, ?)", (cid, SECRET))
            for t in ("deck_card_description", "deck_card_description", "deck_card_update_title"):
                db.execute("INSERT INTO oc_activity (type, object_type, object_id, subjectparams) VALUES (?, 'deck_card', ?, ?)",
                           (t, cid, json.dumps({"before": SECRET})))
        db.execute("INSERT INTO oc_activity (type, object_type, object_id, subjectparams) VALUES ('file_changed', 'files', ?, '{}')",
                   (self.ids["demo-r1"],))  # same number, another kind of object
        db.commit()
        db.close()
        self.st.log.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, script, issues, *args, db_exec=None):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.port, NC_PASSWORD_FILE=self.pw,
                   NC_BEADS_STATE=os.path.join(self.tmp.name, "links.json"), NC_BEADS_CONFIG=os.path.join(self.tmp.name, "cfg.json"),
                   NC_DB_EXEC=db_exec or "%s -I %s %s" % (sys.executable, self.fake_db, self.db))
        p = subprocess.run([sys.executable, "-I", script, "-", *args], input=json.dumps(issues).encode(),
                           capture_output=True, env=env, timeout=60)
        self.assertNotIn("Traceback", p.stderr.decode())
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def rows(self, query):
        db = sqlite3.connect(self.db)
        try:
            return db.execute(query).fetchall()
        finally:
            db.close()

    def test_dry_run_counts_and_changes_nothing(self):
        rc, out, err = self.cli(SCRIPT, ISSUES, "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("plan: redact history, 2 restricted issues, 2 cards, description_prev to clear 2, activity rows to delete 4", out)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM oc_activity")[0][0], 10)
        self.assertEqual(self.st.writes(), [])

    def test_restricted_history_goes_and_everything_else_stays(self):
        rc, out, err = self.cli(SCRIPT, ISSUES)
        self.assertEqual(rc, 0, err)
        self.assertIn("done: redact history, 2 restricted issues, 2 cards, description_prev cleared 2, activity rows deleted 4", out)
        r1, r2, o1 = self.ids["demo-r1"], self.ids["demo-r2"], self.ids["demo-o1"]
        self.assertEqual(self.rows("SELECT id, description_prev FROM oc_deck_cards ORDER BY id"),
                         sorted([(r1, None), (r2, None), (o1, SECRET)]))
        left = self.rows("SELECT type, object_type, object_id FROM oc_activity ORDER BY activity_id")
        self.assertNotIn(("deck_card_description", "deck_card", r1), left)
        self.assertNotIn(("deck_card_description", "deck_card", r2), left)
        self.assertEqual(left.count(("deck_card_description", "deck_card", o1)), 2)     # not restricted: stays
        self.assertIn(("deck_card_update_title", "deck_card", r1), left)                 # titles are allowed
        self.assertIn(("file_changed", "files", r1), left)                               # another object
        self.assertNotIn("Restricted", out + err)                                       # no titles in the output
        self.assertEqual(self.st.writes(), [])                                          # Deck itself is only read
        self.assertFalse([x for x in self.st.log if "/comments" in x[1]])
        self.assertEqual(len(self.st.comments[r1]), 1)
        rc, out, err = self.cli(SCRIPT, ISSUES)                                         # again: nothing left
        self.assertIn("description_prev cleared 0, activity rows deleted 0", out)

    def test_security_label_counts_as_restricted(self):
        issues = [ISSUES[0], ISSUES[1], dict(ISSUES[2], labels=["seat:cio", "security"])]
        rc, out, err = self.cli(SCRIPT, issues)
        self.assertEqual(rc, 0, err)
        self.assertIn("3 restricted issues, 3 cards, description_prev cleared 3, activity rows deleted 6", out)

    def test_nothing_restricted_means_no_database_call(self):
        rc, out, err = self.cli(SCRIPT, [ISSUES[2]], db_exec="/nonexistent/db-client")
        self.assertEqual(rc, 0, err)
        self.assertIn("0 restricted issues, 0 cards", out)

    def test_a_failing_database_call_exits_2(self):
        rc, out, err = self.cli(SCRIPT, ISSUES, db_exec="false")
        self.assertEqual(rc, 2)
        self.assertIn("the database call failed", err)


if __name__ == "__main__":
    unittest.main()
