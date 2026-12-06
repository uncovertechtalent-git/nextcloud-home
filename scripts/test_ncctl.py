"""Tests for ncctl against a fake Nextcloud.

Run:  python3 -m unittest scripts/test_ncctl.py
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

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ncctl")
SECRET = "test-app-password-not-real"
PROPFIND = """<?xml version="1.0"?><d:multistatus xmlns:d="DAV:">
<d:response><d:href>/remote.php/dav/files/agent/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>
<d:response><d:href>/remote.php/dav/files/agent/Reports/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>
<d:response><d:href>/remote.php/dav/files/agent/a%20note.txt</d:href><d:propstat><d:prop><d:resourcetype/></d:prop></d:propstat></d:response>
</d:multistatus>"""


class Fake(BaseHTTPRequestHandler):
    log = []
    files = {}

    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        Fake.log.append((self.command, self.path, body, dict(self.headers)))
        if self.headers.get("Authorization", "").split(" ")[-1] == "":
            return self._send(401, b"{}")
        p = self.path
        if p == "/boom":
            return self._send(500, b"server exploded")
        if self.command == "PROPFIND":
            return self._send(207, PROPFIND.encode(), "application/xml")
        if self.command == "MKCOL":
            return self._send(405 if "Reports" in p else 201)
        if self.command == "PUT":
            Fake.files[p] = body
            return self._send(201)
        if self.command == "GET" and p.startswith("/remote.php/dav/files/agent/"):
            return self._send(200, Fake.files.get(p, b"hello"), "text/plain")
        if self.command in ("MOVE", "DELETE"):
            return self._send(201 if self.command == "MOVE" else 204)
        if p.startswith("/ocs/v2.php/cloud/user"):
            return self._send(200, json.dumps({"ocs": {"data": {"id": "agent", "displayname": "House agent", "groups": ["agents"], "quota": {"used": 5, "total": 100}}}}).encode())
        if p.startswith("/ocs/v2.php/apps/spreed/api/v4/room") and self.command == "GET" and "participants" not in p:
            return self._send(200, json.dumps({"ocs": {"data": [{"token": "abc", "displayName": "Talk updates", "unreadMessages": 2}]}}).encode())
        if p.startswith("/ocs/v2.php/apps/spreed/api/v4/room") and self.command == "POST" and p.endswith("participants?format=json"):
            return self._send(200, json.dumps({"ocs": {"data": []}}).encode())
        if p.startswith("/ocs/v2.php/apps/spreed/api/v4/room/abc/participants"):
            return self._send(200, json.dumps({"ocs": {"data": [{"actorId": "agent", "actorType": "users", "displayName": "House agent"}]}}).encode())
        if p.startswith("/ocs/v2.php/apps/spreed/api/v4/room") and self.command == "POST":
            return self._send(201, json.dumps({"ocs": {"data": {"token": "new1", "displayName": json.loads(body)["roomName"], "type": json.loads(body)["roomType"]}}}).encode())
        if "lookIntoFuture=1" in p and "lastKnownMessageId=9" in p:
            return self._send(304, b"")
        if p.startswith("/ocs/v2.php/apps/spreed/api/v1/chat/abc") and self.command == "POST":
            return self._send(201, json.dumps({"ocs": {"data": {"id": 7, "message": json.loads(body)["message"]}}}).encode())
        if p.startswith("/ocs/v2.php/apps/spreed/api/v1/chat/abc"):
            return self._send(200, json.dumps({"ocs": {"data": [{"id": 1, "actorId": "agent", "timestamp": 1, "message": "hi"}]}}).encode())
        if p == "/index.php/apps/deck/api/v1.0/boards" and self.command == "GET":
            return self._send(200, json.dumps([{"id": 1, "title": "House", "archived": False}]).encode())
        if p == "/index.php/apps/deck/api/v1.0/boards/1/stacks" and self.command == "GET":
            return self._send(200, json.dumps([{"id": 4, "title": "To do", "cards": [{"id": 9, "title": "x"}]}]).encode())
        if p == "/index.php/apps/deck/api/v1.0/boards" and self.command == "POST":
            return self._send(200, json.dumps({"id": 5, **json.loads(body)}).encode())
        if p in ("/index.php/apps/deck/api/v1.0/boards/1/stacks", "/index.php/apps/deck/api/v1.0/boards/1/labels", "/index.php/apps/deck/api/v1.0/boards/1/acl") and self.command == "POST":
            return self._send(200, json.dumps({"id": 6, **json.loads(body)}).encode())
        if p == "/index.php/apps/deck/api/v1.0/boards/1/stacks/4/cards":
            return self._send(200, json.dumps({"id": 10, **json.loads(body)}).encode())
        if p == "/index.php/apps/notes/api/v1/notes" and self.command == "GET":
            return self._send(200, json.dumps([{"id": 3, "title": "t", "category": "c"}]).encode())
        if p == "/index.php/apps/notes/api/v1/notes" and self.command == "POST":
            return self._send(200, json.dumps({"id": 4, **json.loads(body)}).encode())
        return self._send(404, b"{}")

    do_GET = do_POST = do_PUT = do_DELETE = do_PROPFIND = do_MKCOL = do_MOVE = _handle


class NcctlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.pw = os.path.join(cls.tmp.name, "pw")
        with open(cls.pw, "w") as f:
            f.write(SECRET + "\n")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def run_cli(self, *args, stdin=None, pw=None):
        Fake.log.clear()
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=pw or self.pw)
        p = subprocess.run([sys.executable, "-I", SCRIPT, *args], input=stdin, capture_output=True, env=env, timeout=30)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def test_secret_never_in_output_or_argv(self):
        rc, out, err = self.run_cli("whoami")
        self.assertEqual(rc, 0)
        self.assertNotIn(SECRET, out + err)
        self.assertIn("Basic", Fake.log[0][3]["Authorization"])

    def test_whoami(self):
        rc, out, _ = self.run_cli("whoami")
        self.assertEqual(json.loads(out)["groups"], ["agents"])

    def test_ls_skips_self_and_marks_dirs(self):
        rc, out, _ = self.run_cli("ls")
        self.assertEqual(out.split("\n")[:-1], ["Reports/", "a note.txt"])

    def test_put_creates_parents_and_encodes(self):
        rc, out, _ = self.run_cli("put", "-", "Reports/new dir/a b.txt", stdin=b"data")
        self.assertEqual(rc, 0)
        methods = [(m, p) for m, p, _, _ in Fake.log]
        self.assertIn(("MKCOL", "/remote.php/dav/files/agent/Reports"), methods)
        self.assertIn(("MKCOL", "/remote.php/dav/files/agent/Reports/new%20dir"), methods)
        self.assertIn(("PUT", "/remote.php/dav/files/agent/Reports/new%20dir/a%20b.txt"), methods)
        self.assertEqual(json.loads(out)["bytes"], 4)

    def test_get_stdout(self):
        rc, out, _ = self.run_cli("get", "x.txt")
        self.assertEqual(out, "hello")

    def test_dotdot_refused(self):
        rc, _, err = self.run_cli("get", "../admin/secret")
        self.assertEqual(rc, 1)
        self.assertEqual(Fake.log, [])

    def test_rm_root_refused(self):
        rc, _, err = self.run_cli("rm", "/")
        self.assertEqual(rc, 1)
        self.assertEqual(Fake.log, [])

    def test_mv_sets_destination(self):
        self.run_cli("mv", "a.txt", "b c.txt")
        m, p, _, h = Fake.log[0]
        self.assertEqual(m, "MOVE")
        self.assertTrue(h["Destination"].endswith("/remote.php/dav/files/agent/b%20c.txt"))
        self.assertEqual(h["Overwrite"], "F")

    def test_talk(self):
        rc, out, _ = self.run_cli("talk", "rooms")
        self.assertEqual(json.loads(out)[0]["token"], "abc")
        rc, out, _ = self.run_cli("talk", "send", "abc", "-", stdin="line one\nline two".encode())
        self.assertEqual(json.loads(out)["message"], "line one\nline two")
        rc, out, _ = self.run_cli("talk", "read", "abc", "5")
        self.assertIn("limit=5", Fake.log[0][1])
        self.assertIn("setReadMarker=0", Fake.log[0][1])

    def test_talk_after_and_rooms(self):
        rc, out, _ = self.run_cli("talk", "read", "abc", "--after", "9")
        self.assertEqual((rc, json.loads(out)), (0, []))
        self.assertIn("timeout=0", Fake.log[0][1])
        rc, out, _ = self.run_cli("talk", "read", "abc", "--after", "3")
        self.assertIn("lookIntoFuture=1", Fake.log[0][1])
        rc, out, _ = self.run_cli("talk", "room-create", "House")
        self.assertEqual(json.loads(out), {"token": "new1", "name": "House"})
        self.assertEqual(json.loads(Fake.log[0][2]), {"roomType": 2, "roomName": "House"})
        self.run_cli("talk", "invite", "abc", "group", "house")
        self.assertEqual(json.loads(Fake.log[0][2]), {"newParticipant": "house", "source": "groups"})
        rc, out, _ = self.run_cli("talk", "members", "abc")
        self.assertEqual(json.loads(out)[0]["id"], "agent")
        rc, _, _ = self.run_cli("talk", "invite", "abc", "team", "x")
        self.assertEqual(rc, 1)

    def test_talk_empty_refused(self):
        rc, _, _ = self.run_cli("talk", "send", "abc", "-", stdin=b"  \n")
        self.assertEqual(rc, 1)

    def test_deck(self):
        rc, out, _ = self.run_cli("deck", "boards")
        self.assertEqual(json.loads(out)[0]["title"], "House")
        rc, out, _ = self.run_cli("deck", "stacks", "1")
        self.assertEqual(json.loads(out)[0]["cards"][0]["id"], 9)
        rc, out, _ = self.run_cli("deck", "card", "1", "4", "Do it", "because")
        d = json.loads(out)
        self.assertEqual((d["title"], d["description"], d["type"]), ("Do it", "because", "plain"))

    def test_deck_card_by_stack_title(self):
        rc, out, _ = self.run_cli("deck", "card", "1", "to DO", "By title")
        self.assertEqual(rc, 0)
        self.assertEqual(Fake.log[-1][1], "/index.php/apps/deck/api/v1.0/boards/1/stacks/4/cards")
        rc, _, err = self.run_cli("deck", "card", "1", "nope", "x")
        self.assertEqual(rc, 1)

    def test_deck_admin_commands(self):
        rc, out, _ = self.run_cli("deck", "board-create", "House", "#0082c9")
        self.assertEqual(json.loads(Fake.log[0][2]), {"title": "House", "color": "0082c9"})
        self.run_cli("deck", "stack-create", "1", "Inbox", "2")
        self.assertEqual(json.loads(Fake.log[0][2]), {"title": "Inbox", "order": 2})
        self.run_cli("deck", "label-create", "1", "infra", "#31CC7C")
        self.assertEqual(json.loads(Fake.log[0][2]), {"title": "infra", "color": "31CC7C"})
        self.run_cli("deck", "share", "1", "group", "house", "edit")
        self.assertEqual(json.loads(Fake.log[0][2]), {"type": 1, "participant": "house", "permissionEdit": True, "permissionShare": False, "permissionManage": False})
        rc, _, _ = self.run_cli("deck", "share", "1", "team", "x")
        self.assertEqual(rc, 1)

    def test_notes(self):
        rc, out, _ = self.run_cli("notes", "add", "T", "body", "--category", "house")
        d = json.loads(out)
        self.assertEqual((d["title"], d["content"], d["category"]), ("T", "body", "house"))
        rc, out, _ = self.run_cli("notes", "list")
        self.assertEqual(json.loads(out)[0]["id"], 3)

    def test_server_error_exit_2(self):
        rc, _, err = self.run_cli("raw", "GET", "/boom")
        self.assertEqual(rc, 2)
        self.assertIn("HTTP 500", err)

    def test_missing_secret_file(self):
        rc, _, err = self.run_cli("whoami", pw="/nonexistent/pw")
        self.assertEqual(rc, 1)
        self.assertIn("cannot read the app password file", err)

    def test_unknown_command(self):
        rc, _, _ = self.run_cli("frobnicate")
        self.assertEqual(rc, 1)

    def test_help(self):
        rc, out, _ = self.run_cli("help")
        self.assertEqual(rc, 0)
        self.assertIn("ncctl whoami", out)

    def test_raw_headers_and_body(self):
        self.run_cli("raw", "PUT", "/remote.php/dav/files/agent/r.txt", "-H", "X-Test: 1", "--data-binary", "abc")
        m, p, body, h = Fake.log[0]
        self.assertEqual((m, body, h["X-Test"]), ("PUT", b"abc", "1"))


if __name__ == "__main__":
    unittest.main()
