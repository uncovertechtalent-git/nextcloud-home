"""Tests for house-structure.py against a fake occ and a small stateful fake of WebDAV/CalDAV.

Run:  python3 -m unittest scripts/test_house_structure.py
No network, no Nextcloud, no docker needed. The fake occ prints the table headers and column
order of Nextcloud 35 (copied from the host on 2026-12-07); display names differ from URIs so
a test fails when the script reads the wrong column.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "house-structure.py")

FAKE_OCC = r'''
import json, os, sys
path, args = sys.argv[1], sys.argv[2:]
st = json.load(open(path))
st.setdefault("log", []).append(args)
cmd = args[0]
def table(header, rows):
    out = ["+---+", "| " + " | ".join(header) + " |", "+---+"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    print("\n".join(out + ["+---+"]))
if cmd == "group:list":
    print(json.dumps(st.setdefault("groups", {"admin": ["admin"], "house": ["alice"], "agents": ["agent"]})))
elif cmd == "group:add":
    st["groups"][args[-1]] = []
    st.setdefault("display", {})[args[-1]] = args[2]
elif cmd == "group:adduser":
    st["groups"][args[1]].append(args[2])
elif cmd == "config:system:get":
    print(st["datadir"])
elif cmd == "groupfolders:scan":
    if not st.get("no_storage"):
        os.makedirs("%s/__groupfolders/%s/files" % (st["datadir"], args[1]), exist_ok=True)
elif cmd == "groupfolders:list":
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
          [[u, d, "principals/users/alice", "Alice", "x"] for u, d in st["calendars"]])
elif cmd == "dav:create-calendar":
    st["calendars"].append([args[2], args[2] + " (display)"])
elif cmd == "dav:list-addressbooks":
    # the real header has six cells and the rows start with the URI under "Database ID"
    table(["Database ID", "URI", "Displayname", "Owner principal", "Owner displayname", "Writable"],
          [[u, d, "principals/users/alice", "Alice", "x", ""] for u, d in st["books"]])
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
EXAMPLE = os.path.join(os.path.dirname(SCRIPT), os.pardir, "house-structure.example.json")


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
        datadir = os.path.join(self.tmp.name, "data")
        shutil.rmtree(datadir, ignore_errors=True)
        occ_state.setdefault("datadir", datadir)
        for i, _ in enumerate(occ_state["folders"], 1):
            os.makedirs("%s/__groupfolders/%d/files" % (datadir, i))
        with open(self.occ_state, "w") as f:
            json.dump(occ_state, f)
        Dav.state = dav_state

    def occ_now(self):
        with open(self.occ_state) as f:
            return json.load(f)

    def run_cli(self, *args, occ_cmd=None, config=None, config_text=None):
        path = os.path.join(self.tmp.name, "house-structure.json")
        with open(EXAMPLE) as f:
            text = f.read()
        if config is not None:
            text = json.dumps(config)
        with open(path, "w") as f:
            f.write(text if config_text is None else config_text)
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw,
                   NC_OCC=occ_cmd or "%s -I %s %s" % (sys.executable, self.occ, self.occ_state),
                   NC_EXEC="env", NC_STRUCTURE_CONFIG=path)
        p = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, env=env, timeout=60)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def empty(self, **flags):
        occ = {"folders": [], "calendars": [["personal", "Personal"]], "books": [["contacts", "Contacts"]], "subs": []}
        occ.update(flags)
        self.set_state(occ, {"dirs": [], "calendar": None, "shares": []})

    def writes(self):
        return [a for a in self.occ_now()["log"] if a[0] in ("groupfolders:create", "groupfolders:group", "group:add", "group:adduser") or a[0].startswith("dav:create")]

    def storage(self, fid, rel=""):
        return os.path.join(self.tmp.name, "data", "__groupfolders", str(fid), "files", rel)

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
        self.assertEqual([f["name"] for f in st["folders"]], ["House", "Company", "Agents", "Migration", "Finance"])
        self.assertEqual(st["folders"][2]["groups"], {"admin": ["read", "write", "share", "delete"], "agents": ["read", "write", "delete"]})
        # the agent reaches House, Migration and Finance through group agents, without admin rights
        for i in (0, 3, 4):
            self.assertEqual(st["folders"][i]["groups"]["agents"], ["read", "write", "delete"], st["folders"][i]["name"])
        self.assertEqual(st["calendars"][1], ["Company", "Company (display)"])
        self.assertEqual(st["books"][1], ["Company", "Company (display)"])
        self.assertEqual(st["subs"][0][0], "Holidays in Germany")
        self.assertEqual((st["groups"]["hr"], st["display"]["hr"]), (["alice"], "HR"))
        self.assertTrue(os.path.isdir(self.storage(2, "Training/Interviewing")))
        self.assertTrue(os.path.isdir(self.storage(2, "Decks")))
        self.assertEqual(Dav.state["dirs"], ["Agents/in", "Agents/out"])
        self.assertNotIn("private_mkcol", Dav.state)
        self.assertEqual(Dav.state["calendar"], "Agents")
        self.assertEqual(Dav.state["shares"], ["admin"])
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "nothing to do")
        self.assertEqual(len(self.occ_now()["folders"]), 5)
        self.assertEqual(Dav.state["shares"], ["admin"])

    def test_adds_only_missing_group_and_keeps_existing_permissions(self):
        self.set_state({"folders": [{"name": "Agents", "groups": {"admin": ["read"]}}],
                        "calendars": [["personal", "Personal"], ["Company", "Company"]], "books": [["contacts", "Contacts"], ["Company", "Company"]],
                        "subs": [["Holidays in Germany", "x"]], "groups": {"hr": ["alice"]}},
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
        self.set_state({"folders": [{"name": n, "groups": {"admin": ["read"]}} for n in ("House", "Company", "Agents", "Migration")],
                        "calendars": [["personal", "Personal"], ["Company", "Company"]], "books": [["contacts", "Contacts"], ["Company", "Company"]],
                        "subs": [["Holidays in Germany", "x"]], "groups": {"hr": ["alice"]}, "drop_agents_grant": True},
                       {"dirs": [], "calendar": None, "shares": [], "private_agents": True})
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 2)
        self.assertIn("is not the group folder", err)
        self.assertEqual(Dav.state["dirs"], [])

    def test_unknown_groupfolders_shape_fails_closed(self):
        self.set_state({"folders": [{"name": "Agents", "groups": {"admin": ["read"], "agents": ["read"]}}], "groups_as_list": True, "groups": {"hr": ["alice"]},
                        "calendars": [["personal", "Personal"]], "books": [["contacts", "Contacts"]], "subs": []},
                       {"dirs": [], "calendar": None, "shares": []})
        rc, out, err = self.run_cli()
        self.assertEqual(rc, 2)
        self.assertIn("unexpected groupfolders:list shape", err)
        self.assertEqual(self.writes(), [])

    def test_dry_run_when_agents_exists_without_the_agents_grant(self):
        self.set_state({"folders": [{"name": n, "groups": {"admin": ["read"]}} for n in ("House", "Company", "Agents", "Migration")],
                        "calendars": [["personal", "Personal"], ["Company", "Company"]], "books": [["contacts", "Contacts"], ["Company", "Company"]],
                        "subs": [["Holidays in Germany", "x"]], "groups": {"hr": ["alice"]}},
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
        self.assertIn("did give group admin read+write+share+delete on House", out)  # agents first meets House
        self.assertNotIn("did give group agents", out)
        self.assertIn("occ groupfolders:group", err)

    def only_dirs(self):
        return {"group_folders": [{"name": "Company", "groups": {"admin": ["read"]}, "dirs": ["Decks", "A b/c"]}]}

    def existing_company(self, **flags):
        occ = {"folders": [{"name": "Company", "groups": {"admin": ["read"]}}], "calendars": [], "books": [], "subs": []}
        occ.update(flags)
        self.set_state(occ, {"dirs": [], "calendar": None, "shares": []})

    def test_missing_dirs_only_then_one_scan(self):
        self.existing_company()
        os.makedirs(self.storage(1, "Decks"))
        rc, out, err = self.run_cli(config=self.only_dirs())
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "did make folder Company/A b/c")
        self.assertTrue(os.path.isdir(self.storage(1, "A b/c")))
        self.assertEqual([a for a in self.occ_now()["log"] if a[0] == "groupfolders:scan"], [["groupfolders:scan", "1"]])

    def test_scans_again_when_every_dir_is_on_disk(self):
        self.existing_company()
        os.makedirs(self.storage(1, "Decks"))
        os.makedirs(self.storage(1, "A b/c"))
        rc, out, err = self.run_cli(config=self.only_dirs())
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "nothing to do")
        self.assertIn(["groupfolders:scan", "1"], self.occ_now()["log"])

    def test_dry_run_makes_no_dirs(self):
        self.existing_company()
        rc, out, err = self.run_cli("--dry-run", config=self.only_dirs())
        self.assertEqual(rc, 0, err)
        self.assertIn("would make folder Company/Decks", out)
        self.assertFalse(os.path.exists(self.storage(1, "Decks")))
        self.assertNotIn("groupfolders:scan", [a[0] for a in self.occ_now()["log"]])

    def test_unknown_storage_layout_makes_nothing(self):
        self.existing_company(no_storage=True)
        shutil.rmtree(self.storage(1))
        rc, out, err = self.run_cli(config=self.only_dirs())
        self.assertEqual(rc, 2)
        self.assertIn("no storage folder", err)
        self.assertFalse(os.path.exists(self.storage(1)))

    def test_adds_only_the_missing_member(self):
        self.set_state({"folders": [], "calendars": [], "books": [], "subs": [], "groups": {"hr": ["bob"]}},
                       {"dirs": [], "calendar": None, "shares": []})
        rc, out, err = self.run_cli(config={"groups": [{"id": "hr", "members": ["alice", "bob"]}]})
        self.assertEqual(rc, 0, err)
        self.assertEqual(out.strip(), "did add alice to group hr")
        self.assertEqual(self.occ_now()["groups"]["hr"], ["bob", "alice"])

    def test_bad_config_exits_2_before_any_call(self):
        bad = [{"groups": [{"id": "admin", "members": ["alice"]}]},
               {"group_folder": []},
               {"group_folders": [{"name": "X", "groups": {"admin": ["all"]}}]},
               {"group_folders": [{"name": "X", "groups": {"admin": ["read"]}, "dirs": ["../up"]}]},
               {"group_folders": [{"name": "X", "groups": {"admin": ["read"]}, "dirs": ["/etc"]}]},
               {"agent_dirs": ["Agents"]},
               {"user_calendars": [["alice"]]},
               {"groups": [{"id": "-x"}]},
               {"groups": [{"id": "house", "members": ["alice"]}]},
               {"groups": [{"id": "agents"}]},
               []]
        for cfg in bad:
            self.empty()
            rc, out, err = self.run_cli(config=cfg)
            self.assertEqual(rc, 2, cfg)
            self.assertIn("bad config", err)
            self.assertNotIn("Traceback", err)
            self.assertNotIn("log", self.occ_now())

    def test_config_that_is_not_json(self):
        self.empty()
        rc, out, err = self.run_cli(config_text="{nope")
        self.assertEqual(rc, 2)
        self.assertIn("is not valid JSON", err)

    def test_missing_docker_exits_2(self):
        self.empty()
        rc, out, err = self.run_cli(occ_cmd="/nonexistent/docker")
        self.assertEqual(rc, 2)
        self.assertIn("could not start", err)
        self.assertNotIn("Traceback", err)

    def test_non_json_output_exits_2(self):
        self.empty()
        rc, out, err = self.run_cli(occ_cmd="echo Nextcloud is in maintenance mode")
        self.assertEqual(rc, 2)
        self.assertIn("did not print JSON", err)
        self.assertNotIn("Traceback", err)

    def test_timeout_exits_2(self):
        # In process: the 120 s limit is too long to wait for.
        spec = importlib.util.spec_from_file_location("house_structure", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with mock.patch.object(mod.subprocess, "run", side_effect=subprocess.TimeoutExpired("docker", 120)):
            with self.assertRaises(mod.ncctl.Fail) as cm:
                mod.occ("group:list")
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("timed out", str(cm.exception))

    def test_occ_failure_exits_2(self):
        self.empty()
        rc, out, err = self.run_cli(occ_cmd="false")
        self.assertEqual(rc, 2)
        self.assertIn("occ group:list --limit=10000 --output=json failed", err)


if __name__ == "__main__":
    unittest.main()
