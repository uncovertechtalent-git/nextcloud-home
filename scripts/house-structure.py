#!/usr/bin/env python3
"""Create or complete the groups, shared folders, calendars and address books of a household. Safe to run again.

Runs on the machine that hosts the stack. Groups, group folders, and the
calendars, address books and calendar subscriptions of named users, are made
with occ (admin rights, through docker compose in the stack folder). Folders
inside a group folder are made in its storage as the web user and then scanned.
The agent's own folders and calendar are made through ncctl as the agent user.
Everything is looked up by name and only what is missing is added: it never
deletes, renames, unshares, removes a member, or changes the permissions of
anything that exists.

  scripts/house-structure.py            apply
  scripts/house-structure.py --dry-run  print what it would add

What to create is read from a JSON file that stays out of the repository:
house-structure.json in the stack folder, or the file named by
NC_STRUCTURE_CONFIG. house-structure.example.json shows every section; each
section is optional. NC_STACK names the stack folder when the script runs from
a copy elsewhere (default: the folder above this one). NC_OCC and NC_EXEC
(command lines, split on spaces) replace the occ call and the command run as
the web user, for tests.

Exit status: 0 done or nothing to do, 2 for a bad config, a failed or timed-out
command, or output this script does not understand.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("ncctl", os.path.join(HERE, "ncctl"))
_spec = importlib.util.spec_from_loader("ncctl", _loader)
ncctl = importlib.util.module_from_spec(_spec)
_loader.exec_module(ncctl)

PERMISSIONS = ("read", "write", "share", "delete")
OIDC_GROUPS_REGEX = "^(admin|house|agents)$"
SECTIONS = ("groups", "group_folders", "agent_dirs", "user_calendars", "user_addressbooks",
            "user_subscriptions", "agent_calendar")

STACK = os.environ.get("NC_STACK") or os.path.dirname(HERE)


def load_config():
    path = os.environ.get("NC_STRUCTURE_CONFIG") or os.path.join(STACK, "house-structure.json")
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except OSError as e:
        raise ncctl.Fail("cannot read the config %s (%s); start from house-structure.example.json" % (path, e.strerror), 2)
    except ValueError as e:
        raise ncctl.Fail("the config %s is not valid JSON: %s" % (path, e), 2)

    # Check the whole file before the first write, so a typo cannot leave half a layout behind.
    def need(ok, what):
        if not ok:
            raise ncctl.Fail("bad config %s: %s" % (path, what), 2)

    def text(v):
        return isinstance(v, str) and v != "" and v == v.strip() and not v.startswith("-")

    def texts(v):
        return isinstance(v, list) and all(text(x) for x in v)

    def relative(v):
        return text(v) and all(part not in ("", ".", "..") for part in v.split("/"))

    need(isinstance(cfg, dict), "the top level must be an object")
    need(not set(cfg) - set(SECTIONS), "unknown section(s) %s" % ", ".join(sorted(set(cfg) - set(SECTIONS))))
    for key in SECTIONS[:-1]:
        need(isinstance(cfg.setdefault(key, []), list), "%s must be a list" % key)
    for g in cfg["groups"]:
        need(isinstance(g, dict) and not set(g) - {"id", "display_name", "members"} and text(g.get("id"))
             and text(g.get("display_name", g.get("id"))) and texts(g.get("members", [])),
             "each group needs id, and may have display_name and members")
        # Single sign-on rewrites the members of the groups it syncs at every login, and admin rights
        # never come from this file. OIDC_GROUPS_REGEX is the setting of oidc-provider.sh.
        synced = os.environ.get("OIDC_GROUPS_REGEX") or OIDC_GROUPS_REGEX
        need(g["id"] != "admin" and not re.search(synced, g["id"]),
             "the group %s is not managed here (admin, or synced by single sign-on: %s)" % (g["id"], synced))
    for f in cfg["group_folders"]:
        need(isinstance(f, dict) and not set(f) - {"name", "groups", "dirs"} and relative(f.get("name"))
             and isinstance(f.get("groups"), dict) and f["groups"],
             "each group folder needs name and groups, and may have dirs")
        need(all(text(g) and isinstance(p, list) and p and all(x in PERMISSIONS for x in p) for g, p in f["groups"].items()),
             "permissions of %s must be a list out of %s" % (f["name"], ", ".join(PERMISSIONS)))
        need(isinstance(f.get("dirs", []), list) and all(relative(d) for d in f.get("dirs", [])),
             "dirs of %s must be relative paths without . or .." % f["name"])
    need(all(relative(d) and "/" in d for d in cfg["agent_dirs"]), "agent_dirs must be paths inside a group folder")
    for key, width in (("user_calendars", 2), ("user_addressbooks", 2), ("user_subscriptions", 3)):
        need(all(texts(row) and len(row) == width for row in cfg[key]), "%s rows need %d strings" % (key, width))
    cal = cfg.get("agent_calendar")
    need(cal is None or (isinstance(cal, dict) and set(cal) == {"uri", "name", "share_with"}
                         and re.fullmatch(r"[a-z0-9_-]+", str(cal["uri"])) and text(cal["name"]) and texts(cal["share_with"])),
         "agent_calendar needs uri, name and share_with")
    return cfg


def run(what, cmd, timeout=120):
    try:
        p = subprocess.run(cmd, cwd=STACK, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ncctl.Fail("%s timed out after %d s" % (what, timeout), 2)
    except OSError as e:
        raise ncctl.Fail("%s could not start: %s" % (what, e), 2)
    if p.returncode != 0:
        raise ncctl.Fail("%s failed: %s" % (what, (p.stderr or p.stdout).decode("utf-8", "replace")[:300]), 2)
    return p.stdout.decode("utf-8", "replace")


def web_user(env, default):
    return os.environ.get(env, "").split() or ["docker", "compose", "exec", "-T", "-u", "www-data", "app"] + default


def occ(*args):
    timeout = 3600 if args[0] == "groupfolders:scan" else 120  # a scan grows with the number of files
    return run("occ " + " ".join(args), web_user("NC_OCC", ["php", "occ"]) + list(args), timeout)


def as_web_user(*args):
    return run(" ".join(args), web_user("NC_EXEC", []) + list(args))


def occ_json(*args):
    out = occ(*args)
    try:
        return json.loads(out or "[]")
    except ValueError:
        raise ncctl.Fail("occ %s did not print JSON: %s" % (" ".join(args), out[:200]), 2)


def table_first_column(text):
    """occ dav:list-* print a table; the first cell of each data row is the URI."""
    rows = [line for line in text.splitlines() if line.startswith("|")]
    return [r.strip("|").split("|")[0].strip() for r in rows[1:]]


def table_cells(text):
    rows = [line for line in text.splitlines() if line.startswith("|")]
    return [[c.strip() for c in r.strip("|").split("|")] for r in rows[1:]]


def groups(cfg, dry, actions):
    if not cfg["groups"]:
        return
    have = occ_json("group:list", "--limit=10000", "--output=json") or {}
    if not isinstance(have, dict) or not all(isinstance(m, list) for m in have.values()):
        raise ncctl.Fail("unexpected group:list shape (want group id to a list of members): %s" % json.dumps(have)[:200], 2)
    for g in cfg["groups"]:
        gid = g["id"]
        if gid not in have:
            display = g.get("display_name", gid)
            if not dry:
                occ("group:add", "--display-name", display, gid)
            actions.append("create group %s (%s)" % (gid, display))
        for user in g.get("members", []):
            if user not in have.get(gid, []):
                if not dry:
                    occ("group:adduser", gid, user)
                actions.append("add %s to group %s" % (user, gid))


def group_folders(cfg, dry, actions):
    """Returns the mount points it creates or grants a group on (in a dry run: would)."""
    changed = set()
    if not cfg["group_folders"]:
        return changed
    raw = occ_json("groupfolders:list", "--output=json")
    folders = list(raw.values()) if isinstance(raw, dict) else raw
    by_name = {}
    for f in folders:
        # Fail closed on a shape this script does not know: a group read as missing would be
        # granted again, and groupfolders:group replaces the permissions of an existing grant.
        name = f.get("mountPoint") or f.get("mount_point") if isinstance(f, dict) else None
        if not name or not str(f.get("id")).isdigit() or not isinstance(f.get("groups") or {}, dict):
            raise ncctl.Fail("unexpected groupfolders:list shape (want id, mountPoint and a groups object): %s" % json.dumps(f)[:200], 2)
        by_name[name] = f
    datadir = None
    for spec in cfg["group_folders"]:
        name, wanted = spec["name"], spec["groups"]
        f = by_name.get(name)
        if f is None:
            have, fid = {}, None
            if not dry:
                out = occ("groupfolders:create", name).split()
                if not out or not out[-1].isdigit():
                    raise ncctl.Fail("groupfolders:create %s did not print a folder id: %s" % (name, " ".join(out)[:200]), 2)
                fid = out[-1]
            actions.append("create group folder %s" % name)
            changed.add(name)
        else:
            fid, have = str(f.get("id")), f.get("groups") or {}
        for g, perms in wanted.items():
            if g in have:
                continue
            if not dry:
                occ("groupfolders:group", fid, g, *perms)
            actions.append("give group %s %s on %s" % (g, "+".join(perms), name))
            changed.add(name)
        if spec.get("dirs"):
            datadir = datadir or occ("config:system:get", "datadirectory").strip()
            folder_dirs(name, fid, datadir, spec["dirs"], dry, actions)
    return changed


def is_dir(path):
    return as_web_user("sh", "-c", 'if [ -d "$1" ]; then echo yes; else echo no; fi', "sh", path).strip() == "yes"


def folder_dirs(name, fid, datadir, dirs, dry, actions):
    """Folders inside a group folder: no occ command makes them, so make them in its storage and scan."""
    if fid is None:  # dry run of a folder that does not exist yet
        actions.extend("make folder %s/%s" % (name, d) for d in dirs)
        return
    root = "%s/__groupfolders/%s/files" % (datadir, int(fid))
    if not is_dir(root):
        if dry:
            actions.extend("make folder %s/%s" % (name, d) for d in dirs)
            return
        occ("groupfolders:scan", fid)  # a new folder gets its storage on first use
        if not is_dir(root):
            raise ncctl.Fail("no storage folder %s for group folder %s; nothing made there" % (root, name), 2)
    missing = [d for d in dirs if not is_dir("%s/%s" % (root, d))]
    for d in missing:
        if not dry:
            as_web_user("mkdir", "-p", "%s/%s" % (root, d))
        actions.append("make folder %s/%s" % (name, d))
    # Scan on every run: a folder made by a run whose scan failed is on disk and still unknown to Nextcloud.
    if not dry:
        occ("groupfolders:scan", fid)


def user_collections(cfg, dry, actions):
    for user, name in cfg["user_calendars"]:
        if name not in table_first_column(occ("dav:list-calendars", user)):
            if not dry:
                occ("dav:create-calendar", user, name)
            actions.append("create calendar %s for %s" % (name, user))
    for user, name in cfg["user_addressbooks"]:
        if name not in table_first_column(occ("dav:list-addressbooks", user)):
            if not dry:
                occ("dav:create-addressbook", user, name)
            actions.append("create address book %s for %s" % (name, user))
    for user, name, url in cfg["user_subscriptions"]:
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


def agent_side(cfg, dry, actions, pending_folders):
    for top in sorted({d.split("/")[0] for d in cfg["agent_dirs"]}):
        # Never let MKCOL make a private folder of the same name in the agent's home.
        if not agent_sees_group_folder(top) and not (dry and top in pending_folders):
            raise ncctl.Fail("the agent does not see the %s group folder; check its membership in group agents" % top, 2)
    for d in cfg["agent_dirs"]:
        status, _ = ncctl.request("PROPFIND", ncctl.dav_path(d), headers={"Depth": "0"}, ok=(207, 404))
        if status == 404:
            if not dry:
                ncctl.request("MKCOL", ncctl.dav_path(d), ok=(201, 405))
            actions.append("agent: make folder %s" % d)
    cal = cfg.get("agent_calendar")
    if not cal:
        return
    uri, display, share_with = cal["uri"], cal["name"], cal["share_with"]
    path = "/remote.php/dav/calendars/%s/%s/" % (ncctl.USER, uri)
    status, _ = ncctl.request("PROPFIND", path, headers={"Depth": "0"}, ok=(207, 404))
    shared = set()
    if status == 404:
        if not dry:
            body = ('<?xml version="1.0"?><c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                    '<d:set><d:prop><d:displayname>%s</d:displayname></d:prop></d:set></c:mkcalendar>' % escape(display))
            ncctl.request("MKCALENDAR", path, body.encode(), {"Content-Type": "application/xml"}, ok=(201,))
        actions.append("agent: create calendar %s" % display)
    else:
        q = ('<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
             '<d:prop><oc:invite/></d:prop></d:propfind>')
        _, data = ncctl.request("PROPFIND", path, q.encode(), {"Depth": "0", "Content-Type": "application/xml"}, ok=(207,))
        shared = set(re.findall(r"principals/groups/([^<\s\"]+)", data.decode("utf-8", "replace")))
    for g in share_with:
        if g in shared:
            continue
        if not dry:
            body = ('<?xml version="1.0"?><o:share xmlns:d="DAV:" xmlns:o="http://owncloud.org/ns">'
                    '<o:set><d:href>principal:principals/groups/%s</d:href><o:read-write/></o:set></o:share>' % escape(g))
            ncctl.request("POST", path, body.encode(), {"Content-Type": "application/xml"}, ok=(200, 204))
        actions.append("agent: share calendar %s with group %s (read-write)" % (display, g))


def main(argv):
    dry = "--dry-run" in argv
    actions = []
    try:
        # Each action is recorded after its write succeeds, so on a failure "did" lists only what was made.
        cfg = load_config()
        groups(cfg, dry, actions)
        changed = group_folders(cfg, dry, actions)
        user_collections(cfg, dry, actions)
        agent_side(cfg, dry, actions, changed)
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
