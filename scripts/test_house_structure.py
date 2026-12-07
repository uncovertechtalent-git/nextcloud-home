"""Tests for house-structure.py against a fake occ and a small stateful fake of WebDAV/CalDAV.

Run:  python3 -m unittest scripts/test_house_structure.py
No network, no Nextcloud, no docker needed.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "house-structure.py")

FAKE_OCC = r'''
import json, sys
path, args = sys.argv[1], sys.argv[2:]
st = json.load(open(path))
st.setdefault("log", []).append(args)
cmd = args[0]
def table(header, rows):
    out = ["+---+", "| " + " | ".join(header) + " |", "+---+"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    print("\n".join(out + ["+---+"]))
if cmd == "groupfolders:list":
    # shape of groupfolders 23: mountPoint, and groups as objects with a permissions bitmask
    print(json.dumps([{"id": i, "mountPoint": f["name"], "groups": {g: {"displayName": g, "permissions": 31, "type": "group"} for g in f["groups"]}}
                      for i, f in enumerate(st["folders"], 1)]))
elif cmd == "groupfolders:create":
    st["folders"].append({"name": args[1], "groups": {}})
    print(len(st["folders"]))
elif cmd == "groupfolders:group":
    st["folders"][int(args[1]) - 1]["groups"][args[2]] = args[3:]
elif cmd == "dav:list-calendars":
    table(["URI", "Displayname"], [[c, c] for c in st["calendars"]])
elif cmd == "dav:create-calendar":
    st["calendars"].append(args[2])
elif cmd == "dav:list-addressbooks":
    table(["Database ID", "URI"], [[b, b] for b in st["books"]])
elif cmd == "dav:create-addressbook":
    st["books"].append(args[2])
elif cmd == "dav:list-subscriptions":
    table(["ID", "Displayname", "URL"], [[str(i), n, u] for i, (n, u) in enumerate(st["subs"], 1)])
elif cmd == "dav:create-subscription":
    st["subs"].append([args[2], args[3]])
else:
    print("unknown " + cmd, file=sys.stderr); sys.exit(1)
json.dump(st, open(path, "w"))
'''


class Dav(BaseHTTPRequestHandler):
    state = {}

    def log_message(self, *a):
        pass

    def _send(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n).decode() if n else ""

    def do_PROPFIND(self):
        self._body()
        st, p = Dav.state, self.path.rstrip("/")
        if p.startswith("/remote.php/dav/files/agent/"):
            return self._send(207 if p[len("/remote.php/dav/files/agent/"):] in st["dirs"] else 404, b"<d:multistatus/>")
        if p == "/remote.php/dav/calendars/agent/agents":
            if not st["calendar"]:
                return self._send(404)
            inv = "".join("<oc:user><d:href>principal:principals/groups/%s</d:href></oc:user>" % g for g in st["shares"])
            return self._send(207, ("<d:multistatus><oc:invite>%s</oc:invite></d:multistatus>" % inv).encode())
        self._send(404)

    def do_MKCOL(self):
        p = self.path.rstrip("/")[len("/remote.php/dav/files/agent/"):]
        if p in Dav.state["dirs"]:
            return self._send(405)
        Dav.state["dirs"].append(p)
        self._send(201)

    def do_MKCALENDAR(self):
        Dav.state["calendar"] = re.search(r"<d:displayname>(.*?)</d:displayname>", self._body()).group(1)
        self._send(201)

    def do_POST(self):
        Dav.state["shares"].append(re.search(r"principals/groups/([^<]+)<", self._body()).group(1))
        self._send(200)


class HouseStructure(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Dav)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.pw = os.path.join(cls.tmp.name, "pw")
        with open(cls.pw, "w") as f:
            f.write("not-a-real-password\n")
        cls.occ = os.path.join(cls.tmp.name, "fake_occ.py")
        with open(cls.occ, "w") as f:
            f.write(FAKE_OCC)
        cls.occ_state = os.path.join(cls.tmp.name, "occ.json")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def set_state(self, occ_state, dav_state):
        with open(self.occ_state, "w") as f:
            json.dump(occ_state, f)
        Dav.state = dav_state

    def occ_now(self):
        with open(self.occ_state) as f:
            return json.load(f)

    def run_cli(self, *args):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw,
                   NC_OCC="%s -I %s %s" % (sys.executable, self.occ, self.occ_state))
        p = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, env=env, timeout=60)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def empty(self):
        self.set_state({"folders": [], "calendars": ["personal"], "books": ["contacts"], "subs": []},
                       {"dirs": [], "calendar": None, "shares": []})

    def test_dry_run_changes_nothing(self):
        self.empty()
        rc, out, err = self.run_cli("--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("would create group folder Agents", out)
        self.assertIn("would agent: create calendar Agents", out)
        st = self.occ_now()
        self.assertEqual(st["folders"], [])
        self.assertEqual(st["calendars"], ["personal"])
        self.assertFalse(any(a[0].startswith(("groupfolders:create", "groupfolders:group", "dav:create")) for a in st["log"]))
        self.assertEqual(Dav.state, {"dirs": [], "calendar": None, "shares": []})

    def test_create_then_idempotent(self):
        self.empty()
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        st = self.occ_now()
        self.assertEqual([f["name"] for f in st["folders"]], ["House", "UTT", "Agents", "Migration"])
        self.assertEqual(st["folders"][2]["groups"], {"admin": ["read", "write", "share", "delete"], "agents": ["read", "write", "delete"]})
        self.assertEqual(st["calendars"], ["personal", "UTT"])
        self.assertEqual(st["books"], ["contacts", "UTT"])
        self.assertEqual(st["subs"][0][0], "Holidays in Germany")
        self.assertEqual(Dav.state["dirs"], ["Agents", "Agents/in", "Agents/out"])
        self.assertEqual(Dav.state["calendar"], "Agents")
        self.assertEqual(Dav.state["shares"], ["admin"])
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "nothing to do")
        self.assertEqual(len(self.occ_now()["folders"]), 4)
        self.assertEqual(Dav.state["shares"], ["admin"])

    def test_adds_only_missing_group_and_keeps_existing_permissions(self):
        self.set_state({"folders": [{"name": "Agents", "groups": {"admin": ["read"]}}], "calendars": ["personal", "UTT"],
                        "books": ["contacts", "UTT"], "subs": [["Holidays in Germany", "x"]]},
                       {"dirs": ["Agents", "Agents/in", "Agents/out"], "calendar": "Agents", "shares": ["admin"]})
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        agents = self.occ_now()["folders"][0]
        self.assertEqual(agents["groups"]["admin"], ["read"])
        self.assertEqual(agents["groups"]["agents"], ["read", "write", "delete"])
        self.assertNotIn("calendar", out)

    def test_occ_failure_exits_2(self):
        self.empty()
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw, NC_OCC="false")
        p = subprocess.run([sys.executable, "-I", SCRIPT], capture_output=True, env=env, timeout=60)
        self.assertEqual(p.returncode, 2)
        self.assertIn("occ groupfolders:list --output=json failed", p.stderr.decode())


if __name__ == "__main__":
    unittest.main()
