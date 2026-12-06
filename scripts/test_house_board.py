"""Tests for house-board.py against a small stateful fake of the Deck API.

Run:  python3 -m unittest scripts/test_house_board.py
No network, no Nextcloud needed.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "house-board.py")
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
        st, p = Deck.state, self.path
        if p == D + "/boards" and self.command == "GET":
            return self._send([{"id": 1, "title": t, "archived": False} for t in st["boards"]])
        if p == D + "/boards" and self.command == "POST":
            st["boards"] = [body["title"]]
            st.update(stacks=[], labels=[], acl=[])
            return self._send({"id": 1, "title": body["title"]})
        if p == D + "/boards/1" and self.command == "GET":
            return self._send({"id": 1, "labels": [{"title": t} for t in st["labels"]],
                               "acl": [{"type": t, "participant": {"primaryKey": n_, "type": t}} for t, n_ in st["acl"]]})
        if p == D + "/boards/1/stacks":
            if self.command == "GET":
                return self._send([{"id": i + 1, "title": t, "cards": []} for i, t in enumerate(st["stacks"])])
            st["stacks"].append(body["title"])
            return self._send({"id": len(st["stacks"])})
        if p == D + "/boards/1/labels":
            st["labels"].append(body["title"])
            return self._send({"id": 1})
        if p == D + "/boards/1/acl":
            st["acl"].append((body["type"], body["participant"]))
            return self._send({"id": 1})
        return self._send({}, 404)

    do_GET = do_POST = _handle


class HouseBoardTest(unittest.TestCase):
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

    def run_cli(self, *args):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw)
        p = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, env=env, timeout=30)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def test_create_then_idempotent(self):
        Deck.state = {"boards": [], "stacks": [], "labels": [], "acl": []}
        rc, out, err = self.run_cli("--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("would create board House", out)
        self.assertEqual(Deck.state["boards"], [])
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        self.assertEqual(Deck.state["stacks"], ["Inbox", "To do", "Doing", "Waiting", "Done"])
        self.assertEqual(Deck.state["labels"], ["infra", "network", "security", "agents", "home"])
        self.assertEqual(Deck.state["acl"], [(1, "house"), (1, "admin")])
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        self.assertIn("nothing to do", out)
        self.assertEqual(len(Deck.state["stacks"]), 5)

    def test_adds_only_what_is_missing(self):
        Deck.state = {"boards": ["House"], "stacks": ["Inbox", "Done"], "labels": ["infra"], "acl": [(1, "house")]}
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        self.assertEqual(Deck.state["stacks"], ["Inbox", "Done", "To do", "Doing", "Waiting"])
        self.assertEqual(Deck.state["acl"], [(1, "house"), (1, "admin")])
        self.assertNotIn("create board", out)


if __name__ == "__main__":
    unittest.main()
