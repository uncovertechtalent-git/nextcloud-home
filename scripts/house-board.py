#!/usr/bin/env python3
"""Create or complete the shared Deck board for the house. Safe to run again.

Runs as the agent user through ncctl (same folder), on the machine that hosts
the stack. It looks up what exists by name and only adds what is missing:
the board, its stacks (in order), its labels, and the shares. It never deletes
or renames anything and never moves a card.

  scripts/house-board.py            apply
  scripts/house-board.py --dry-run  print what it would add

The board belongs to the agent account and is shared with the groups named
below. Change BOARD, STACKS, LABELS or SHARES to taste and run it again.
"""
import importlib.machinery
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("ncctl", os.path.join(HERE, "ncctl"))
_spec = importlib.util.spec_from_loader("ncctl", _loader)
ncctl = importlib.util.module_from_spec(_spec)
_loader.exec_module(ncctl)

BOARD = ("House", "0082c9")
STACKS = ["Inbox", "To do", "Doing", "Waiting", "Done"]
LABELS = [("infra", "31CC7C"), ("network", "317CCC"), ("security", "FF7A66"), ("agents", "F1DB50"), ("home", "A44B9E")]
# (type, name, permission): groups see and edit; admins manage the board.
SHARES = [("group", "house", "edit"), ("group", "admin", "manage")]
PERMS = ncctl.PERMS


def plan_and_apply(dry):
    api, deck = ncctl.api, ncctl.DECK
    actions = []
    boards = [b for b in api("GET", deck + "/boards") if b["title"] == BOARD[0] and not b.get("archived")]
    if len(boards) > 1:
        raise ncctl.Fail("more than one board called %r; remove or rename the extras first" % BOARD[0])
    if boards:
        bid = boards[0]["id"]
    else:
        actions.append("create board %s" % BOARD[0])
        if dry:
            bid = None
        else:
            bid = api("POST", deck + "/boards", {"title": BOARD[0], "color": BOARD[1]})["id"]
    board = api("GET", "%s/boards/%d" % (deck, bid)) if bid else {"labels": [], "acl": []}
    stacks = api("GET", "%s/boards/%d/stacks" % (deck, bid)) if bid else []
    have = {s["title"] for s in stacks}
    for order, title in enumerate(STACKS):
        if title not in have:
            actions.append("create stack %s" % title)
            if not dry:
                api("POST", "%s/boards/%d/stacks" % (deck, bid), {"title": title, "order": order})
    have = {l["title"] for l in board.get("labels", [])}
    for title, color in LABELS:
        if title not in have:
            actions.append("create label %s" % title)
            if not dry:
                api("POST", "%s/boards/%d/labels" % (deck, bid), {"title": title, "color": color})
    shared = {(0 if a["participant"]["type"] == 0 else 1, a["participant"]["primaryKey"]) for a in board.get("acl", [])
              if isinstance(a.get("participant"), dict)}
    shared |= {(a.get("type"), a.get("participant")) for a in board.get("acl", []) if not isinstance(a.get("participant"), dict)}
    for kind, name, level in SHARES:
        t = 0 if kind == "user" else 1
        if (t, name) not in shared:
            actions.append("share with %s %s (%s)" % (kind, name, level))
            if not dry:
                edit, share, manage = PERMS[level]
                api("POST", "%s/boards/%d/acl" % (deck, bid), {"type": t, "participant": name, "permissionEdit": edit, "permissionShare": share, "permissionManage": manage})
    return bid, actions


def main(argv):
    dry = "--dry-run" in argv
    try:
        bid, actions = plan_and_apply(dry)
    except ncctl.Fail as e:
        print("house-board: %s" % e, file=sys.stderr)
        return e.code
    for a in actions:
        print(("would " if dry else "did ") + a)
    if not actions:
        print("nothing to do, the board is complete")
    if bid:
        print("board id %d" % bid)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
