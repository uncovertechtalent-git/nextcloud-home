"""Tests for house-room.py against a small stateful fake of the Talk API.

Run:  python3 -m unittest scripts/test_house_room.py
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

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "house-room.py")
R = "/ocs/v2.php/apps/spreed/api/v4/room"


class Talk(BaseHTTPRequestHandler):
    state = {}

    def log_message(self, *a):
        pass

    def _send(self, data, code=200):
        body = json.dumps({"ocs": {"data": data}}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else {}
        st, p = Talk.state, self.path
        if p == R + "?format=json" and self.command == "GET":
            return self._send([{"token": "tok", "displayName": t, "type": 2} for t in st["rooms"]])
        if p == R + "?format=json" and self.command == "POST":
            st["rooms"].append(body["roomName"])
            st["members"] = []
            return self._send({"token": "tok"}, 201)
        if p == R + "/tok/participants?format=json":
            if self.command == "GET":
                return self._send([{"actorType": t, "actorId": n_} for t, n_ in st["members"]])
            st["members"].append((body["source"], body["newParticipant"]))
            return self._send([])
        return self._send({}, 404)

    do_GET = do_POST = _handle


class HouseRoomTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Talk)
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
        Talk.state = {"rooms": [], "members": []}
        rc, out, err = self.run_cli("--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("would create room House", out)
        self.assertEqual(Talk.state["rooms"], [])
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        self.assertEqual(Talk.state["rooms"], ["House"])
        self.assertEqual(Talk.state["members"], [("groups", "house"), ("groups", "admin")])
        rc, out, err = self.run_cli()
        self.assertIn("nothing to do", out)
        self.assertEqual(len(Talk.state["members"]), 2)

    def test_invites_only_missing_group(self):
        Talk.state = {"rooms": ["House"], "members": [("groups", "house")]}
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        self.assertEqual(Talk.state["members"], [("groups", "house"), ("groups", "admin")])
        self.assertNotIn("create room", out)


if __name__ == "__main__":
    unittest.main()
