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

Columns: Ready (open, nothing open blocking it), In progress, Blocked (open with
an open "blocks" dependency, or under a blocked parent), Deferred, Done (closed in the last --done-days
days, default 14). Labels: priority (P0 to P4), issue type, desk. The issue's own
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


def columns(items, now, done_days):
    """{issue id: column} for every issue shown on some board, worked out over the whole input (a parent may sit on
    another board). Issues with an unknown status are left out."""
    open_ids = {i["id"] for i in items if i.get("status") != "closed"}
    want = {}
    for issue in items:
        col = column(issue, open_ids, now, done_days)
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


def card_text(issue):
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
    return text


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


def sync(items, dry, done_days, now=None, allow_mass_archive=False):
    """Mirror the issues onto their boards. Returns [(board title, board id or None, actions, counts, error or None)]."""
    api, deck = ncctl.api, ncctl.DECK
    now = now or datetime.datetime.now(datetime.timezone.utc)
    by_id = {i["id"]: i for i in items}
    known = set(by_id)
    cols = columns(items, now, done_days)
    boards = api("GET", deck + "/boards")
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
    for iid in sorted(cols):
        if iid not in live and iid in archived:
            # the card with the most comments, so a thread is never split between two cards; then the newest
            card = min(archived[iid], key=lambda c: (-(c.get("commentsCount") or 0), -c["id"]))
            if card["board"] not in ok:
                continue
            act(card["board"], "unarchive %s" % iid, "unarchive")
            if not dry:
                api("PUT", card_url(card) + "/unarchive")
            live[iid] = [dict(card, archived=False)]
            unarchived.add(card["id"])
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
        moved = dict(card, title=card_title(by_id[iid]), description=card_text(by_id[iid]), board=target, boardId=bid,
                     stack=col, stackId=stacks.get(col))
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

    def by_priority(iid):
        issue = by_id[iid]
        return (issue.get("priority") if isinstance(issue.get("priority"), int) else 9, iid)

    managed = {"P%d" % p for p in PRIORITY_COLORS} | set(TYPE_COLORS) | {d for i in items for d in desks(i)} | \
        {s[2] for s in SEATS if s[2]}
    for b in ok:
        bid, stacks, labels = infos[b]
        counts = per[b][3]
        mine = sorted((iid for iid in cols if route(by_id[iid])[0] == b), key=by_priority)
        for order, iid in enumerate(mine):
            issue, col = by_id[iid], cols[iid]
            title, text, lab = card_title(issue), card_text(issue), wanted_labels(issue)

            def label_id(name):
                if name not in labels:
                    act(b, "create label %s" % name)
                    if not dry:
                        labels[name] = api("POST", "%s/boards/%d/labels" % (deck, bid), {"title": name, "color": DESK_COLOR})["id"]
                return labels.get(name)

            if iid not in live:
                act(b, "create card in %s: %s" % (col, title[:70]), "create")
                if not dry:
                    card = api("POST", "%s/boards/%d/stacks/%d/cards" % (deck, bid, stacks[col]),
                               {"title": title, "type": "plain", "order": order, "description": text})
                    for l in lab:
                        api("PUT", "%s/boards/%d/stacks/%d/cards/%d/assignLabel" % (deck, bid, stacks[col], card["id"]),
                            {"labelId": label_id(l)})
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
                if l in managed and l not in lab:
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
    return result


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    dry = "--dry-run" in argv
    verbose = "--verbose" in argv
    mass = "--allow-mass-archive" in argv or "--allow-mass-delete" in argv  # the old name still works
    usage = "usage: beads-board.py FILE|- [--dry-run] [--verbose] [--done-days=N] [--allow-mass-archive]"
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
        elif a.startswith("--") and a not in ("--dry-run", "--verbose", "--allow-mass-archive", "--allow-mass-delete"):
            print("unknown option %s\n%s" % (a, usage), file=sys.stderr)
            return 64
    if len(args) != 1:
        print(usage, file=sys.stderr)
        return 64
    try:
        items = load(args[0])
        result = sync(items, dry, done_days, allow_mass_archive=mass)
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
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
