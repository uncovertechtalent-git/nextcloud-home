#!/usr/bin/env python3
"""Create or complete the shared folders, calendars and address books of the house. Safe to run again.

Runs on the machine that hosts the stack. Group folders, and the calendars,
address books and calendar subscriptions of named users, are made with occ
(admin rights, through docker compose in the stack folder). The agent's own
folders and calendar are made through ncctl as the agent user. Everything is
looked up by name and only what is missing is added: it never deletes,
renames, unshares, or changes the permissions of anything that exists.

  scripts/house-structure.py            apply
  scripts/house-structure.py --dry-run  print what it would add

Change the constants below and run it again. NC_STACK names the stack folder
when the script runs from a copy elsewhere (default: the folder above this
one). NC_OCC (a command line, split on spaces) replaces the occ call, for tests.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("ncctl", os.path.join(HERE, "ncctl"))
_spec = importlib.util.spec_from_loader("ncctl", _loader)
ncctl = importlib.util.module_from_spec(_spec)
_loader.exec_module(ncctl)

ALL = ["read", "write", "share", "delete"]

# Group folders: mount point and the groups that get it, with their permissions.
GROUP_FOLDERS = [
    ("House", {"house": ALL, "admin": ALL}),          # shared household files
    ("UTT", {"admin": ALL}),                          # company files, moved from the Workspace Drive
    ("Agents", {"admin": ALL, "agents": ["read", "write", "delete"]}),  # exchange with the agents
    ("Migration", {"admin": ALL}),                    # landing place for exports from other platforms
]
# Folders the agent makes inside the group folders it can see.
AGENT_DIRS = ["Agents/in", "Agents/out"]
# Calendars and address books of users: (user, name). occ uses the name as URI and display name.
USER_CALENDARS = [("stefan", "UTT")]
USER_ADDRESSBOOKS = [("stefan", "UTT")]
# Read-only calendar subscriptions: (user, name, ics url).
USER_SUBSCRIPTIONS = [
    ("stefan", "Holidays in Germany", "https://www.thunderbird.net/media/caldata/autogen/GermanHolidays.ics"),
]
# The agent's own calendar: (uri, display name, groups that get read-write access).
AGENT_CALENDAR = ("agents", "Agents", ["admin"])

STACK = os.environ.get("NC_STACK") or os.path.dirname(HERE)


def occ(*args):
    cmd = os.environ.get("NC_OCC", "").split() or ["docker", "compose", "exec", "-T", "-u", "www-data", "app", "php", "occ"]
    p = subprocess.run(cmd + list(args), cwd=STACK, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if p.returncode != 0:
        raise ncctl.Fail("occ %s failed: %s" % (" ".join(args), (p.stderr or p.stdout).decode("utf-8", "replace")[:300]), 2)
    return p.stdout.decode("utf-8", "replace")


def table_first_column(text):
    """occ dav:list-* print a table; the first cell of each data row is the URI."""
    rows = [line for line in text.splitlines() if line.startswith("|")]
    return [r.strip("|").split("|")[0].strip() for r in rows[1:]]


def table_cells(text):
    rows = [line for line in text.splitlines() if line.startswith("|")]
    return [[c.strip() for c in r.strip("|").split("|")] for r in rows[1:]]


def group_folders(dry, actions):
    """Returns the mount points it creates or grants a group on (in a dry run: would)."""
    changed = set()
    raw = json.loads(occ("groupfolders:list", "--output=json") or "[]")
    folders = list(raw.values()) if isinstance(raw, dict) else raw
    by_name = {}
    for f in folders:
        # Fail closed on a shape this script does not know: a group read as missing would be
        # granted again, and groupfolders:group replaces the permissions of an existing grant.
        name = f.get("mountPoint") or f.get("mount_point") if isinstance(f, dict) else None
        if not name or not isinstance(f.get("groups") or {}, dict):
            raise ncctl.Fail("unexpected groupfolders:list shape (want mountPoint and a groups object): %s" % json.dumps(f)[:200], 2)
        by_name[name] = f
    for name, groups in GROUP_FOLDERS:
        f = by_name.get(name)
        if f is None:
            have, fid = {}, None
            if not dry:
                fid = occ("groupfolders:create", name).strip().split()[-1]
            actions.append("create group folder %s" % name)
            changed.add(name)
        else:
            fid, have = str(f.get("id")), f.get("groups") or {}
        for g, perms in groups.items():
            if g in have:
                continue
            if not dry:
                occ("groupfolders:group", fid, g, *perms)
            actions.append("give group %s %s on %s" % (g, "+".join(perms), name))
            changed.add(name)
    return changed


def user_collections(dry, actions):
    for user, name in USER_CALENDARS:
        if name not in table_first_column(occ("dav:list-calendars", user)):
            if not dry:
                occ("dav:create-calendar", user, name)
            actions.append("create calendar %s for %s" % (name, user))
    for user, name in USER_ADDRESSBOOKS:
        if name not in table_first_column(occ("dav:list-addressbooks", user)):
            if not dry:
                occ("dav:create-addressbook", user, name)
            actions.append("create address book %s for %s" % (name, user))
    for user, name, url in USER_SUBSCRIPTIONS:
        cells = table_cells(occ("dav:list-subscriptions", user))
        if not any(url in row or name in row for row in cells):
            if not dry:
                occ("dav:create-subscription", user, name, url)
            actions.append("subscribe %s to %s" % (user, name))


MOUNT_TYPE = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:nc="http://nextcloud.org/ns">'
              '<d:prop><nc:mount-type/></d:prop></d:propfind>')


def agent_sees_group_folder(top):
    """True when the agent sees TOP as a group folder mount; False when it does not see TOP at all."""
    status, data = ncctl.request("PROPFIND", ncctl.dav_path(top), MOUNT_TYPE.encode(),
                                 {"Depth": "0", "Content-Type": "application/xml"}, ok=(207, 404))
    if status == 404:
        return False
    if not re.search(r"<nc:mount-type>\s*group\s*</nc:mount-type>", data.decode("utf-8", "replace")):
        raise ncctl.Fail("the agent's %s is not the group folder; move it away and check that the agent is in group agents" % top, 2)
    return True


def agent_side(dry, actions, pending_folders):
    for top in sorted({d.strip("/").split("/")[0] for d in AGENT_DIRS}):
        # Never let MKCOL make a private folder of the same name in the agent's home.
        if not agent_sees_group_folder(top) and not (dry and top in pending_folders):
            raise ncctl.Fail("the agent does not see the %s group folder; check its membership in group agents" % top, 2)
    for d in AGENT_DIRS:
        status, _ = ncctl.request("PROPFIND", ncctl.dav_path(d), headers={"Depth": "0"}, ok=(207, 404))
        if status == 404:
            if not dry:
                ncctl.request("MKCOL", ncctl.dav_path(d), ok=(201, 405))
            actions.append("agent: make folder %s" % d)
    uri, display, groups = AGENT_CALENDAR
    path = "/remote.php/dav/calendars/%s/%s/" % (ncctl.USER, uri)
    status, _ = ncctl.request("PROPFIND", path, headers={"Depth": "0"}, ok=(207, 404))
    shared = set()
    if status == 404:
        if not dry:
            body = ('<?xml version="1.0"?><c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                    '<d:set><d:prop><d:displayname>%s</d:displayname></d:prop></d:set></c:mkcalendar>' % display)
            ncctl.request("MKCALENDAR", path, body.encode(), {"Content-Type": "application/xml"}, ok=(201,))
        actions.append("agent: create calendar %s" % display)
    else:
        q = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
             '<d:prop><oc:invite/></d:prop></d:propfind>')
        _, data = ncctl.request("PROPFIND", path, q.encode(), {"Depth": "0", "Content-Type": "application/xml"}, ok=(207,))
        shared = set(re.findall(r"principals/groups/([^<\s\"]+)", data.decode("utf-8", "replace")))
    for g in groups:
        if g in shared:
            continue
        if not dry:
            body = ('<?xml version="1.0"?><o:share xmlns:d="DAV:" xmlns:o="http://owncloud.org/ns">'
                    '<o:set><d:href>principal:principals/groups/%s</d:href><o:read-write/></o:set></o:share>' % g)
            ncctl.request("POST", path, body.encode(), {"Content-Type": "application/xml"}, ok=(200, 204))
        actions.append("agent: share calendar %s with group %s (read-write)" % (display, g))


def main(argv):
    dry = "--dry-run" in argv
    actions = []
    try:
        # Each action is recorded after its write succeeds, so on a failure "did" lists only what was made.
        changed = group_folders(dry, actions)
        user_collections(dry, actions)
        agent_side(dry, actions, changed)
    except ncctl.Fail as e:
        for a in actions:
            print(("would " if dry else "did ") + a)
        print("house-structure: %s" % e, file=sys.stderr)
        return e.code
    for a in actions:
        print(("would " if dry else "did ") + a)
    if not actions:
        print("nothing to do")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
