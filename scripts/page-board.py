#!/usr/bin/env python3
"""Mirror one section of a Markdown page into a private Deck board, one way. Safe to run again.

The page stays the source of truth. Made for a page that lists what waits for one
person, so that the list is on the phone and Deck reminds of the dates:

  scripts/page-board.py - --board=Desk --section="Waits for you" --share=USER < page.md
  add --dry-run to print the plan and change nothing

Format of the section (a "## " heading), everything else on the page is ignored:

  ### List name                      one list on the board, in the order of the page
  - **Card title.** Text ...         one card; a "4. " in front of the title may change
    more text, indented              belongs to the same card
    Due: 2030-01-31 18:00            the due date, local time of --tz
    Seat: One, Two                   the labels; ends the item

Runs as the agent user through ncctl (same folder). The board belongs to the agent
and is shared with the users named in --share and with nobody else; a share that is
there and not named is reported, never removed. The script touches only cards that
the agent user owns: cards that a person adds stay as they are, and so do their
lists and the labels they add. Titles must be unique on the page.

A card that a person moved or ticked as done goes back on the next run. A card whose item left the page
goes to the list "Done" and is deleted --done-days days later (default 7). An item
that comes back gets its card back. --about=TEXT keeps one card with that text at the
end of the board, to say where to answer.

Comments stay on the cards. The last line counts the cards that carry comments of
somebody else than the agent; --comments prints them and changes nothing.
"""
import datetime
import importlib.machinery
import importlib.util
import os
import re
import sys
import zoneinfo

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("ncctl", os.path.join(HERE, "ncctl"))
_spec = importlib.util.spec_from_loader("ncctl", _loader)
ncctl = importlib.util.module_from_spec(_spec)
_loader.exec_module(ncctl)

DONE = "Done"
ABOUT_LIST, ABOUT_CARD = "About", "How this board works"
# The labels of this script are known by these colors; no default label of Deck has one of them.
COLORS = ["1f4fa8", "146c43", "8a5201", "6a4bc4", "a12a1c", "138c80", "c63e92", "56605b", "2f6fd6", "9a8c01"]
TITLE_LIMIT = 255           # Deck refuses longer card titles
LABEL_LIMIT = 100
# Stop instead of sending more than this many cards to Done in one run (a wrong --section would send them all).
GONE_LIMIT = (10, 0.5)      # (cards, share of the mirror's cards); --allow-mass-done overrides
ITEM = re.compile(r"^- \*\*(.+?)\*\*\s*(.*)$")
DUE = re.compile(r"(?:^|\s)Due: (\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})\.?(?=\s|$)")
SEAT = re.compile(r"(?:^|\s)Seat: ([^\n]+?)\s*$")


def key(title):
    """What a card is recognised by: the title without its running number, its final dot and its case."""
    return " ".join(re.sub(r"^\d+\.\s+", "", title).rstrip(".").split()).casefold()


def parse(text, section, tz):
    """[(list name, [item, ...]), ...] of the section. Stops with Fail rather than guess."""
    lists, item, inside, fence = [], None, False, False
    for n, line in enumerate(text.splitlines(), 1):
        if line.startswith("```"):
            fence = not fence
        if not fence and line.startswith("## "):
            inside = line[3:].strip() == section
            item = None
            continue
        if not inside:
            continue
        if not fence and line.startswith("### "):
            name = line[4:].strip()
            if name in (DONE, ABOUT_LIST) or name in [l for l, _ in lists]:
                raise ncctl.Fail("line %d: the list name is used twice or kept for the script" % n, 2)
            lists.append((name, []))
            item = None
            continue
        m = None if fence else ITEM.match(line)
        if m:
            if not lists:
                raise ncctl.Fail("line %d: an item stands before the first ### heading" % n, 2)
            item = {"title": m[1].strip(), "lines": [m[2]] if m[2] else [], "line": n}
            lists[-1][1].append(item)
        elif not fence and line.startswith("- "):
            raise ncctl.Fail("line %d: an item without a **title**" % n, 2)
        elif item is not None and (line.startswith("  ") or not line.strip()):
            item["lines"].append(line[2:])
        else:
            item = None     # a sentence between a heading and its items
    seen = {}
    for _, items in lists:
        for i in items:
            body, i["seats"], i["due"] = "\n".join(i.pop("lines")).strip(), [], None
            m = SEAT.search(body)
            if m:
                i["seats"] = [s.strip()[:LABEL_LIMIT] for s in m[1].split(",") if s.strip()]
                body = body[:m.start()].rstrip()
            m = DUE.search(body)
            if m:
                try:
                    local = datetime.datetime.strptime(m[1] + " " + m[2], "%Y-%m-%d %H:%M").replace(tzinfo=tz)
                except ValueError:
                    raise ncctl.Fail("line %d: the due date does not exist" % i["line"], 2)
                i["due"] = local.astimezone(datetime.timezone.utc)
                body = (body[:m.start()] + body[m.end():]).strip()
            elif re.search(r"(?:^|\s)Due:", body):
                raise ncctl.Fail("line %d: want Due: YYYY-MM-DD HH:MM" % i["line"], 2)
            if re.search(r"^\s*Seat:", body, re.M):
                raise ncctl.Fail("line %d: Seat: has to be the last line of its item" % i["line"], 2)
            i["text"] = body
            i["title"] = re.sub(r"(?<!\.)\.$", "", i["title"])[:TITLE_LIMIT]
            k = key(i["title"])
            if not k or k in seen or k == key(ABOUT_CARD):
                raise ncctl.Fail("line %d: the title is empty or used twice (line %s)" % (i["line"], seen.get(k, "?")), 2)
            seen[k] = i["line"]
    if not seen:
        raise ncctl.Fail("no items under the heading ## %s; nothing was changed" % section, 2)
    return lists


def when(value):
    """A date of the Deck API as UTC, or None."""
    if not value:
        return None
    try:
        t = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S+00:00") if t else None


def uid(owner):
    return owner.get("uid") if isinstance(owner, dict) else owner


class Board:
    def __init__(self, name, color, shares, dry):
        self.name, self.color, self.shares, self.dry = name, color, shares, dry
        self.actions, self.bid, self.stacks, self.labels, self.cards = [], None, {}, {}, []

    def path(self, *parts):
        return "/".join(["%s/boards/%d" % (ncctl.DECK, self.bid)] + [str(p) for p in parts])

    def do(self, what, method, path, body=None):
        self.actions.append(what)
        return {} if self.dry else ncctl.api(method, path, body)

    def open(self):
        found = [b for b in ncctl.api("GET", ncctl.DECK + "/boards") if b["title"] == self.name and not b.get("archived")
                 and not b.get("deletedAt")     # a deleted board is listed until Deck clears it out
                 and uid(b.get("owner") or ncctl.USER) == ncctl.USER]
        if len(found) > 1:
            raise ncctl.Fail("more than one board called %r; remove or rename the extras first" % self.name, 2)
        if found:
            self.bid = found[0]["id"]
        else:
            self.actions.append("create the board")
            if self.dry:
                return
            self.bid = ncctl.api("POST", ncctl.DECK + "/boards", {"title": self.name, "color": self.color})["id"]
        board = ncctl.api("GET", self.path())
        self.labels = {l["title"]: l["id"] for l in board.get("labels") or []}
        for s in ncctl.api("GET", self.path("stacks")):
            self.stacks.setdefault(s["title"], s["id"])
            self.cards += [dict(c, stackId=s["id"], list=s["title"]) for c in s.get("cards") or []]
        have = set()
        for a in board.get("acl") or []:
            p = a.get("participant")
            have.add((p.get("type"), p.get("primaryKey")) if isinstance(p, dict) else (a.get("type"), p))
        for t, name in sorted(have, key=str):
            if (t, name) not in {(0, u) for u in self.shares} and (t, name) != (0, ncctl.USER):
                self.actions.append("WARNING: also shared with %s" % name)
        for user in self.shares:
            if (0, user) not in have:
                self.do("share with user %s" % user, "POST", self.path("acl"),
                        {"type": 0, "participant": user, "permissionEdit": True, "permissionShare": False, "permissionManage": False})

    def need_lists(self, names):
        for order, name in enumerate(names):
            if name not in self.stacks:
                made = self.do("create a list", "POST", self.path("stacks") if self.bid else "", {"title": name, "order": order})
                self.stacks[name] = made.get("id")

    def need_labels(self, names):
        for name in names:
            if name not in self.labels:
                made = self.do("create a label", "POST", self.path("labels") if self.bid else "",
                               {"title": name, "color": COLORS[len(self.labels) % len(COLORS)]})
                self.labels[name] = made.get("id")

    def put(self, card, what, **new):
        body = {"title": card["title"], "type": "plain", "owner": ncctl.USER, "description": card.get("description") or "",
                "order": card.get("order", 0), "duedate": card.get("duedate"), "done": card.get("done")}
        body.update(new)
        self.do(what, "PUT", self.path("stacks", card["stackId"], "cards", card["id"]), body)
        card.update(new)

    def move(self, card, name, order):
        # Deck moves a card to the stack named in the URL; the stackId in the body alone does not move it.
        self.do("move a card", "PUT", self.path("stacks", self.stacks[name], "cards", card["id"], "reorder"),
                {"order": order, "stackId": self.stacks[name]})
        card["stackId"], card["list"] = self.stacks[name], name


def sync(board, lists, about, done_days, now, allow_mass_done=False):
    counts = dict.fromkeys(("new", "changed", "moved", "to done", "deleted", "unchanged"), 0)
    board.open()
    ours = [c for c in board.cards if uid(c.get("owner")) == ncctl.USER]
    seats = list(dict.fromkeys(s for _, items in lists for i in items for s in i["seats"]))
    want = [(name, n, i) for name, items in lists for n, i in enumerate(items)]
    if about:
        want.append((ABOUT_LIST, 0, {"title": ABOUT_CARD, "text": about, "seats": [], "due": None}))
    wanted = {key(i["title"]) for _, _, i in want}
    gone = [c for c in ours if c["list"] != DONE and key(c["title"]) not in wanted]
    if not allow_mass_done and len(gone) > max(GONE_LIMIT[0], GONE_LIMIT[1] * len(ours)):
        raise ncctl.Fail("this run would send %d of %d cards to Done; is --section right? Pass --allow-mass-done if it is. "
                         "Nothing was changed" % (len(gone), len(ours)), 2)
    board.need_lists([name for name, _ in lists] + [DONE] + ([ABOUT_LIST] if about else []))
    board.need_labels(seats)
    have = {}
    for c in sorted(ours, key=lambda c: (c["list"] == DONE, c["id"])):
        have.setdefault(key(c["title"]), c)     # a second card of the same title is treated as gone
    used = set()
    for name, order, i in want:
        card = have.get(key(i["title"]))
        if card is None:
            counts["new"] += 1
            made = board.do("create a card", "POST", board.path("stacks", board.stacks[name], "cards") if board.bid else "",
                            {"title": i["title"], "type": "plain", "order": order, "description": i["text"], "duedate": iso(i["due"])})
            card = {"id": made.get("id"), "stackId": board.stacks[name], "list": name, "labels": []}
            changed = moved = False
        else:
            used.add(card["id"])
            changed = moved = False
            if card["list"] != name:
                moved = True
                board.move(card, name, order)
            if (card["title"], card.get("description") or "", when(card.get("duedate")), when(card.get("done"))) != (i["title"], i["text"], i["due"], None):
                changed = True
                board.put(card, "change a card", title=i["title"], description=i["text"], duedate=iso(i["due"]), done=None)
            counts["moved"] += moved
        on = {l["title"]: l["id"] for l in card.get("labels") or []}
        mine = {l["title"] for l in card.get("labels") or [] if str(l.get("color", "")).lower().lstrip("#") in COLORS}
        for s in i["seats"]:
            if s not in on:
                changed = True
                board.do("label a card", "PUT", board.path("stacks", card["stackId"], "cards", card["id"], "assignLabel") if board.bid else "",
                         {"labelId": board.labels[s]})
        for s in sorted((mine | (set(on) & set(seats))) - set(i["seats"])):
            changed = True
            board.do("unlabel a card", "PUT", board.path("stacks", card["stackId"], "cards", card["id"], "removeLabel"), {"labelId": on[s]})
        counts["changed"] += changed and key(i["title"]) in have
        counts["unchanged"] += key(i["title"]) in have and not (moved or changed)
    for c in ours:
        if c["id"] in used:
            continue
        finished = when(c.get("done"))
        if c["list"] == DONE and finished:
            if now - finished >= datetime.timedelta(days=done_days):
                counts["deleted"] += 1
                board.do("delete a card", "DELETE", board.path("stacks", c["stackId"], "cards", c["id"]))
                if not board.dry:
                    board.cards.remove(c)   # nobody asks for its comments any more
            continue
        counts["to done"] += 1
        if c["list"] != DONE:
            board.move(c, DONE, 0)
        board.put(c, "finish a card", done=iso(now))
    return counts


def comments(board):
    """[(card, author, text)] of comments that the agent user did not write."""
    out = []
    for c in board.cards:
        if not c.get("commentsCount"):
            continue
        data = ncctl.api("GET", "/ocs/v2.php/apps/deck/api/v1.0/cards/%d/comments?limit=50" % c["id"])
        for x in (data.get("ocs") or {}).get("data") or []:
            if x.get("actorId") != ncctl.USER:
                out.append((c, x.get("actorId"), x.get("message") or ""))
    return out


def main(argv):
    usage = ("usage: page-board.py FILE|- --board=NAME --section=HEADING --share=USER[,USER] [--about=TEXT] [--color=HEX]\n"
             "                     [--tz=Europe/Berlin] [--done-days=7] [--allow-mass-done] [--dry-run] [--comments]")
    opt = {"board": "", "section": "", "share": "", "about": "", "color": "1f4fa8", "tz": "Europe/Berlin", "done-days": "7"}
    flags, files = set(), []
    for a in argv:
        name, eq, value = a[2:].partition("=")
        if a.startswith("--") and eq and name in opt:
            opt[name] = value
        elif a in ("--dry-run", "--comments", "--allow-mass-done"):
            flags.add(a)
        elif a == "-" or not a.startswith("-"):
            files.append(a)
        else:
            print("unknown option %s\n%s" % (a.split("=")[0], usage), file=sys.stderr)
            return 64
    shares = [u.strip() for u in opt["share"].split(",") if u.strip()]
    if len(files) != 1 or not (opt["board"] and opt["section"] and shares) or not opt["done-days"].isdigit() \
            or not re.fullmatch(r"[0-9a-fA-F]{6}", opt["color"]):
        print(usage, file=sys.stderr)
        return 64
    dry = "--dry-run" in flags or "--comments" in flags
    try:
        try:
            tz = zoneinfo.ZoneInfo(opt["tz"])
            if files[0] == "-":
                text = sys.stdin.read()
            else:
                with open(files[0], encoding="utf-8") as f:
                    text = f.read()
        except (zoneinfo.ZoneInfoNotFoundError, OSError, ValueError) as e:
            raise ncctl.Fail("cannot read the page or the time zone: %s" % type(e).__name__, 2)
        lists = parse(text, opt["section"], tz)
        board = Board(opt["board"], opt["color"], shares, dry)
        if "--comments" in flags:
            board.open()
            for c, who, what in comments(board):
                print("%s | %s | %s" % (c["title"], who, " ".join(what.split())))
            return 0
        counts = sync(board, lists, opt["about"], int(opt["done-days"]), datetime.datetime.now(datetime.timezone.utc),
                      "--allow-mass-done" in flags)
        counts["cards with comments"] = len({c["id"] for c, _, _ in comments(board)}) if board.bid else 0
    except ncctl.Fail as e:
        print("page-board: %s" % e, file=sys.stderr)
        return e.code
    # No titles here: the output may end in a log, and the page is private.
    for a in dict.fromkeys(board.actions):
        print("%s %s (%d)" % ("would" if dry else "did", a, board.actions.count(a)))
    # "done:" starts the line, as in beads-board.py: a hook can grep it for its log.
    print("%s: %s, %d items, %s" % ("plan" if dry else "done", board.name, sum(len(i) for _, i in lists),
                                    ", ".join("%s %d" % kv for kv in counts.items())))
    if board.bid:
        print("board id %d" % board.bid)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
