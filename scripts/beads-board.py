#!/usr/bin/env python3
"""Mirror a beads issue list into private Deck boards, one way: one board per seat. Safe to run again.

Beads (https://github.com/steveyegge/beads) stays the source of truth. The input
is the JSON that `bd list --all --limit 0 --json` prints, from a file or stdin:

  bd list --all --limit 0 --json | ssh HOST 'scripts/beads-board.py -'            apply
  bd list --all --limit 0 --json | ssh HOST 'scripts/beads-board.py - --dry-run'  print the plan

Runs as the agent user through ncctl (same folder). Each board belongs to the
agent and is shared with the groups in SHARES only. Each issue becomes one card
titled "<id> · <title>"; the script only ever touches cards whose title starts
with an issue id that is in the input, so cards a person adds by hand stay. Feed
it the full list (closed issues included), or it stops before archiving much.

Card comments are the log of a ticket, so the mirror never deletes a card and
never reads, writes or deletes a comment:
- a card whose issue left the board (closed longer ago than --done-days, or with
  a status the script does not know) is archived; if the issue comes back, the card
  with the most comments is unarchived. A card whose issue is missing from the input
  is not the mirror's (see above) and stays as it is;
- a card whose issue changed board is moved to the new board: same card, same
  comments (Deck carries its labels across by title);
- a second card for the same issue (for example one made at once with
  `ncctl deck ticket`) is archived; the card with the most comments stays.

Routes (SEATS, then ROUTES): an issue with a seat label (seat:cio) goes to that
seat's board (CIO); seat:revenue goes to board CFO with the desk label revenue.
If an issue has two seat labels, the first in SEATS wins. An issue without a
seat label but with the label "publishing" goes to board Publisher (the board
Publishing is renamed once). Every other issue goes to board Beads. A desk:NAME
label becomes the Deck label NAME.

Restricted (the seats CISO, CFO, Revenue, CHRO, and any issue labelled security):
their cards carry the title, the state and where the detail is (bd show in the
vault), never the description, acceptance or notes. That holds for every card of
such an issue the mirror finds, archived ones and those it otherwise leaves alone
included: an issue labelled later loses the text on its old cards too.

Boards that people outside group admin see (IT, Finance, House, the Desck) are
never written: no route may name them, and a mirror board that is shared with
anyone beyond SHARES, or that another account owns, is refused before any write to
it. So no issue, and no issue labelled security, reaches a board that someone outside
group admin sees.

Blocking: a ticket waits for another ticket (bd dep, type blocks), for a card on
the Desck or on House (label waits:D-74 or waits:House-938), or for somebody
outside (label waits:outside, deferred to a date, the name in the description's
first line). The first two become Deck's own dependencies, set on the waiting
card and pointing to what it waits for, across boards too; the mirror only
reads the Desck and House. A link set or removed by hand in Deck goes back to bd:
the mirror prints "bd-apply: dep add|remove A B" or "bd-apply: label add|remove A
waits:X" and the caller runs them as bd commands. Each link is judged against bd,
Deck and the state of the last run (NC_BEADS_STATE): a link is removed only when
both sides had it on the same two cards before, so a missing or broken state can
only add links, and a run that would remove many stops (--allow-mass-unlink). When
a waits: card is done, the label goes and the ticket is free. On the front: a label
says who a ticket waits for (its seat, the decision, House, outside; the host's
config NC_BEADS_CONFIG may name the people), "blocks others" marks a blocker, and
a first line says "Frees when done:" with links, or "Waits for:" for somebody
outside. Ids and seats only, never another ticket's title; a restricted card gets
the labels and no lines. Each run also reports circles in the blocks links.

Columns: Ready (open, nothing open blocking it), In progress, Blocked (open with
an open "blocks" dependency, a waits: card that is not done, or under a blocked parent), Deferred, Done (closed in the last --done-days
days, default 14). Labels: priority (P0 to P4), issue type, desk. The issue's own
labels, its parent and its dates are written into the card text.
"""
import datetime
import importlib.machinery
import importlib.util
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("ncctl", os.path.join(HERE, "ncctl"))
_spec = importlib.util.spec_from_loader("ncctl", _loader)
ncctl = importlib.util.module_from_spec(_spec)
_loader.exec_module(ncctl)

BOARD = ("Beads", "6f5b9a")
# (seat label, board, desk label or None). Restricted seats come first, so they win the board when an issue has two
# seat labels. The text depends on restricted() alone, which looks at all of an issue's labels.
SEATS = [("seat:ciso", ("CISO", "e9322d"), None), ("seat:cfo", ("CFO", "31cc7c"), None),
         ("seat:revenue", ("CFO", "31cc7c"), "revenue"), ("seat:chro", ("CHRO", "a44b9e"), None),
         ("seat:ceo", ("CEO", "0082c9"), None), ("seat:cto", ("CTO", "317ccc"), None), ("seat:cio", ("CIO", "f58b0a"), None),
         ("seat:cmo", ("CMO", "ff7a66"), None), ("seat:publisher", ("Publisher", "e9322d"), None),
         ("seat:cko", ("CKO", "f1db50"), None)]
# Labels whose issues show only title, state and bd show: four seats, and the label security on any seat.
RESTRICTED = {"seat:ciso", "seat:cfo", "seat:revenue", "seat:chro", "security"}
# (label, board) for issues without a seat label. First match wins.
ROUTES = [("publishing", ("Publisher", "e9322d"))]
RENAMED = {"Publisher": "Publishing"}  # board title -> its title before; the old board is renamed once, cards stay
# Boards the mirror never writes: people outside group admin see them, or they are a person's own list.
NEVER = {"IT", "Finance", "House", "Desck"}
STACKS = ["Ready", "In progress", "Blocked", "Deferred", "Done"]
PRIORITY_COLORS = {0: "e9322d", 1: "f58b0a", 2: "f1db50", 3: "31cc7c", 4: "999999"}
TYPE_COLORS = {"epic": "6f5b9a", "feature": "317ccc", "task": "0082c9", "bug": "ff7a66", "chore": "999999"}
DESK_COLOR = "7a7a7a"
SHARES = [("group", "admin", "manage")]
SEP = " · "
TEXT_LIMIT = 6000
TITLE_LIMIT = 255           # Deck refuses longer card titles
KNOWN_STATUS = {"open", "in_progress", "blocked", "deferred", "closed"}
# Stop instead of archiving more than this many mirror cards in one run (a filtered bd list would empty Done).
ARCHIVE_LIMIT = (25, 0.2)   # (cards, share of the mirror's cards); --allow-mass-archive overrides
PERMS = ncctl.PERMS

# --- blocking -------------------------------------------------------------------------------------------------------
# A ticket waits for another ticket (bd dep, type blocks), for a card on one of WAIT_BOARDS (label waits:D-74 or
# waits:House-938), or for somebody outside (label waits:outside, deferred to a date, the name in the description's first
# line). The mirror writes the first two as Deck's own dependencies: set on the waiting card, pointing to the card it
# waits for. Links set or removed by hand in Deck go back to bd as "bd-apply:" lines that the caller runs. The mirror
# only reads WAIT_BOARDS; nothing is ever written there.
WAIT_BOARDS = {"D": "Desck", "House": "House"}           # waits:<key>-<number> -> board; D numbers are Desck item numbers
WAITS_PREFIX = "waits for "
BLOCKS_LABEL = "blocks others"
OUTSIDE = "outside"
LINK_COLOR = "c98879"
# Stop before removing more than this many links in one run (a filtered input would look like links removed in bd).
UNLINK_LIMIT = (3, 0.2)     # (links, share of the links agreed last time); --allow-mass-unlink overrides
STACK = os.environ.get("NC_STACK") or os.path.dirname(HERE)
STATE_FILE = os.environ.get("NC_BEADS_STATE") or os.path.join(STACK, "state", "beads-board-links.json")
CONFIG_FILE = os.environ.get("NC_BEADS_CONFIG") or os.path.join(STACK, "beads-board.json")
# The label that says who a ticket waits for, per kind of target. The host's config may name the people instead.
DEFAULT_WAIT_LABELS = {"D": "waits for a decision", "House": "waits for House", OUTSIDE: "waits for outside"}


def load_config():
    """{"wait_labels": {...}, "public_url": "..."} from CONFIG_FILE; missing file: the defaults."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
    except FileNotFoundError:
        cfg = {}
    except (OSError, ValueError) as e:
        raise ncctl.Fail("cannot read the config %s: %s" % (CONFIG_FILE, e), 2)
    labels = dict(DEFAULT_WAIT_LABELS, **(cfg.get("wait_labels") or {}))
    if not all(isinstance(v, str) and v.startswith(WAITS_PREFIX) for v in labels.values()):
        raise ncctl.Fail("each label in wait_labels must start with %r" % WAITS_PREFIX, 2)
    return {"wait_labels": labels, "public_url": (cfg.get("public_url") or "").rstrip("/")}


def blocks_of(issue):
    """The issues this one waits for (bd dep, type blocks)."""
    return [d.get("depends_on_id") for d in issue.get("dependencies") or []
            if d.get("type") == "blocks" and d.get("issue_id", issue["id"]) == issue["id"] and d.get("depends_on_id")]


def waits_of(issue):
    """The waits: labels of an issue as target names: D-74, House-938, outside."""
    out = []
    for label in issue.get("labels") or []:
        m = re.fullmatch(r"waits:(?:(%s)-(\d+)|(%s))" % ("|".join(map(re.escape, WAIT_BOARDS)), OUTSIDE), label)
        if m:
            out.append(OUTSIDE if m.group(3) else "%s-%s" % (m.group(1), m.group(2)))
    return out


def bad_waits(issue):
    """waits: labels that name no kind of target this mirror knows (a typo such as waits:d-74)."""
    good = set("waits:" + w for w in waits_of(issue))
    return [l for l in issue.get("labels") or [] if l.startswith("waits:") and l not in good]


def read_targets(boards):
    """The cards a waits: label may name: {name: {"id", "boardId", "done"}}. Read only. Done means archived or in the
    stack Done. A board that is missing or not single gives no targets, so no label of it is ever taken off."""
    out = {}
    for key, title in WAIT_BOARDS.items():
        found = [b for b in boards if b["title"] == title and not b.get("archived") and not b.get("deletedAt")]
        if len(found) != 1:
            continue
        bid = found[0]["id"]
        for path, arch in (("stacks", False), ("stacks/archived", True)):
            for s in ncctl.api("GET", "%s/boards/%d/%s" % (ncctl.DECK, bid, path)):
                for c in s.get("cards") or []:
                    if key == "D":
                        m = re.match(r"(?:D-)?(\d+)\.\s", c.get("title", ""))
                        name = "D-" + m.group(1) if m else None
                    else:
                        name = "%s-%d" % (key, c["id"])
                    if name and (name not in out or out[name]["done"]):  # a live card wins over a done copy
                        out[name] = {"id": c["id"], "boardId": bid, "done": arch or s["title"] == "Done", "archived": arch}
    return out


def cycles(items):
    """Circles in the blocks links of the input, each as a list of issue ids that starts with its smallest id."""
    graph = {i["id"]: [b for b in blocks_of(i)] for i in items}
    found, seen = set(), set()
    for start in sorted(graph):
        stack = [(start, [start])]
        while stack:
            node, path = stack.pop()
            for nxt in graph.get(node, []):
                if nxt == start:
                    loop = path[:]
                    k = loop.index(min(loop))
                    found.add(tuple(loop[k:] + loop[:k]))
                elif nxt not in path and nxt not in seen and len(path) < 50:
                    stack.append((nxt, path + [nxt]))
        seen.add(start)
    return [list(c) for c in sorted(found)]


def load_state():
    """What bd and Deck agreed on last time: ({"<issue>|<target>": [waiting card id, target card id]}, {waits: cards seen
    done}, warning). A missing or broken file is an empty state, which can only add links: a link is removed only when
    both runs saw the same pair, and a Desck card frees nobody before it has been seen done twice."""
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        links = data.get("links") if isinstance(data, dict) else None
        done = data.get("done", []) if isinstance(data, dict) else None
        if isinstance(links, dict) and all(isinstance(v, list) and len(v) == 2 for v in links.values()) \
                and isinstance(done, list):
            return {k: [int(v[0]), int(v[1])] for k, v in links.items()}, {str(d) for d in done}, None
        return {}, set(), "the state file %s has an unknown shape: starting empty, so this run only adds links" % STATE_FILE
    except FileNotFoundError:
        return {}, set(), None
    except (OSError, ValueError, TypeError) as e:
        return {}, set(), "the state file %s cannot be read (%s): starting empty, so this run only adds links" % (STATE_FILE, e)


def save_state(links, done):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"version": 2, "links": dict(sorted(links.items())), "done": sorted(done)}, f, indent=1)
    os.replace(tmp, STATE_FILE)


def mirror_boards():
    """Every board the mirror writes, in the order they are synced: routed boards first, Beads last."""
    out = []
    for board in [b for _, b, _ in SEATS] + [b for _, b in ROUTES] + [BOARD]:
        if board not in out:
            out.append(board)
    bad = [b[0] for b in out if b[0] in NEVER]
    if bad:
        raise ncctl.Fail("a route names %s, which the mirror never writes" % ", ".join(bad), 2)
    return out


def card_issue_id(title, known):
    """The issue id of a mirror card, or None for a card the mirror does not own (its first word is no issue id in the input)."""
    if SEP not in title:
        return None
    token = title.split(SEP, 1)[0]
    return token if token in known else None


def load(source):
    try:
        raw = sys.stdin.read() if source == "-" else open(source, encoding="utf-8").read()
    except OSError as e:
        raise ncctl.Fail("cannot read %s: %s" % (source, e.strerror), 2)
    except UnicodeDecodeError:
        raise ncctl.Fail("%s is not UTF-8 text (want the output of bd list --json)" % source, 2)
    try:
        items = json.loads(raw)
    except ValueError as e:
        raise ncctl.Fail("the input is not JSON (want the output of bd list --json): %s" % e, 2)
    if not isinstance(items, list) or not all(isinstance(i, dict) and i.get("id") and i.get("title") is not None for i in items):
        raise ncctl.Fail("the input must be a JSON list of issues with id and title", 2)
    return items


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def column(issue, open_ids, now, done_days, waiting=frozenset()):
    status = issue.get("status")
    if status == "closed":
        closed = parse_time(issue.get("closed_at") or issue.get("updated_at"))
        return "Done" if closed and now - closed <= datetime.timedelta(days=done_days) else None
    if status == "in_progress":
        return "In progress"
    if status == "deferred":
        return "Deferred"
    if status not in KNOWN_STATUS:
        return "?"
    blockers = [d.get("depends_on_id") for d in issue.get("dependencies") or []
                if d.get("type") == "blocks" and d.get("issue_id", issue["id"]) == issue["id"]]
    if status == "blocked" or any(b in open_ids for b in blockers) or issue["id"] in waiting:
        return "Blocked"
    return "Ready"


def columns(items, now, done_days, waiting=frozenset()):
    """{issue id: column} for every issue shown on some board, worked out over the whole input (a parent may sit on
    another board). Issues with an unknown status are left out. waiting: issues that wait for a card that is not done."""
    open_ids = {i["id"] for i in items if i.get("status") != "closed"}
    want = {}
    for issue in items:
        col = column(issue, open_ids, now, done_days, waiting)
        if col and col != "?":
            want[issue["id"]] = (col, issue)
    # As bd does: an open issue whose parent is blocked is blocked too, down the whole tree.
    changed = True
    while changed:
        changed = False
        for iid, (col, issue) in want.items():
            parent = issue.get("parent") or next((d.get("depends_on_id") for d in issue.get("dependencies") or []
                                                  if d.get("type") == "parent-child"), None)
            if col == "Ready" and parent in want and want[parent][0] == "Blocked":
                want[iid] = ("Blocked", issue)
                changed = True
    return {iid: col for iid, (col, _) in want.items()}


def restricted(issue):
    return bool(RESTRICTED & set(issue.get("labels") or []))


def card_text(issue, extra=""):
    """The card text. extra (lines about blocking) goes first, so it is what a reader sees; a restricted card gets none."""
    if restricted(issue):
        # Title (on the card), state and where the detail is. Nothing from the description, acceptance or notes.
        return "**%s** · state: %s  \nDetail in the vault: `bd show %s`" % (issue["id"], issue.get("status") or "?", issue["id"])
    head = ["**%s** · %s · P%s" % (issue["id"], issue.get("issue_type") or "issue", issue.get("priority", "?"))]
    if issue.get("parent"):
        head.append("Parent: %s" % issue["parent"])
    if issue.get("labels"):
        head.append("Labels: %s" % ", ".join(sorted(issue["labels"])))
    if issue.get("defer_until"):
        head.append("Deferred until: %s" % issue["defer_until"][:10])
    if issue.get("closed_at"):
        head.append("Closed: %s%s" % (issue["closed_at"][:10], " · " + issue["close_reason"] if issue.get("close_reason") else ""))
    parts = ["  \n".join(head)]
    for key, title in (("description", None), ("acceptance_criteria", "Acceptance"), ("notes", "Notes")):
        value = (issue.get(key) or "").strip()
        if value:
            parts.append(value if title is None else "**%s**\n\n%s" % (title, value))
    text = "\n\n".join(parts)
    if len(text) > TEXT_LIMIT:
        text = text[:TEXT_LIMIT].rstrip() + "\n\n[cut at %d characters; full text: bd show %s]" % (TEXT_LIMIT, issue["id"])
    return extra + "\n\n" + text if extra else text


def card_title(issue):
    return ("%s%s%s" % (issue["id"], SEP, " ".join(issue["title"].split())))[:TITLE_LIMIT]


def seat_of(issue):
    labels = issue.get("labels") or []
    return next((s for s in SEATS if s[0] in labels), None)


def desks(issue):
    out = [l.split(":", 1)[1] for l in issue.get("labels") or [] if l.startswith("desk:") and l.split(":", 1)[1].strip()]
    seat = seat_of(issue)
    if seat and seat[2]:
        out.append(seat[2])
    return sorted(set(out))


def wanted_labels(issue):
    labels = []
    if isinstance(issue.get("priority"), int) and issue["priority"] in PRIORITY_COLORS:
        labels.append("P%d" % issue["priority"])
    if issue.get("issue_type") in TYPE_COLORS:
        labels.append(issue["issue_type"])
    return labels + desks(issue)


def route(issue):
    """The board (title, color) an issue is mirrored to."""
    seat = seat_of(issue)
    if seat:
        return seat[1]
    labels = issue.get("labels") or []
    return next((board for label, board in ROUTES if label in labels), BOARD)


def shared_with(board):
    shared = set()
    for a in board.get("acl", []):
        p = a.get("participant")
        shared.add((p.get("type"), p.get("primaryKey")) if isinstance(p, dict) else (a.get("type"), p))
    return shared


def ensure_board(dry, actions, board_def=BOARD, boards=None):
    """Board, stacks, labels, shares: adds only what is missing. Returns (board id or None, stack ids, label ids).
    Refuses a board that is shared beyond SHARES: the mirror writes only where group admin alone can see."""
    api, deck = ncctl.api, ncctl.DECK
    boards = api("GET", deck + "/boards") if boards is None else boards
    title = board_def[0]
    boards = [b for b in boards if not b.get("archived") and not b.get("deletedAt")]  # Deck lists deleted boards for a while
    found = [b for b in boards if b["title"] == title]
    if not found and title in RENAMED:
        old = [b for b in boards if b["title"] == RENAMED[title]]
        if len(old) == 1:
            actions.append("rename board %s to %s" % (RENAMED[title], title))
            if not dry:
                api("PUT", "%s/boards/%d" % (deck, old[0]["id"]), {"title": title, "color": board_def[1], "archived": False})
            found = [dict(old[0], title=title)]
    if len(found) > 1:
        raise ncctl.Fail("more than one board called %r; remove or rename the extras first" % title, 2)
    if found:
        bid = found[0]["id"]
    elif dry:
        actions.append("create board %s" % title)
        return None, {}, {}
    else:
        bid = api("POST", deck + "/boards", {"title": title, "color": board_def[1]})["id"]
        actions.append("create board %s" % title)
    board = api("GET", "%s/boards/%d" % (deck, bid))
    owner = board.get("owner")
    owner = owner.get("uid") if isinstance(owner, dict) else owner
    if owner != ncctl.USER:
        raise ncctl.Fail("board %s belongs to %s, not to %s: its owner would see every card. Nothing was written to it"
                         % (title, owner, ncctl.USER), 2)
    shared = shared_with(board)
    allowed = {(0 if kind == "user" else 1, name) for kind, name, _ in SHARES}
    extra = sorted(shared - allowed, key=str)
    if extra:
        raise ncctl.Fail("board %s is shared beyond group admin (%s): the mirror writes only to boards that group admin "
                         "alone sees. Nothing was written to it" % (title, ", ".join("%s %s" % ("user" if t == 0 else "group", n)
                                                                                    for t, n in extra)), 2)
    stacks = {s["title"]: s["id"] for s in api("GET", "%s/boards/%d/stacks" % (deck, bid))}
    for order, stack in enumerate(STACKS):
        if stack not in stacks:
            actions.append("create stack %s" % stack)
            if not dry:
                stacks[stack] = api("POST", "%s/boards/%d/stacks" % (deck, bid), {"title": stack, "order": order})["id"]
    labels = {l["title"]: l["id"] for l in board.get("labels", [])}
    for label, color in [("P%d" % p, c) for p, c in PRIORITY_COLORS.items()] + list(TYPE_COLORS.items()):
        if label not in labels:
            actions.append("create label %s" % label)
            if not dry:
                labels[label] = api("POST", "%s/boards/%d/labels" % (deck, bid), {"title": label, "color": color})["id"]
    for kind, name, level in SHARES:
        t = 0 if kind == "user" else 1
        if (t, name) not in shared:
            actions.append("share with %s %s (%s)" % (kind, name, level))
            if not dry:
                edit, share, manage = PERMS[level]
                api("POST", "%s/boards/%d/acl" % (deck, bid), {"type": t, "participant": name, "permissionEdit": edit,
                                                               "permissionShare": share, "permissionManage": manage})
    return bid, stacks, labels


def read_cards(bid, title, known):
    """The mirror's cards on a board: ({issue id: [card]} live, {issue id: [card]} archived)."""
    api, deck = ncctl.api, ncctl.DECK
    live, archived = {}, {}
    if bid is None:
        return live, archived
    for path, into in (("stacks", live), ("stacks/archived", archived)):
        for s in api("GET", "%s/boards/%d/%s" % (deck, bid, path)):
            for c in s.get("cards") or []:
                cid = card_issue_id(c.get("title", ""), known)
                if cid:
                    into.setdefault(cid, []).append(dict(c, stackId=s["id"], stack=s["title"], board=title, boardId=bid))
    return live, archived


def sync(items, dry, done_days, now=None, allow_mass_archive=False, allow_mass_unlink=False):
    """Mirror the issues onto their boards. Returns ([(board title, board id or None, actions, counts, error or None)],
    the bd-apply lines for the caller)."""
    api, deck = ncctl.api, ncctl.DECK
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cfg = load_config()
    by_id = {i["id"]: i for i in items}
    known = set(by_id)
    boards = api("GET", deck + "/boards")
    targets = read_targets(boards)
    state, seen_done, warn = load_state()
    # A waits: card frees its tickets when it is archived, or done on House, or seen done on the Desck in two runs in a
    # row: a Desck card moved to Done by hand goes back on page-board.py's next run, and that must free nobody.
    for name, t in targets.items():
        t["free"] = t["done"] and (t["archived"] or not name.startswith("D-") or name in seen_done)
    open_ids = {i["id"] for i in items if i.get("status") != "closed"}
    # An issue waits while one of its waits: cards is not free, or cannot be found (a typo blocks until it is fixed).
    waiting = {i["id"] for i in items for w in waits_of(i)
               if w != OUTSIDE and (w not in targets or not targets[w]["free"])}
    cols = columns(items, now, done_days, waiting)
    frees = {}  # blocker id -> the open issues that wait for it
    for i in items:
        if i["id"] in open_ids:
            for b in blocks_of(i):
                if b in open_ids:
                    frees.setdefault(b, []).append(i["id"])
    result, infos = [], {}
    for board_def in mirror_boards():
        actions = []
        try:
            infos[board_def[0]] = ensure_board(dry, actions, board_def, boards)
            err = None
        except ncctl.Fail as e:
            err = e
        result.append([board_def[0], infos.get(board_def[0], (None,))[0], actions,
                       {"create": 0, "update": 0, "relabel": 0, "move": 0, "archive": 0, "unarchive": 0, "unchanged": 0,
                        "unknown status": 0}, err])
    per = {r[0]: r for r in result}
    for i in items:  # counted and reported once, on the issue's own board
        if column(i, set(), now, done_days) == "?":
            r = per[route(i)[0]]
            r[3]["unknown status"] += 1
            r[2].append("skip %s: unknown status %r" % (i["id"], i.get("status")))
    ok = [b for b in per if per[b][4] is None]
    live, archived = {}, {}  # issue id -> [card], over every board that may be written
    for b in ok:
        lv, ar = read_cards(infos[b][0], b, known)
        for k, v in lv.items():
            live.setdefault(k, []).extend(v)
        for k, v in ar.items():
            archived.setdefault(k, []).extend(v)
    seen_ids = {c["id"] for group in list(live.values()) + list(archived.values()) for c in group}

    # Before any card is written: would this run archive a large share of the mirror's cards?
    gone = [iid for iid in live if iid not in cols and column(by_id[iid], set(), now, done_days) != "?"]
    total = sum(len(v) for v in live.values())
    if not allow_mass_archive and len(gone) > max(ARCHIVE_LIMIT[0], ARCHIVE_LIMIT[1] * total):
        raise ncctl.Fail("this run would archive %d of %d mirror cards; was the input filtered? Feed bd list --all --limit 0 "
                         "--json, or pass --allow-mass-archive. Nothing was changed" % (len(gone), total), 2)

    def act(board, text, kind=None):
        per[board][2].append(text)
        if kind:
            per[board][3][kind] += 1

    def card_url(card, stack=None, board=None):
        return "%s/boards/%d/stacks/%d/cards/%d" % (deck, board or card["boardId"], stack or card["stackId"], card["id"])

    # One card per issue: the one with the most comments stays (then the one already on the right board, then the
    # oldest); the others are archived, comments and all.
    for iid, cards in sorted(live.items()):
        if len(cards) > 1:
            target = route(by_id[iid])[0]
            cards.sort(key=lambda c: (-(c.get("commentsCount") or 0), c["board"] != target, c["id"]))
            for extra in cards[1:]:
                act(extra["board"], "archive duplicate card %s-%d %s (kept %s-%d)" % (
                    extra["board"], extra["id"], extra["title"][:50], cards[0]["board"], cards[0]["id"]), "archive")
                if not dry:
                    api("PUT", card_url(extra) + "/archive")
            live[iid] = cards[:1]
    unarchived = set()
    # An issue that is shown again gets its archived card back (newest one), with its comments.
    def enriched(card):
        """The card read on its own: Deck's archived listing has no comment count and no dependencies."""
        got = api("GET", card_url(card))
        return dict(card, **{k: got[k] for k in ("commentsCount", "dependentCards", "labels") if isinstance(got, dict) and k in got})

    for iid in sorted(cols):
        if iid not in live and iid in archived:
            copies = [enriched(c) for c in archived[iid]] if len(archived[iid]) > 1 else archived[iid]
            # the card with the most comments, so a thread is never split between two cards; then the newest
            card = min(copies, key=lambda c: (-(c.get("commentsCount") or 0), -c["id"]))
            if card["board"] not in ok:
                continue
            act(card["board"], "unarchive %s" % iid, "unarchive")
            card = dict(card, archived=False)
            if not dry:
                api("PUT", card_url(card) + "/unarchive")
                card = enriched(card)  # with its real dependencies, so its links are judged on what Deck holds
            else:
                card["dependentCards"] = None  # not read: its links are not judged in a dry run
            live[iid] = [card]
            unarchived.add(card["id"])
    def link(iid):
        """[id](url) (Seat) for a ticket, by where its card is now; the plain id while it has no card."""
        card = (live.get(iid) or [None])[0]
        seat = route(by_id[iid])[0]
        if not card or not card.get("id") or not card.get("boardId"):
            return "%s (%s)" % (iid, seat)
        return "[%s](%s/apps/deck/board/%d/card/%d) (%s)" % (iid, cfg["public_url"], card["boardId"], card["id"], seat)

    def front(issue):
        """(labels, first lines) that say who an open ticket waits for and which tickets it frees. Ids and seats only,
        never another ticket's title; a restricted card gets the labels and no lines."""
        if issue["id"] not in open_ids:
            return [], ""
        labels, lines = [], []
        for b in blocks_of(issue):
            if b in open_ids:
                labels.append(WAITS_PREFIX + route(by_id[b])[0])
        for w in waits_of(issue):
            if w == OUTSIDE:
                labels.append(cfg["wait_labels"][OUTSIDE])
                first = ((issue.get("description") or "").strip().splitlines() or ["(name it in the first line)"])[0]
                lines.append("**Waits for:** %s" % first.strip())
                if issue.get("defer_until"):
                    lines.append("**Look again on:** %s." % issue["defer_until"][:10])
            elif w not in targets or not targets[w]["free"]:
                labels.append(cfg["wait_labels"][w.split("-", 1)[0]])
        mine = sorted(frees.get(issue["id"], []))
        if mine:
            labels.append(BLOCKS_LABEL)
            parts = [link(x) for x in mine]
            lines.insert(0, "**Frees when done:** %s." % (parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]))
        return sorted(set(labels)), "\n\n".join(lines)

    def by_priority(iid):
        issue = by_id[iid]
        return (issue.get("priority") if isinstance(issue.get("priority"), int) else 9, iid)

    # A card on another board than its issue's route moves there: same card id, so the comments stay.
    for iid in sorted(cols):
        if iid not in live:
            continue
        card = live[iid][0]
        target = route(by_id[iid])[0]
        if card["board"] == target:
            continue
        if target not in ok:
            act(card["board"], "keep %s on board %s: board %s was refused" % (iid, card["board"], target))
            continue
        bid, stacks, _ = infos[target]
        col = cols[iid]
        act(target, "move %s from board %s to %s (%s), comments stay" % (iid, card["board"], target, col), "move")
        moved = dict(card, title=card_title(by_id[iid]), board=target, boardId=bid, stack=col, stackId=stacks.get(col))
        live[iid] = [moved]
        moved["description"] = card_text(by_id[iid], front(by_id[iid])[1])
        if not dry:
            owner = card.get("owner")
            owner = owner.get("uid") if isinstance(owner, dict) else (owner or ncctl.USER)
            # The new text goes with the move: a card that moves to a restricted board never shows its old text there.
            resp = api("PUT", card_url(card, stacks[col], bid),
                       {"title": moved["title"], "type": "plain", "owner": owner, "description": moved["description"],
                        "order": card.get("order", 0), "duedate": card.get("duedate"), "done": card.get("done")})
            if not (isinstance(resp, dict) and "labels" in resp):  # Deck copied the labels; read their ids on the new board
                resp = api("GET", card_url(moved))
            moved["labels"] = resp.get("labels") or []
        live[iid] = [moved]

    managed = {"P%d" % p for p in PRIORITY_COLORS} | set(TYPE_COLORS) | {d for i in items for d in desks(i)} | \
        {s[2] for s in SEATS if s[2]} | {BLOCKS_LABEL} | set(cfg["wait_labels"].values())
    for b in ok:
        bid, stacks, labels = infos[b]
        counts = per[b][3]
        mine = sorted((iid for iid in cols if route(by_id[iid])[0] == b), key=by_priority)
        for order, iid in enumerate(mine):
            issue, col = by_id[iid], cols[iid]
            flabels, ftext = front(issue)
            title, text, lab = card_title(issue), card_text(issue, ftext), wanted_labels(issue) + flabels

            def label_id(name):
                if name not in labels:
                    act(b, "create label %s" % name)
                    if not dry:
                        color = LINK_COLOR if name.startswith(WAITS_PREFIX) or name == BLOCKS_LABEL else DESK_COLOR
                        labels[name] = api("POST", "%s/boards/%d/labels" % (deck, bid), {"title": name, "color": color})["id"]
                return labels.get(name)

            if iid not in live:
                act(b, "create card in %s: %s" % (col, title[:70]), "create")
                if not dry:
                    card = api("POST", "%s/boards/%d/stacks/%d/cards" % (deck, bid, stacks[col]),
                               {"title": title, "type": "plain", "order": order, "description": text})
                    for l in lab:
                        api("PUT", "%s/boards/%d/stacks/%d/cards/%d/assignLabel" % (deck, bid, stacks[col], card["id"]),
                            {"labelId": label_id(l)})
                    live[iid] = [dict(card, stackId=stacks[col], stack=col, board=b, boardId=bid, dependentCards=[],
                                      description=text)]
                else:
                    for l in lab:
                        label_id(l)
                continue
            card = live[iid][0]
            changed = False
            if card.get("title") != title or (card.get("description") or "") != text:
                changed = True
                act(b, "update card %s" % title[:70], "update")
                if not dry:
                    owner = card.get("owner")
                    owner = owner.get("uid") if isinstance(owner, dict) else (owner or ncctl.USER)
                    api("PUT", card_url(card), {"title": title, "type": "plain", "owner": owner, "description": text,
                                                "order": card.get("order", order), "duedate": card.get("duedate"),
                                                "done": card.get("done")})
                card["description"], card["title"] = text, title
            have_labels = {l.get("title"): l.get("id") for l in card.get("labels") or []}
            relabelled = False
            for l in lab:
                if l not in have_labels:
                    changed = relabelled = True
                    act(b, "label %s %s" % (iid, l))
                    lid = label_id(l)
                    if not dry:
                        api("PUT", card_url(card) + "/assignLabel", {"labelId": lid})
            for l, lid in have_labels.items():
                if (l in managed or l.startswith(WAITS_PREFIX)) and l not in lab:
                    changed = relabelled = True
                    act(b, "unlabel %s %s" % (iid, l))
                    if not dry:
                        api("PUT", card_url(card) + "/removeLabel", {"labelId": lid})
            if relabelled:
                counts["relabel"] += 1
            if card.get("stack") != col:
                changed = True
                act(b, "move %s: %s -> %s" % (iid, card.get("stack"), col), "move")
                if not dry:
                    # Deck moves a card to the stack named in the URL; the stackId in the body alone does not move it.
                    api("PUT", card_url(card, stacks[col]) + "/reorder", {"order": order, "stackId": stacks[col]})
            if not changed:
                counts["unchanged"] += 1
    # A "Frees when done" line links to the cards it names; a card made later in this run had no id yet when the line
    # was written. Now every card has one, so those lines are written once more, here, not on the next run.
    if not dry:
        for iid in sorted(frees):
            card = (live.get(iid) or [None])[0]
            issue = by_id.get(iid)
            if card and issue and iid in cols and route(issue)[0] in ok and not restricted(issue):
                text = card_text(issue, front(issue)[1])
                if (card.get("description") or "") != text:
                    owner = card.get("owner")
                    owner = owner.get("uid") if isinstance(owner, dict) else (owner or ncctl.USER)
                    api("PUT", card_url(card), {"title": card["title"], "type": "plain", "owner": owner, "description": text,
                                                "order": card.get("order", 0), "duedate": card.get("duedate"),
                                                "done": card.get("done")})
                    card["description"] = text
    # A restricted issue's other cards (archived, or of an issue that is not shown) lose their text too: an issue can be
    # labelled security long after its card was archived. Deck edits an archived card in place; it stays archived.
    rest = [c for cards in archived.values() for c in cards if c["id"] not in unarchived] + \
        [c for iid, cards in live.items() if iid not in cols for c in cards]
    for card in sorted(rest, key=lambda c: c["id"]):
        issue = by_id[card_issue_id(card["title"], known)]
        if restricted(issue) and (card.get("description") or "") != card_text(issue):
            act(card["board"], "shorten the text of %s-%d (%s)" % (card["board"], card["id"], issue["id"]), "update")
            if not dry:
                owner = card.get("owner")
                owner = owner.get("uid") if isinstance(owner, dict) else (owner or ncctl.USER)
                api("PUT", card_url(card), {"title": card["title"], "type": "plain", "owner": owner,
                                            "description": card_text(issue), "order": card.get("order", 0),
                                            "duedate": card.get("duedate"), "done": card.get("done")})
    # Cards whose issue is no longer shown are archived, never deleted: their comments stay readable.
    for iid in sorted(gone):
        for card in live.get(iid, []):
            act(card["board"], "archive card %s" % card["title"][:70], "archive")
            if not dry:
                api("PUT", card_url(card) + "/archive")
    live_now = {iid: cards for iid, cards in live.items() if iid not in gone}
    for i in items:
        for label in bad_waits(i):
            per[route(i)[0]][2].append("check %s: %s names no kind of card this mirror knows (waits:D-74, waits:House-938, "
                                       "waits:outside)" % (i["id"], label))
    link_result, bd_lines = sync_links(items, live_now, seen_ids, targets, dry, allow_mass_unlink,
                                       (state, seen_done, warn))
    return result + [link_result], bd_lines


def sync_links(items, live, seen_ids, targets, dry, allow_mass_unlink=False, loaded=None):
    """Deck dependencies <-> bd: blocks links between tickets, and waits: labels that name a Desck or House card.

    Each link is judged by three facts: is it in bd, is it in Deck, and did both have it last time on the same two cards.
      in bd and in Deck               agreed: kept, remembered
      in bd only, remembered          removed by hand in Deck: removed in bd
      in bd only, not remembered      new in bd: set in Deck
      in Deck only, remembered        removed in bd: removed in Deck
      in Deck only, not remembered    set by hand in Deck: added to bd
    Only links whose waiting card is live on a mirror board that this run read, and whose target is a live mirror card
    or a waits: card that is not done, are judged; for any other the remembered state stays as it is. A waits: card that
    is free frees the ticket: its label goes in bd and its link in Deck. A card whose dependencies Deck did not give is
    not judged. Returns (result row, bd-apply lines)."""
    actions, bd_lines = [], []
    counts = {"kept": 0, "set in Deck": 0, "removed in Deck": 0, "to bd add": 0, "to bd remove": 0, "freed": 0,
              "not judged": 0, "failed": 0, "cycles": 0}
    by_id = {i["id"]: i for i in items}
    state, seen_done, warn = loaded if loaded else load_state()
    if warn:
        actions.append(warn)
    card_of = {iid: cards[0] for iid, cards in live.items() if cards and cards[0].get("id")}
    name_of = {c["id"]: iid for iid, c in card_of.items()}
    for name, t in targets.items():
        name_of.setdefault(t["id"], name)
    for cid in seen_ids:  # other mirror cards (archived, or archived as a duplicate in this run): known, never judged
        name_of.setdefault(cid, None)

    def target_card(name):
        if name in card_of:
            return card_of[name]["id"]
        t = targets.get(name)
        return t["id"] if t and not t["free"] else None

    plan = []  # (kind, issue, target, waiting card id, target card id)
    new_state = dict(state)
    judged = 0  # remembered links whose waiting card is judged in this run: the base of the unlink limit
    for iid, card in sorted(card_of.items()):
        issue = by_id[iid]
        if card.get("dependentCards") is None:
            # Deck gave no dependencies for this card (a listing that is not enriched): no link of it is judged, and
            # what is remembered stays, so nothing is read as removed.
            counts["not judged"] += 1
            continue
        judged += sum(1 for k in state if k.startswith(iid + "|"))
        in_bd = {b for b in blocks_of(issue)} | {w for w in waits_of(issue) if w != OUTSIDE}
        in_deck = set()
        for dep in card.get("dependentCards") or []:
            dep = dep.get("id") if isinstance(dep, dict) else dep
            if dep in name_of:
                if name_of[dep]:
                    in_deck.add(name_of[dep])
            else:
                actions.append("leave %s -> card %s: not a ticket or a waits: card, so not in bd" % (iid, dep))
        for w in sorted(waits_of(issue)):  # a waits: card that is free frees the ticket
            if w != OUTSIDE and w in targets and targets[w]["free"]:
                plan.append(("free", iid, w, card["id"], targets[w]["id"]))
                in_bd.discard(w)
                in_deck.discard(w)
            elif w != OUTSIDE and w not in targets:
                actions.append("check %s: waits:%s names no card on board %s" % (iid, w, WAIT_BOARDS[w.split("-", 1)[0]]))
        for t in sorted(in_bd | in_deck):
            tc = target_card(t)
            if tc is None:
                continue  # its card is archived, missing or done: not judged
            key = "%s|%s" % (iid, t)
            remembered = state.get(key) == [card["id"], tc]
            if t in in_bd and t in in_deck:
                counts["kept"] += 1
                new_state[key] = [card["id"], tc]
            elif t in in_bd:
                plan.append(("bd-remove" if remembered else "deck-add", iid, t, card["id"], tc))
            else:
                plan.append(("deck-remove" if remembered else "bd-add", iid, t, card["id"], tc))
        # remembered links of this card that neither side has any more
        for key in [k for k in state if k.startswith(iid + "|")]:
            t = key.split("|", 1)[1]
            if t not in in_bd and t not in in_deck and target_card(t) is not None:
                new_state.pop(key, None)

    removals = sum(1 for p in plan if p[0] in ("bd-remove", "deck-remove", "free"))
    if removals > max(UNLINK_LIMIT[0], UNLINK_LIMIT[1] * judged) and not allow_mass_unlink:
        err = ncctl.Fail("this run would remove %d of %d links (frees included); was the input filtered, or were many "
                         "Desck or House cards archived at once? Pass --allow-mass-unlink if the removals are real. No link "
                         "was changed" % (removals, judged), 2)
        return ["links", None, actions, counts, err], []

    ocs = "/ocs/v2.php/apps/deck/api/v1.0/cards/%d/dependentCards/%d"

    def holds(resp, ct):
        """Deck's answer shows the link: only then is it remembered as agreed."""
        deps = ncctl.ocs_data(resp).get("dependentCards") if isinstance(resp, dict) else None
        return isinstance(deps, list) and ct in [d.get("id") if isinstance(d, dict) else d for d in deps]

    for kind, iid, t, cw, ct in plan:
        label = t if t in by_id else "waits:" + t
        try:
            if kind == "deck-add":
                actions.append("set in Deck: %s waits for %s" % (iid, t))
                counts["set in Deck"] += 1
                if not dry:
                    if holds(ncctl.api("POST", ocs % (cw, ct)), ct):
                        new_state["%s|%s" % (iid, t)] = [cw, ct]
                    else:
                        actions.append("not remembered: Deck's answer does not show %s -> %s" % (iid, t))
            elif kind == "deck-remove":
                actions.append("remove in Deck: %s no longer waits for %s (removed in bd)" % (iid, t))
                counts["removed in Deck"] += 1
                if not dry:
                    ncctl.api("DELETE", ocs % (cw, ct))
                    new_state.pop("%s|%s" % (iid, t), None)
            elif kind == "bd-add":
                actions.append("to bd: %s waits for %s (set by hand in Deck)" % (iid, t))
                counts["to bd add"] += 1
                bd_lines.append("dep add %s %s" % (iid, t) if t in by_id else "label add %s %s" % (iid, label))
            elif kind == "bd-remove":  # stays remembered until bd shows it gone, so a lost bd-apply line is sent again
                actions.append("to bd: %s no longer waits for %s (removed by hand in Deck)" % (iid, t))
                counts["to bd remove"] += 1
                bd_lines.append("dep remove %s %s" % (iid, t) if t in by_id else "label remove %s %s" % (iid, label))
            elif kind == "free":
                actions.append("free %s: %s is done" % (iid, t))
                counts["freed"] += 1
                bd_lines.append("label remove %s %s" % (iid, label))
                if not dry and ct in [d.get("id") if isinstance(d, dict) else d for d in card_of[iid].get("dependentCards") or []]:
                    ncctl.api("DELETE", ocs % (cw, ct))
                new_state.pop("%s|%s" % (iid, t), None)
        except ncctl.Fail as e:  # one link that fails stops no other, and the state is still saved
            counts["failed"] += 1
            actions.append("failed: %s %s -> %s: %s" % (kind, iid, t, str(e)[:200]))
    for loop in cycles(items):
        counts["cycles"] += 1
        actions.append("cycle: %s" % " -> ".join(loop + loop[:1]))
    if not dry:
        save_state(new_state, {name for name, t in targets.items() if t["done"]})
    return ["links", None, actions, counts, None], bd_lines


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    dry = "--dry-run" in argv
    verbose = "--verbose" in argv
    mass = "--allow-mass-archive" in argv or "--allow-mass-delete" in argv  # the old name still works
    unlink = "--allow-mass-unlink" in argv
    usage = "usage: beads-board.py FILE|- [--dry-run] [--verbose] [--done-days=N] [--allow-mass-archive] [--allow-mass-unlink]"
    done_days = 14
    for a in argv:
        if a.startswith("--done-days="):
            try:
                done_days = int(a.split("=", 1)[1])
            except ValueError:
                done_days = -1
            if done_days < 0:
                print("--done-days wants a whole number of days, 0 or more\n" + usage, file=sys.stderr)
                return 64
        elif a.startswith("--") and a not in ("--dry-run", "--verbose", "--allow-mass-archive", "--allow-mass-delete",
                                              "--allow-mass-unlink"):
            print("unknown option %s\n%s" % (a, usage), file=sys.stderr)
            return 64
    if len(args) != 1:
        print(usage, file=sys.stderr)
        return 64
    try:
        items = load(args[0])
        result, bd_lines = sync(items, dry, done_days, allow_mass_archive=mass, allow_mass_unlink=unlink)
    except ncctl.Fail as e:
        print("beads-board: %s" % e, file=sys.stderr)
        return e.code
    code = 0
    for title, bid, actions, counts, err in result:
        if err:
            print("beads-board: %s: %s" % (title, err), file=sys.stderr)
            code = err.code
            continue
        for a in actions if verbose or len(actions) <= 40 else [a for a in actions if not a.startswith(("create card", "label "))]:
            print(("would " if dry else "did ") + a)
        # "done:" starts the line: the vault's post-commit hook (house-backup.sh) greps ^done: for its log.
        print("%s: %s, %d issues in, %s" % ("plan" if dry else "done", title, len(items),
                                         ", ".join("%s %d" % kv for kv in counts.items())))
        if bid:
            print("board id %d" % bid)
    # For the caller on the machine that holds bd: one change per line, run as "bd <line>". Ids only, never text.
    for line in bd_lines:  # a dry run prints them under another name, so no caller runs them
        print(("would bd-apply: " if dry else "bd-apply: ") + line)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
