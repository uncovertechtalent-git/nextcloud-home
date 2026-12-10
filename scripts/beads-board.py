#!/usr/bin/env python3
"""Mirror a beads issue list into a private Deck board, one way. Safe to run again.

Beads (https://github.com/steveyegge/beads) stays the source of truth. The input
is the JSON that `bd list --all --limit 0 --json` prints, from a file or stdin:

  bd list --all --limit 0 --json | ssh HOST 'scripts/beads-board.py -'            apply
  bd list --all --limit 0 --json | ssh HOST 'scripts/beads-board.py - --dry-run'  print the plan

Runs as the agent user through ncctl (same folder). The board belongs to the
agent and is shared with the groups in SHARES only. Each issue becomes one card
titled "<id> · <title>"; the script only ever touches cards whose title starts
with an issue id that is in the input, so cards a person adds by hand stay. Feed
it the full list (closed issues included), or it stops before deleting much. Per run it creates missing cards, rewrites cards whose
text or labels changed, moves cards whose column changed, and deletes cards of
issues that left the board (closed longer ago than --done-days, or gone).

Routes: an issue with the label "publishing" goes to the board Publishing instead of
Beads (ROUTES below). Each board is synced on its own pass over the same full input, so
a card of an issue that changed route is deleted from the old board and created on the
new one; column, labels and text follow the same rules on both boards.

Columns: Ready (open, nothing open blocking it), In progress, Blocked (open with
an open "blocks" dependency, or under a blocked parent), Deferred, Done (closed in the last --done-days
days, default 14). Labels: priority (P0 to P4) and issue type. The issue's own
labels, its parent and its dates are written into the card text.
"""
import datetime
import importlib.machinery
import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("ncctl", os.path.join(HERE, "ncctl"))
_spec = importlib.util.spec_from_loader("ncctl", _loader)
ncctl = importlib.util.module_from_spec(_spec)
_loader.exec_module(ncctl)

BOARD = ("Beads", "6f5b9a")
# (label, board): an issue carrying the label is mirrored to that board and not to BOARD. First match wins.
ROUTES = [("publishing", ("Publishing", "e9322d"))]
STACKS = ["Ready", "In progress", "Blocked", "Deferred", "Done"]
PRIORITY_COLORS = {0: "e9322d", 1: "f58b0a", 2: "f1db50", 3: "31cc7c", 4: "999999"}
TYPE_COLORS = {"epic": "6f5b9a", "feature": "317ccc", "task": "0082c9", "bug": "ff7a66", "chore": "999999"}
SHARES = [("group", "admin", "manage")]
SEP = " · "
TEXT_LIMIT = 6000
TITLE_LIMIT = 255           # Deck refuses longer card titles
KNOWN_STATUS = {"open", "in_progress", "blocked", "deferred", "closed"}
# Stop instead of deleting more than this many mirror cards in one run (a filtered bd list would empty Done).
DELETE_LIMIT = (25, 0.2)    # (cards, share of the mirror's cards); --allow-mass-delete overrides
PERMS = ncctl.PERMS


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


def column(issue, open_ids, now, done_days):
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
    if status == "blocked" or any(b in open_ids for b in blockers):
        return "Blocked"
    return "Ready"


def card_text(issue):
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
    return text


def wanted_labels(issue):
    labels = []
    if isinstance(issue.get("priority"), int) and issue["priority"] in PRIORITY_COLORS:
        labels.append("P%d" % issue["priority"])
    if issue.get("issue_type") in TYPE_COLORS:
        labels.append(issue["issue_type"])
    return labels


def route(issue):
    """The board (title, color) an issue is mirrored to."""
    labels = issue.get("labels") or []
    return next((board for label, board in ROUTES if label in labels), BOARD)


def ensure_board(dry, actions, board_def=BOARD):
    """Board, stacks, labels, shares: adds only what is missing. Returns (board id or None, stack ids, label ids)."""
    api, deck = ncctl.api, ncctl.DECK
    boards = [b for b in api("GET", deck + "/boards") if b["title"] == board_def[0] and not b.get("archived")]
    if len(boards) > 1:
        raise ncctl.Fail("more than one board called %r; remove or rename the extras first" % board_def[0], 2)
    if boards:
        bid = boards[0]["id"]
    elif dry:
        actions.append("create board %s" % board_def[0])
        return None, {}, {}
    else:
        bid = api("POST", deck + "/boards", {"title": board_def[0], "color": board_def[1]})["id"]
        actions.append("create board %s" % board_def[0])
    board = api("GET", "%s/boards/%d" % (deck, bid))
    stacks = {s["title"]: s["id"] for s in api("GET", "%s/boards/%d/stacks" % (deck, bid))}
    for order, title in enumerate(STACKS):
        if title not in stacks:
            actions.append("create stack %s" % title)
            if not dry:
                stacks[title] = api("POST", "%s/boards/%d/stacks" % (deck, bid), {"title": title, "order": order})["id"]
    labels = {l["title"]: l["id"] for l in board.get("labels", [])}
    for title, color in [("P%d" % p, c) for p, c in PRIORITY_COLORS.items()] + list(TYPE_COLORS.items()):
        if title not in labels:
            actions.append("create label %s" % title)
            if not dry:
                labels[title] = api("POST", "%s/boards/%d/labels" % (deck, bid), {"title": title, "color": color})["id"]
    shared = set()
    for a in board.get("acl", []):
        p = a.get("participant")
        shared.add((p.get("type"), p.get("primaryKey")) if isinstance(p, dict) else (a.get("type"), p))
    for kind, name, level in SHARES:
        t = 0 if kind == "user" else 1
        if (t, name) not in shared:
            actions.append("share with %s %s (%s)" % (kind, name, level))
            if not dry:
                edit, share, manage = PERMS[level]
                api("POST", "%s/boards/%d/acl" % (deck, bid), {"type": t, "participant": name, "permissionEdit": edit,
                                                               "permissionShare": share, "permissionManage": manage})
    return bid, stacks, labels


def sync(items, dry, done_days, now=None, allow_mass_delete=False, board_def=BOARD):
    """Mirror the issues routed to board_def onto that board. Every input id counts as known, so a card of an
    issue routed elsewhere is deleted here."""
    api, deck = ncctl.api, ncctl.DECK
    now = now or datetime.datetime.now(datetime.timezone.utc)
    actions, counts = [], {"create": 0, "update": 0, "relabel": 0, "move": 0, "delete": 0, "unchanged": 0, "unknown status": 0}
    bid, stacks, labels = ensure_board(dry, actions, board_def)
    open_ids = {i["id"] for i in items if i.get("status") != "closed"}
    want = {}
    for issue in items:
        col = column(issue, open_ids, now, done_days)
        if col == "?":
            if route(issue) != board_def:  # counted and reported once, on the issue's own board
                continue
            counts["unknown status"] += 1
            actions.append("skip %s: unknown status %r" % (issue["id"], issue.get("status")))
        elif col:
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
    # Columns are worked out over every issue (a parent may sit on another board); then keep this board's own.
    want = {iid: v for iid, v in want.items() if route(v[1]) == board_def}
    known = {i["id"] for i in items}
    have = {}  # issue id -> (stack title, card)
    if bid:
        for s in api("GET", "%s/boards/%d/stacks" % (deck, bid)):
            for c in s.get("cards") or []:
                # Only cards titled with an issue id from the input are the mirror's; anything else on the board stays.
                cid = card_issue_id(c.get("title", ""), known)
                if cid:
                    if cid in have:  # a second card for the same issue: the mirror keeps one
                        _, extra = have[cid]
                        actions.append("delete duplicate card %s" % extra["title"][:60])
                        counts["delete"] += 1
                        if not dry:
                            api("DELETE", "%s/boards/%d/stacks/%d/cards/%d" % (deck, bid, extra["stackId"], extra["id"]))
                    have[cid] = (s["title"], dict(c, stackId=s["id"]))

    gone = [iid for iid in have if iid not in want]
    if not allow_mass_delete and len(gone) > max(DELETE_LIMIT[0], DELETE_LIMIT[1] * len(have)):
        raise ncctl.Fail("this run would delete %d of %d mirror cards; was the input filtered? Feed bd list --all --limit 0 "
                         "--json, or pass --allow-mass-delete. Nothing was changed" % (len(gone), len(have)), 2)

    def by_priority(entry):
        issue = entry[1][1]
        return (issue.get("priority") if isinstance(issue.get("priority"), int) else 9, issue["id"])

    for order, (iid, (col, issue)) in enumerate(sorted(want.items(), key=by_priority)):
        title = ("%s%s%s" % (iid, SEP, " ".join(issue["title"].split())))[:TITLE_LIMIT]
        text = card_text(issue)
        lab = wanted_labels(issue)
        if iid not in have:
            counts["create"] += 1
            actions.append("create card in %s: %s" % (col, title[:70]))
            if not dry:
                card = api("POST", "%s/boards/%d/stacks/%d/cards" % (deck, bid, stacks[col]),
                           {"title": title, "type": "plain", "order": order, "description": text})
                for l in lab:
                    api("PUT", "%s/boards/%d/stacks/%d/cards/%d/assignLabel" % (deck, bid, stacks[col], card["id"]), {"labelId": labels[l]})
            continue
        current_col, card = have[iid]
        changed = False
        if card.get("title") != title or (card.get("description") or "") != text:
            changed = True
            counts["update"] += 1
            actions.append("update card %s" % title[:70])
            if not dry:
                owner = card.get("owner")
                owner = owner.get("uid") if isinstance(owner, dict) else (owner or ncctl.USER)
                api("PUT", "%s/boards/%d/stacks/%d/cards/%d" % (deck, bid, card["stackId"], card["id"]),
                    {"title": title, "type": "plain", "owner": owner, "description": text, "order": card.get("order", order),
                     "duedate": card.get("duedate")})
        have_labels = {l.get("title"): l.get("id") for l in card.get("labels") or []}
        managed = {"P%d" % p for p in PRIORITY_COLORS} | set(TYPE_COLORS)
        relabelled = False
        for l in lab:
            if l not in have_labels:
                changed = relabelled = True
                actions.append("label %s %s" % (iid, l))
                if not dry:
                    api("PUT", "%s/boards/%d/stacks/%d/cards/%d/assignLabel" % (deck, bid, card["stackId"], card["id"]), {"labelId": labels[l]})
        for l, lid in have_labels.items():
            if l in managed and l not in lab:
                changed = relabelled = True
                actions.append("unlabel %s %s" % (iid, l))
                if not dry:
                    api("PUT", "%s/boards/%d/stacks/%d/cards/%d/removeLabel" % (deck, bid, card["stackId"], card["id"]), {"labelId": lid})
        if relabelled:
            counts["relabel"] += 1
        if current_col != col:
            changed = True
            counts["move"] += 1
            actions.append("move %s: %s -> %s" % (iid, current_col, col))
            if not dry:
                # Deck moves a card to the stack named in the URL; the stackId in the body alone does not move it.
                api("PUT", "%s/boards/%d/stacks/%d/cards/%d/reorder" % (deck, bid, stacks[col], card["id"]),
                    {"order": order, "stackId": stacks[col]})
        if not changed:
            counts["unchanged"] += 1
    for iid, (_, card) in sorted(have.items()):
        if iid not in want:
            counts["delete"] += 1
            actions.append("delete card %s" % card["title"][:70])
            if not dry:
                api("DELETE", "%s/boards/%d/stacks/%d/cards/%d" % (deck, bid, card["stackId"], card["id"]))
    return bid, actions, counts


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    dry = "--dry-run" in argv
    verbose = "--verbose" in argv
    usage = "usage: beads-board.py FILE|- [--dry-run] [--verbose] [--done-days=N] [--allow-mass-delete]"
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
        elif a.startswith("--") and a not in ("--dry-run", "--verbose", "--allow-mass-delete"):
            print("unknown option %s\n%s" % (a, usage), file=sys.stderr)
            return 64
    if len(args) != 1:
        print(usage, file=sys.stderr)
        return 64
    try:
        items = load(args[0])
    except ncctl.Fail as e:
        print("beads-board: %s" % e, file=sys.stderr)
        return e.code
    # Routed boards first: an issue that moves gets its new card before the old one is deleted.
    for board_def in [b for _, b in ROUTES] + [BOARD]:
        try:
            bid, actions, counts = sync(items, dry, done_days, allow_mass_delete="--allow-mass-delete" in argv,
                                        board_def=board_def)
        except ncctl.Fail as e:
            print("beads-board: %s: %s" % (board_def[0], e), file=sys.stderr)
            return e.code
        for a in actions if verbose or len(actions) <= 40 else [a for a in actions if not a.startswith(("create card", "label "))]:
            print(("would " if dry else "did ") + a)
        # "done:" starts the line: the vault's post-commit hook (house-backup.sh) greps ^done: for its log.
        print("%s: %s, %d issues in, %s" % ("plan" if dry else "done", board_def[0], len(items),
                                         ", ".join("%s %d" % kv for kv in counts.items())))
        if bid:
            print("board id %d" % bid)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
