"""Tests for beads-board.py against a small stateful fake of the Deck API.

Run:  python3 -m unittest scripts/test_beads_board.py
No network, no Nextcloud, no beads needed. Issue ids, titles and texts are made up.
"""
import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "beads-board.py")
D = "/index.php/apps/deck/api/v1.0"


class Deck(BaseHTTPRequestHandler):
    state = {}

    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else {}
        top, p, m = Deck.state, self.path, self.command
        top.setdefault("log", []).append((m, p))
        if p == D + "/boards":
            if m == "GET":
                return self._send([{"id": 7 + n, "title": t, "archived": False} for n, t in enumerate(top["boards"])])
            top["boards"].append(body["title"])
            return self._send({"id": 6 + len(top["boards"])})
        # Board 7 + n is the n-th board created. The board titled Beads keeps its state in the top-level dicts the
        # tests read; any other board (Publishing) has its own under top["per"]. Stack and card ids are unique overall.
        mb = re.match(D + r"/boards/(\d+)", p)
        bid = int(mb.group(1)) if mb else None
        if bid is None or not 0 <= bid - 7 < len(top["boards"]):
            return self._send({}, 404)
        st = top if top["boards"][bid - 7] == "Beads" else top.setdefault("per", {}).setdefault(
            bid, {"stacks": {}, "labels": {}, "acl": [], "cards": {}})
        p = p.replace("/boards/%d" % bid, "/boards/7", 1)
        if p == D + "/boards/7" and m == "GET":
            return self._send({"id": bid, "labels": [{"id": i, "title": t} for i, t in st["labels"].items()],
                               "acl": [{"participant": {"type": t, "primaryKey": n_}} for t, n_ in st["acl"]]})
        if p == D + "/boards/7/labels":
            lid = 100 + len(st["labels"])
            st["labels"][lid] = body["title"]
            return self._send({"id": lid})
        if p == D + "/boards/7/acl":
            st["acl"].append((body["type"], body["participant"]))
            return self._send({"id": 1})
        if p == D + "/boards/7/stacks":
            if m == "GET":
                return self._send([{"id": sid, "title": t, "cards": [dict(c, labels=[{"id": l, "title": st["labels"][l]} for l in c["labels"]])
                                                                       for c in st["cards"].values() if c["stackId"] == sid]}
                                   for sid, t in st["stacks"].items()])
            top["sid"] = top.get("sid", 9) + 1
            sid = top["sid"]
            st["stacks"][sid] = body["title"]
            return self._send({"id": sid})
        mm = re.fullmatch(D + r"/boards/7/stacks/(\d+)/cards(?:/(\d+))?(?:/(\w+))?", p)
        if mm:
            sid, cid, verb = int(mm.group(1)), mm.group(2) and int(mm.group(2)), mm.group(3)
            if cid is None and m == "POST":
                top["cid"] = top.get("cid", 999) + 1
                cid = top["cid"]
                st["cards"][cid] = {"id": cid, "stackId": sid, "title": body["title"], "description": body["description"],
                                    "order": body["order"], "owner": {"uid": "agent"}, "labels": []}
                return self._send(st["cards"][cid])
            card = st["cards"].get(cid)
            if card is not None and verb == "reorder":
                # Like Deck 1.x: the card goes to the stack in the URL; a body stackId that differs is ignored.
                card["stackId"] = sid
                return self._send([c for c in st["cards"].values() if c["stackId"] == sid])
            if card is None or card["stackId"] != sid:
                return self._send({"message": "card not in this stack"}, 400)
            if m == "DELETE":
                del st["cards"][cid]
                return self._send({})
            if verb == "assignLabel":
                card["labels"].append(body["labelId"])
            elif verb == "removeLabel":
                card["labels"].remove(body["labelId"])
            elif verb is None and m == "PUT":
                assert body["owner"] == "agent" and body["type"] == "plain"
                card.update(title=body["title"], description=body["description"])
            return self._send(card)
        return self._send({}, 404)

    do_GET = do_POST = do_PUT = do_DELETE = _handle


def iso(days_ago):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


ISSUES = [
    {"id": "demo-a1", "title": "Ready task", "status": "open", "priority": 1, "issue_type": "task", "labels": ["x"]},
    {"id": "demo-a2", "title": "Blocked by a1", "status": "open", "priority": 2, "issue_type": "feature",
     "dependencies": [{"issue_id": "demo-a2", "depends_on_id": "demo-a1", "type": "blocks"}]},
    {"id": "demo-a3", "title": "Child of a1 only", "status": "open", "priority": 2, "issue_type": "task",
     "dependencies": [{"issue_id": "demo-a3", "depends_on_id": "demo-a1", "type": "parent-child"}]},
    {"id": "demo-a4", "title": "Working", "status": "in_progress", "priority": 0, "issue_type": "bug"},
    {"id": "demo-a5", "title": "Later", "status": "deferred", "priority": 3, "issue_type": "task", "defer_until": "2027-01-01T00:00:00Z"},
    {"id": "demo-a6", "title": "Closed lately", "status": "closed", "priority": 2, "issue_type": "task", "closed_at": iso(2)},
    {"id": "demo-a7", "title": "Closed long ago", "status": "closed", "priority": 2, "issue_type": "task", "closed_at": iso(40)},
    {"id": "demo-a8", "title": "Epic", "status": "open", "priority": 1, "issue_type": "epic", "notes": "n" * 9000},
    {"id": "demo-a2.1", "title": "Child of blocked a2", "status": "open", "priority": 2, "issue_type": "task", "parent": "demo-a2",
     "dependencies": [{"issue_id": "demo-a2.1", "depends_on_id": "demo-a2", "type": "parent-child"}]},
]


class BeadsBoardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Deck)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.pw = os.path.join(cls.tmp.name, "pw")
        with open(cls.pw, "w") as f:
            f.write("not-a-real-password\n")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def setUp(self):
        Deck.state = {"boards": [], "stacks": {}, "labels": {}, "acl": [], "cards": {}}

    def run_cli(self, issues, *args):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "-", *args], input=json.dumps(issues).encode(),
                           capture_output=True, env=env, timeout=60)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def board(self, title):
        """The state of a board other than Beads, by title."""
        bid = 7 + Deck.state["boards"].index(title)
        return Deck.state["per"][bid]

    def columns(self):
        st = Deck.state
        return {c["title"].split(" · ")[0]: st["stacks"][c["stackId"]] for c in st["cards"].values()}

    def card(self, iid):
        return next(c for c in Deck.state["cards"].values() if c["title"].startswith(iid + " · "))

    def writes(self):
        return [x for x in Deck.state["log"] if x[0] != "GET"]

    def test_dry_run_writes_nothing(self):
        rc, out, err = self.run_cli(ISSUES, "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("would create board Beads", out)
        self.assertIn("create 8", out)
        self.assertEqual(self.writes(), [])

    def test_columns_labels_and_idempotence(self):
        rc, out, err = self.run_cli(ISSUES)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.columns(), {"demo-a1": "Ready", "demo-a2": "Blocked", "demo-a3": "Ready", "demo-a4": "In progress",
                                          "demo-a5": "Deferred", "demo-a6": "Done", "demo-a8": "Ready",
                                          "demo-a2.1": "Blocked"})
        self.assertEqual(list(Deck.state["stacks"].values()), ["Ready", "In progress", "Blocked", "Deferred", "Done"])
        self.assertEqual(Deck.state["acl"], [(1, "admin")])
        labels = Deck.state["labels"]
        self.assertEqual(sorted(labels[l] for l in self.card("demo-a4")["labels"]), ["P0", "bug"])
        self.assertIn("Labels: x", self.card("demo-a1")["description"])
        self.assertIn("[cut at 6000 characters; full text: bd show demo-a8]", self.card("demo-a8")["description"])
        Deck.state["log"] = []
        rc, out, err = self.run_cli(ISSUES)
        self.assertEqual(rc, 0, err)
        self.assertIn("create 0, update 0, relabel 0, move 0, delete 0, unchanged 8", out)
        self.assertEqual(self.writes(), [])

    def test_changes_move_update_relabel_and_delete(self):
        self.run_cli(ISSUES)
        changed = [dict(i) for i in ISSUES]
        changed[0].update(status="closed", closed_at=iso(0))          # a1 done, so a2 is no longer blocked
        changed[3].update(title="Working, renamed", priority=1)        # a4 renamed and reprioritised
        changed[5].update(closed_at=iso(30))                           # a6 falls out of the Done window
        rc, out, err = self.run_cli(changed)
        self.assertEqual(rc, 0, err)
        cols = self.columns()
        self.assertEqual((cols["demo-a1"], cols["demo-a2"], cols["demo-a2.1"]), ("Done", "Ready", "Ready"))
        self.assertNotIn("demo-a6", cols)
        self.assertEqual(self.card("demo-a4")["title"], "demo-a4 · Working, renamed")
        self.assertEqual(sorted(Deck.state["labels"][l] for l in self.card("demo-a4")["labels"]), ["P1", "bug"])

    def test_cards_not_from_the_mirror_stay(self):
        self.run_cli(ISSUES)
        ready = next(s for s, t in Deck.state["stacks"].items() if t == "Ready")
        for cid, title in ((5001, "Call the plumber"), (5002, "abc-1 · looks like an id, other prefix"),
                           (5004, "demo-Review · hand-made, known prefix")):
            Deck.state["cards"][cid] = {"id": cid, "stackId": ready, "title": title, "description": "", "order": 0,
                                        "owner": {"uid": "stefan"}, "labels": []}
        rc, out, err = self.run_cli(ISSUES[:1] + [dict(i, status="closed", closed_at=iso(60)) for i in ISSUES[1:]])
        self.assertEqual(rc, 0, err)
        self.assertIn(5001, Deck.state["cards"])
        self.assertIn(5002, Deck.state["cards"])
        self.assertIn(5004, Deck.state["cards"])
        self.assertEqual(sorted(self.columns()), ["Call the plumber", "abc-1", "demo-Review", "demo-a1"])  # demo-a2 to a8 left the input

    def test_hyphenated_prefix_is_recognised(self):
        issues = [{"id": "nextcloud-home-b1", "title": "Hyphen prefix", "status": "open", "priority": 2, "issue_type": "task"}]
        self.run_cli(issues)
        rc, out, err = self.run_cli(issues)
        self.assertEqual(rc, 0, err)
        self.assertIn("create 0", out)
        self.assertEqual(len(Deck.state["cards"]), 1)

    def test_duplicate_card_is_removed(self):
        self.run_cli(ISSUES)
        ready = next(s for s, t in Deck.state["stacks"].items() if t == "Ready")
        Deck.state["cards"][5003] = {"id": 5003, "stackId": ready, "title": "demo-a1 · Ready task", "description": "",
                                     "order": 0, "owner": {"uid": "agent"}, "labels": []}
        rc, out, err = self.run_cli(ISSUES)
        self.assertEqual(rc, 0, err)
        self.assertIn("delete duplicate card", out)
        self.assertEqual(sum(1 for c in Deck.state["cards"].values() if c["title"].startswith("demo-a1 · ")), 1)

    def test_dry_run_against_existing_board_writes_nothing(self):
        self.run_cli(ISSUES)
        changed = [dict(i) for i in ISSUES]
        changed[0].update(status="in_progress")
        Deck.state["log"] = []
        rc, out, err = self.run_cli(changed, "--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("would move demo-a1: Ready -> In progress", out)
        self.assertEqual(self.writes(), [])

    def test_unknown_status_long_title_and_label_only_change(self):
        issues = [dict(ISSUES[0], title="x" * 400), {"id": "demo-u1", "title": "Odd", "status": "pinned", "priority": 2}]
        rc, out, err = self.run_cli(issues)
        self.assertEqual(rc, 0, err)
        self.assertIn("unknown status 1", out)
        self.assertEqual(len(self.card("demo-a1")["title"]), 255)
        self.assertNotIn("demo-u1", self.columns())
        relabel = [dict(issues[0], issue_type="bug")]
        rc, out, err = self.run_cli(relabel)
        self.assertIn("relabel 1", out)

    def test_mass_delete_is_refused(self):
        many = [{"id": "demo-m%d" % n, "title": "t%d" % n, "status": "open", "priority": 2, "issue_type": "task"} for n in range(40)]
        self.run_cli(many)
        Deck.state["log"] = []
        filtered = [dict(m, title="renamed") for m in many[:5]]
        rc, out, err = self.run_cli(filtered + [dict(m, status="closed", closed_at=iso(60)) for m in many[5:]])
        self.assertEqual(rc, 2)
        self.assertIn("would delete 35 of 40 mirror cards", err)
        self.assertEqual(self.writes(), [])  # stopped before any write
        self.assertEqual(len(Deck.state["cards"]), 40)
        rc, out, err = self.run_cli(many[:5] + [dict(m, status="closed", closed_at=iso(60)) for m in many[5:]], "--allow-mass-delete")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(Deck.state["cards"]), 5)

    def test_publishing_label_routes_to_its_own_board(self):
        issues = [dict(i) for i in ISSUES]
        issues[0]["labels"] = ["x", "publishing"]   # a1 goes to Publishing; its child a3 and a2's block stay on Beads
        rc, out, err = self.run_cli(issues)
        self.assertEqual(rc, 0, err)
        self.assertEqual(Deck.state["boards"], ["Publishing", "Beads"])
        self.assertEqual([l.split(",")[0] for l in out.splitlines() if l.startswith("done:")], ["done: Publishing", "done: Beads"])
        pub = self.board("Publishing")
        self.assertEqual([c["title"] for c in pub["cards"].values()], ["demo-a1 · Ready task"])
        self.assertEqual(pub["stacks"][next(iter(pub["cards"].values()))["stackId"]], "Ready")
        self.assertEqual(pub["acl"], [(1, "admin")])
        cols = self.columns()
        self.assertNotIn("demo-a1", cols)
        self.assertEqual((cols["demo-a2"], cols["demo-a2.1"]), ("Blocked", "Blocked"))  # blocked by an issue on the other board
        # Label taken off: the card moves back to Beads and leaves Publishing.
        issues[0]["labels"] = ["x"]
        rc, out, err = self.run_cli(issues)
        self.assertEqual(rc, 0, err)
        self.assertEqual(pub["cards"], {})
        self.assertEqual(self.columns()["demo-a1"], "Ready")
        # Run again: nothing to do on either board.
        Deck.state["log"] = []
        rc, out, err = self.run_cli(issues)
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.writes(), [])

    def test_bad_options_and_missing_file(self):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "-", "--done-days=soon"], input=b"[]", capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 64)
        self.assertNotIn("Traceback", p.stderr.decode())
        p = subprocess.run([sys.executable, "-I", SCRIPT, os.path.join(self.tmp.name, "missing.json")], capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("cannot read", p.stderr.decode())
        p = subprocess.run([sys.executable, "-I", SCRIPT, "-"], input=b"\xff\xfe[]", capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("Traceback", p.stderr.decode())

    def test_bad_input_exits_2(self):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "-"], input=b"not json", capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("not JSON", p.stderr.decode())
        self.assertEqual(Deck.state.get("log", []), [])


if __name__ == "__main__":
    unittest.main()
