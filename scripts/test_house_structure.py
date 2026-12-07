"""Tests for house-structure.py against a fake occ and a small stateful fake of WebDAV/CalDAV.

Run:  python3 -m unittest scripts/test_house_structure.py
No network, no Nextcloud, no docker needed. The fake occ prints the table headers and column
order of Nextcloud 35 (copied from the host on 2026-12-07); display names differ from URIs so
a test fails when the script reads the wrong column.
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
    if st.get("groups_as_list"):
        print(json.dumps([{"id": i, "mountPoint": f["name"], "groups": [{"group": g} for g in f["groups"]]}
                          for i, f in enumerate(st["folders"], 1)]))
    else:
        # groupfolders 23: mountPoint, and groups as objects with a permissions bitmask
        print(json.dumps([{"id": i, "mountPoint": f["name"], "groups": {g: {"displayName": g, "permissions": 31, "type": "group"} for g in f["groups"]}}
                          for i, f in enumerate(st["folders"], 1)]))
elif cmd == "groupfolders:create":
    st["folders"].append({"name": args[1], "groups": {}})
    print(len(st["folders"]))
elif cmd == "groupfolders:group":
    if not (st.get("drop_agents_grant") and args[2] == "agents"):
        st["folders"][int(args[1]) - 1]["groups"][args[2]] = args[3:]
elif cmd == "dav:list-calendars":
    table(["URI", "Displayname", "Owner principal", "Owner displayname", "Writable"],
          [[u, d, "principals/users/stefan", "Stefan", "x"] for u, d in st["calendars"]])
elif cmd == "dav:create-calendar":
    st["calendars"].append([args[2], args[2] + " (display)"])
elif cmd == "dav:list-addressbooks":
    # the real header has six cells and the rows start with the URI under "Database ID"
    table(["Database ID", "URI", "Displayname", "Owner principal", "Owner displayname", "Writable"],
          [[u, d, "principals/users/stefan", "Stefan", "x", ""] for u, d in st["books"]])
elif cmd == "dav:create-addressbook":
    st["books"].append([args[2], args[2] + " (display)"])
elif cmd == "dav:list-subscriptions":
    table(["URI", "Displayname", "Refresh rate", "Source"], [[n, n, "P1D (default)", u] for n, u in st["subs"]])
elif cmd == "dav:create-subscription":
    st["subs"].append([args[2], args[3]])
else:
    print("unknown " + cmd, file=sys.stderr); sys.exit(1)
json.dump(st, open(path, "w"))
'''

FILES = "/remote.php/dav/files/agent/"


class Dav(BaseHTTPRequestHandler):
    state = {}
    occ_state = None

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

    @classmethod
    def agents_mounted(cls):
        with open(cls.occ_state) as f:
            occ = json.load(f)
        return any(x["name"] == "Agents" and "agents" in x["groups"] for x in occ["folders"])

    def do_PROPFIND(self):
        self._body()
        st, p = Dav.state, self.path.rstrip("/")
        if p.startswith(FILES):
            rel = p[len(FILES):]
            if rel == "Agents":
                if Dav.agents_mounted():
                    return self._send(207, b"<d:multistatus><nc:mount-type>group</nc:mount-type></d:multistatus>")
                if st.get("private_agents"):
                    return self._send(207, b"<d:multistatus><nc:mount-type></nc:mount-type></d:multistatus>")
                return self._send(404)
            return self._send(207 if rel in st["dirs"] else 404, b"<d:multistatus/>")
        if p == "/remote.php/dav/calendars/agent/agents":
            if not st["calendar"]:
                return self._send(404)
            inv = "".join("<oc:user><d:href>principal:principals/groups/%s</d:href></oc:user>" % g for g in st["shares"])
            return self._send(207, ("<d:multistatus><oc:invite>%s</oc:invite></d:multistatus>" % inv).encode())
        self._send(404)

    def do_MKCOL(self):
        rel = self.path.rstrip("/")[len(FILES):]
        if rel == "Agents":
            Dav.state["private_mkcol"] = True
            return self._send(201)
        if rel.startswith("Agents/") and not Dav.agents_mounted():
            return self._send(409)
        if rel in Dav.state["dirs"]:
            return self._send(405)
        Dav.state["dirs"].append(rel)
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
        Dav.occ_state = cls.occ_state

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

    def run_cli(self, *args, occ_cmd=None):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw,
                   NC_OCC=occ_cmd or "%s -I %s %s" % (sys.executable, self.occ, self.occ_state))
        p = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, env=env, timeout=60)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def empty(self, **flags):
        occ = {"folders": [], "calendars": [["personal", "Personal"]], "books": [["contacts", "Contacts"]], "subs": []}
        occ.update(flags)
        self.set_state(occ, {"dirs": [], "calendar": None, "shares": []})

    def writes(self):
        return [a for a in self.occ_now()["log"] if a[0] in ("groupfolders:create", "groupfolders:group") or a[0].startswith("dav:create")]

    def test_dry_run_changes_nothing(self):
        self.empty()
        rc, out, err = self.run_cli("--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("would create group folder Agents", out)
        self.assertIn("would agent: make folder Agents/in", out)
        self.assertIn("would agent: create calendar Agents", out)
        self.assertEqual(self.writes(), [])
        self.assertEqual(Dav.state, {"dirs": [], "calendar": None, "shares": []})

    def test_create_then_idempotent(self):
        self.empty()
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        st = self.occ_now()
        self.assertEqual([f["name"] for f in st["folders"]], ["House", "UTT", "Agents", "Migration"])
        self.assertEqual(st["folders"][2]["groups"], {"admin": ["read", "write", "share", "delete"], "agents": ["read", "write", "delete"]})
        self.assertEqual(st["calendars"][1], ["UTT", "UTT (display)"])
        self.assertEqual(st["books"][1], ["UTT", "UTT (display)"])
        self.assertEqual(st["subs"][0][0], "Holidays in Germany")
        self.assertEqual(Dav.state["dirs"], ["Agents/in", "Agents/out"])
        self.assertNotIn("private_mkcol", Dav.state)
        self.assertEqual(Dav.state["calendar"], "Agents")
        self.assertEqual(Dav.state["shares"], ["admin"])
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "nothing to do")
        self.assertEqual(len(self.occ_now()["folders"]), 4)
        self.assertEqual(Dav.state["shares"], ["admin"])

    def test_adds_only_missing_group_and_keeps_existing_permissions(self):
        self.set_state({"folders": [{"name": "Agents", "groups": {"admin": ["read"]}}],
                        "calendars": [["personal", "Personal"], ["UTT", "UTT"]], "books": [["contacts", "Contacts"], ["UTT", "UTT"]],
                        "subs": [["Holidays in Germany", "x"]]},
                       {"dirs": ["Agents/in", "Agents/out"], "calendar": "Agents", "shares": ["admin"]})
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        agents = self.occ_now()["folders"][0]
        self.assertEqual(agents["groups"]["admin"], ["read"])
        self.assertEqual(agents["groups"]["agents"], ["read", "write", "delete"])
        self.assertNotIn("calendar", out)

    def test_agent_without_the_group_folder_stops_before_mkcol(self):
        self.empty(drop_agents_grant=True)
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 2)
        self.assertIn("does not see the Agents group folder", err)
        self.assertNotIn("private_mkcol", Dav.state)
        self.assertEqual(Dav.state["dirs"], [])

    def test_private_agents_folder_in_the_agent_home_is_refused(self):
        self.set_state({"folders": [{"name": n, "groups": {"admin": ["read"]}} for n in ("House", "UTT", "Agents", "Migration")],
                        "calendars": [["personal", "Personal"], ["UTT", "UTT"]], "books": [["contacts", "Contacts"], ["UTT", "UTT"]],
                        "subs": [["Holidays in Germany", "x"]], "drop_agents_grant": True},
                       {"dirs": [], "calendar": None, "shares": [], "private_agents": True})
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 2)
        self.assertIn("is not the group folder", err)
        self.assertEqual(Dav.state["dirs"], [])

    def test_unknown_groupfolders_shape_fails_closed(self):
        self.set_state({"folders": [{"name": "Agents", "groups": {"admin": ["read"], "agents": ["read"]}}], "groups_as_list": True,
                        "calendars": [["personal", "Personal"]], "books": [["contacts", "Contacts"]], "subs": []},
                       {"dirs": [], "calendar": None, "shares": []})
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 2)
        self.assertIn("unexpected groupfolders:list shape", err)
        self.assertEqual(self.writes(), [])

    def test_dry_run_when_agents_exists_without_the_agents_grant(self):
        self.set_state({"folders": [{"name": n, "groups": {"admin": ["read"]}} for n in ("House", "UTT", "Agents", "Migration")],
                        "calendars": [["personal", "Personal"], ["UTT", "UTT"]], "books": [["contacts", "Contacts"], ["UTT", "UTT"]],
                        "subs": [["Holidays in Germany", "x"]]},
                       {"dirs": [], "calendar": "Agents", "shares": ["admin"]})
        rc, out, err = self.run_cli("--dry-run")
        self.assertEqual(rc, 0, err)
        self.assertIn("would give group agents read+write+delete on Agents", out)
        self.assertIn("would agent: make folder Agents/in", out)
        self.assertEqual(self.writes(), [])

    def test_failed_write_is_not_reported_as_done(self):
        self.empty()
        fail_on_group = os.path.join(self.tmp.name, "occ_fail_group.py")
        with open(fail_on_group, "w") as f:
            f.write(FAKE_OCC.replace('elif cmd == "groupfolders:group":', 'elif cmd == "groupfolders:group" and args[2] == "agents":\n    sys.exit(4)\nelif cmd == "groupfolders:group":'))
        rc, out, err = self.run_cli(occ_cmd="%s -I %s %s" % (sys.executable, fail_on_group, self.occ_state))
        self.assertEqual(rc, 2)
        self.assertIn("did give group admin read+write+share+delete on Agents", out)
        self.assertNotIn("on Agents\ndid give group agents", out)
        self.assertNotIn("did give group agents", out)
        self.assertIn("occ groupfolders:group", err)

    def test_occ_failure_exits_2(self):
        self.empty()
        rc, out, err = self.run_cli(occ_cmd="false")
        self.assertEqual(rc, 2)
        self.assertIn("occ groupfolders:list --output=json failed", err)


if __name__ == "__main__":
    unittest.main()
