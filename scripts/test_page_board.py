"""Tests for page-board.py against a small in-memory fake of the Deck API.

Run:  python3 -m unittest scripts/test_page_board.py
No network, no Nextcloud. Pages, titles and names are made up.
"""
import contextlib
import datetime
import importlib.machinery
import importlib.util
import io
import os
import re
import tempfile
import unittest
import zoneinfo

HERE = os.path.dirname(os.path.abspath(__file__))
_l = importlib.machinery.SourceFileLoader("page_board", os.path.join(HERE, "page-board.py"))
_s = importlib.util.spec_from_loader("page_board", _l)
pb = importlib.util.module_from_spec(_s)
_l.exec_module(pb)
D = pb.ncctl.DECK
TZ = zoneinfo.ZoneInfo("Europe/Berlin")

PAGE = """# A page
- **Not in the section.** Ignored.

## Open

### First

A sentence that is no card.

- **Water the plants.** Due: 2030-01-31 18:00.
  Only the ones inside.

  Twice a week.
  Seat: Garden, House
- **Call the shop.**
  Ask for the price.

### Second

- **4. Paint the door.** Green. https://example.org/a Seat: House

## Notes

- **Also ignored.** Text
"""


class Deck:
    """Boards, lists, cards, labels, shares; the answers have the shape of Deck 1.19."""

    def __init__(self):
        self.boards, self.stacks, self.cards, self.labels, self.acl, self.writes, self.n = {}, {}, {}, {}, [], 0, 10
        self.notes, self.colors = {}, {}

    def id(self):
        self.n += 1
        return self.n

    def add(self, stack, title, owner="agent", **more):
        c = dict({"id": self.id(), "stackId": stack, "title": title, "description": "", "owner": {"uid": owner}, "order": 0,
                  "duedate": None, "done": None, "lab": set()}, **more)
        self.cards[c["id"]] = c
        return c

    def out(self, c):
        return dict({k: v for k, v in c.items() if k != "lab"}, labels=[{"id": i, "title": self.labels[i], "color": self.colors.get(i, "F1DB50")} for i in c["lab"]],
                    commentsCount=len(self.notes.get(c["id"], [])))

    def stack(self, title):
        return next(i for i, t in self.stacks.items() if t == title)

    def titles(self, stack):
        return [c["title"] for c in self.cards.values() if self.stacks[c["stackId"]] == stack]

    def api(self, method, path, body=None, ok=None):
        if method != "GET":
            self.writes += 1
        if "/comments" in path:
            cid = int(re.search(r"cards/(\d+)/", path)[1])
            return {"ocs": {"data": [{"actorId": a, "message": t} for a, t in self.notes.get(cid, [])]}}
        if path == D + "/boards":
            if method == "GET":
                return [{"id": i, "title": t, "archived": False, "owner": {"uid": o}} for i, (t, o) in self.boards.items()]
            i = self.id()
            self.boards[i] = (body["title"], "agent")
            return {"id": i}
        rest = re.fullmatch(re.escape(D) + r"/boards/\d+(?:/(.*))?", path)[1] or ""
        if rest == "":
            return {"labels": [{"id": i, "title": t} for i, t in self.labels.items()],
                    "acl": [{"participant": {"type": t, "primaryKey": p}} for t, p in self.acl]}
        if rest == "acl":
            assert body["permissionShare"] is False and body["permissionManage"] is False
            self.acl.append((body["type"], body["participant"]))
            return {}
        if rest == "labels":
            i = self.id()
            self.labels[i], self.colors[i] = body["title"], body["color"].upper()
            return {"id": i}
        if rest == "stacks":
            if method == "GET":
                return [{"id": i, "title": t, "cards": [self.out(c) for c in self.cards.values() if c["stackId"] == i]} for i, t in self.stacks.items()]
            i = self.id()
            self.stacks[i] = body["title"]
            return {"id": i}
        sid, cid, verb = re.fullmatch(r"stacks/(\d+)/cards(?:/(\d+))?(?:/(\w+))?", rest).groups()
        if cid is None:
            return self.out(self.add(int(sid), body["title"], description=body["description"], duedate=body["duedate"]))
        c = self.cards[int(cid)]
        if verb == "reorder":
            c["stackId"] = int(sid)
            return [self.out(c)]
        assert c["stackId"] == int(sid), "card is not in this list"
        if method == "DELETE":
            del self.cards[int(cid)]
        elif verb == "assignLabel":
            c["lab"].add(body["labelId"])
        elif verb == "removeLabel":
            c["lab"].discard(body["labelId"])
        else:
            assert body["owner"] == "agent"
            c.update({k: body[k] for k in ("title", "description", "duedate", "done")})
        return self.out(c)


class PageBoard(unittest.TestCase):
    def setUp(self):
        self.deck = Deck()
        self.real, pb.ncctl.api = pb.ncctl.api, self.deck.api

    def tearDown(self):
        pb.ncctl.api = self.real

    def run_it(self, page=PAGE, *more, code=0):
        with tempfile.NamedTemporaryFile("w", suffix=".md", encoding="utf-8") as f:
            f.write(page)
            f.flush()
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                got = pb.main([f.name, "--board=Demo", "--section=Open", "--share=pat", "--about=Answer elsewhere.", *more])
        self.assertEqual(got, code, err.getvalue())
        return out.getvalue() + err.getvalue()

    def card(self, title):
        return next(c for c in self.deck.cards.values() if c["title"] == title)

    def test_first_run_then_nothing_to_do(self):
        out = self.run_it()
        self.assertEqual(self.deck.titles("First"), ["Water the plants", "Call the shop"])
        self.assertEqual(self.deck.titles("Second"), ["4. Paint the door"])
        self.assertEqual(self.deck.titles("About"), [pb.ABOUT_CARD])
        self.assertEqual(self.deck.acl, [(0, "pat")])
        c = self.card("Water the plants")
        self.assertEqual(c["description"], "Only the ones inside.\n\nTwice a week.")
        self.assertEqual(c["duedate"], "2030-01-31T17:00:00+00:00")
        self.assertEqual({self.deck.labels[i] for i in c["lab"]}, {"Garden", "House"})
        self.assertEqual(self.card("4. Paint the door")["description"], "Green. https://example.org/a")
        self.assertIn("done: Demo, 3 items, new 4, changed 0, moved 0, to done 0, deleted 0, unchanged 0", out)
        before = self.deck.writes
        self.assertIn("unchanged 4", self.run_it())
        self.assertEqual(self.deck.writes, before)

    def test_summer_time(self):
        (_, items), = pb.parse("## Open\n### A\n- **X.** Due: 2030-07-01 18:00", "Open", TZ)
        self.assertEqual(pb.iso(items[0]["due"]), "2030-07-01T16:00:00+00:00")

    def test_dry_run_writes_nothing(self):
        self.assertIn("plan: Demo", self.run_it(PAGE, "--dry-run"))
        self.assertEqual(self.deck.writes, 0)

    def test_output_holds_no_titles_or_texts(self):
        out = self.run_it()
        for word in ("plants", "shop", "door", "Garden", "First"):
            self.assertNotIn(word, out)

    def test_moved_card_goes_back_and_number_may_change(self):
        self.run_it()
        c = self.card("4. Paint the door")
        c["stackId"] = self.deck.stack("First")
        self.run_it(PAGE.replace("4. Paint", "2. Paint"))
        self.assertEqual(self.deck.titles("Second"), ["2. Paint the door"])
        self.assertEqual(self.card("2. Paint the door")["id"], c["id"])

    def test_cards_and_lists_of_a_person_stay(self):
        self.run_it()
        own = self.deck.id()
        self.deck.stacks[own] = "Mine"
        a = self.deck.add(own, "Call the shop", owner="pat")
        b = self.deck.add(self.deck.stack("Done"), "Old thing", owner="pat", done="2000-01-01T00:00:00+00:00")
        before = self.deck.writes
        self.run_it()
        self.assertEqual(self.deck.writes, before)
        self.assertEqual((a["stackId"], b["title"]), (own, "Old thing"))

    def test_left_the_page_then_done_then_deleted_or_back(self):
        self.run_it()
        short = PAGE.replace("- **Call the shop.**\n  Ask for the price.\n", "")
        self.run_it(short)
        c = self.card("Call the shop")
        self.assertEqual(self.deck.stacks[c["stackId"]], "Done")
        self.assertTrue(c["done"])
        before = self.deck.writes
        self.run_it(short)
        self.assertEqual(self.deck.writes, before)
        self.run_it()
        self.assertEqual((self.deck.stacks[c["stackId"]], c["done"]), ("First", None))
        self.run_it(short)
        c["done"] = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=8)).isoformat()
        self.assertIn("deleted 1", self.run_it(short))
        self.assertNotIn("Call the shop", [x["title"] for x in self.deck.cards.values()])

    def test_labels_follow_the_page_and_foreign_labels_stay(self):
        self.run_it()
        c = self.card("Water the plants")
        mine = self.deck.id()
        self.deck.labels[mine] = "Own label"
        c["lab"].add(mine)
        self.run_it(PAGE.replace("Seat: Garden, House", "Seat: House"))
        self.assertEqual({self.deck.labels[i] for i in c["lab"]}, {"House", "Own label"})

    def test_extra_share_is_reported_and_left(self):
        self.run_it()
        self.deck.acl.append((1, "everyone"))
        self.assertIn("WARNING: also shared with everyone", self.run_it())
        self.assertIn((1, "everyone"), self.deck.acl)

    def test_comments(self):
        self.run_it()
        self.deck.notes[self.card("Call the shop")["id"]] = [("pat", "is it\nopen?"), ("agent", "note")]
        self.assertIn("cards with comments 1", self.run_it())
        before = self.deck.writes
        self.assertEqual(self.run_it(PAGE, "--comments"), "Call the shop | pat | is it open?\n")
        self.assertEqual(self.deck.writes, before)

    def test_a_board_of_somebody_else_or_a_deleted_one_is_not_used(self):
        self.deck.boards[3] = ("Demo", "pat")
        real = self.deck.api
        pb.ncctl.api = lambda m, p, b=None, ok=None: (
            real(m, p, b) + [{"id": 4, "title": "Demo", "archived": False, "deletedAt": 99, "owner": {"uid": "agent"}}]
            if (m, p) == ("GET", D + "/boards") else real(m, p, b))
        self.run_it()
        self.assertEqual(len(self.deck.boards), 2)

    def test_pages_that_stop_the_run(self):
        for page in ("# nothing", "## Open\ntext", "## Open\n- **No list.**", "## Open\n### A\n- no title",
                     "## Open\n### A\n- **X.**\n- **3. x**", "## Open\n### A\n- **X.** Due: tomorrow",
                     "## Open\n### A\n- **X.** Due: 2030-02-31 10:00", "## Open\n### Done\n- **X.**",
                     "## Open\n### A\n- **X.**\n### A\n- **Y.**",
                     "## Open\n### A\n- **X.** Text\n  Seat: One\n  Due: 2030-01-31 18:00"):
            with self.subTest(page):
                self.run_it(page, code=2)
        self.assertEqual(self.deck.writes, 0)

    def test_usage(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pb.main(["-", "--board=Demo", "--section=Open"]), 64)
            self.assertEqual(pb.main(["-", "--nonsense"]), 64)
            self.assertEqual(pb.main(["-", "--board=Demo", "--section=Open", "--share=pat", "--color=red"]), 64)

    def test_deleted_card_is_not_asked_for_comments(self):
        self.run_it()
        short = PAGE.replace("- **Call the shop.**\n  Ask for the price.\n", "")
        self.run_it(short)
        c = self.card("Call the shop")
        self.deck.notes[c["id"]] = [("pat", "hello")]
        c["done"] = "2000-01-01T00:00:00+00:00"
        real = self.deck.api

        def api(method, path, body=None, ok=None):
            if "/comments" in path:
                raise pb.ncctl.Fail("gone", 2)
            return real(method, path, body)
        pb.ncctl.api = api
        self.assertIn("deleted 1, unchanged 3, cards with comments 0", self.run_it(short))

    def test_wrong_section_does_not_clear_the_board(self):
        many = "## Open\n### A\n" + "".join("- **Item %d.**\n" % n for n in range(101, 121)) + "## Other\n### B\n- **X.**\n"
        self.run_it(many)
        before = self.deck.writes
        self.assertIn("would send 20 of 21 cards to Done", self.run_it(many, "--section=Other", code=2))
        self.assertEqual(self.deck.writes, before)
        self.assertIn("to done 20", self.run_it(many, "--section=Other", "--allow-mass-done"))


if __name__ == "__main__":
    unittest.main()
