"""Tests for beads-board.py against the stateful fake of the Deck API in deckfake.py.

Run:  python3 -m unittest scripts/test_beads_board.py
No network, no Nextcloud, no beads needed. Issue ids, titles, users and texts are made up.
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deckfake  # noqa: E402

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "beads-board.py")
SEAT_BOARDS = ["CISO", "CFO", "CHRO", "CEO", "CTO", "CIO", "CMO", "Publisher", "CKO", "Beads"]


def iso(days_ago):
    return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


ISSUES = [
    {"id": "demo-a1", "title": "Ready task", "status": "open", "priority": 1, "issue_type": "task", "labels": ["x"]},
    {"id": "demo-a2", "title": "Blocked by a1", "status": "open", "priority": 2, "issue_type": "feature",
     "dependencies": [{"issue_id": "demo-a2", "depends_on_id": "demo-a1", "type": "blocks"}]},
    {"id": "demo-a3", "title": "Child of a1 only", "status": "open", "priority": 2, "issue_type": "task",
     "dependencies": [{"issue_id": "demo-a3", "depends_on_id": "demo-a1", "type": "parent-child"}]},
    {"id": "demo-a4", "title": "Working", "status": "in_progress", "priority": 0, "issue_type": "bug"},
    {"id": "demo-a5", "title": "Later", "status": "deferred", "priority": 3, "issue_type": "task", "defer_until": "2027-01-01T00:00:00Z"},
    {"id": "demo-a6", "title": "Closed lately", "status": "closed", "priority": 2, "issue_type": "task", "closed_at": iso(2)},
    {"id": "demo-a7", "title": "Closed long ago", "status": "closed", "priority": 2, "issue_type": "task", "closed_at": iso(40)},
    {"id": "demo-a8", "title": "Epic", "status": "open", "priority": 1, "issue_type": "epic", "notes": "n" * 9000},
    {"id": "demo-a2.1", "title": "Child of blocked a2", "status": "open", "priority": 2, "issue_type": "task", "parent": "demo-a2",
     "dependencies": [{"issue_id": "demo-a2.1", "depends_on_id": "demo-a2", "type": "parent-child"}]},
]
SECRET = "the detail that stays in the vault"


def seat(issue, *labels, **change):
    return dict(issue, labels=list(issue.get("labels") or []) + list(labels), **change)


class BeadsBoardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.port = deckfake.serve()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.pw = os.path.join(cls.tmp.name, "pw")
        with open(cls.pw, "w") as f:
            f.write("not-a-real-password\n")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def setUp(self):
        deckfake.Handler.st = self.st = deckfake.State()
        for f in self.files().values():
            if os.path.exists(f):
                os.remove(f)

    def files(self):
        """The mirror's link state and config, per test class in its temporary folder (never in the repository)."""
        return {"NC_BEADS_STATE": os.path.join(self.tmp.name, "links.json"),
                "NC_BEADS_CONFIG": os.path.join(self.tmp.name, "beads-board.json")}

    def run_cli(self, issues, *args):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.port, NC_PASSWORD_FILE=self.pw, **self.files())
        p = subprocess.run([sys.executable, "-I", SCRIPT, "-", *args], input=json.dumps(issues).encode(),
                           capture_output=True, env=env, timeout=60)
        self.assertNotIn("Traceback", p.stderr.decode())
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def ok(self, issues, *args):
        rc, out, err = self.run_cli(issues, *args)
        self.assertEqual(rc, 0, err)
        return out

    def columns(self, board="Beads"):
        return {c["title"].split(" · ")[0]: self.st.stack_title(c["id"]) for c in self.st.cards_on(board).values()}

    def card(self, iid, board="Beads"):
        return next(c for c in self.st.cards_on(board).values() if c["title"].startswith(iid + " · "))

    def where(self, iid):
        """(board, stack, archived) of every card of an issue."""
        return sorted((self.st.boards[self.st.board_of(c["id"])]["title"], self.st.stack_title(c["id"]), c["archived"])
                      for c in self.st.cards.values() if c["title"].startswith(iid + " · "))

    # --- the old behaviour, on board Beads -------------------------------------------------

    def test_dry_run_writes_nothing(self):
        out = self.ok(ISSUES, "--dry-run")
        self.assertIn("would create board Beads", out)
        self.assertIn("would create board CIO", out)
        self.assertIn("plan: Beads, 9 issues in, create 8", out)
        self.assertEqual(self.st.writes(), [])

    def test_columns_labels_and_idempotence(self):
        self.ok(ISSUES)
        self.assertEqual(self.columns(), {"demo-a1": "Ready", "demo-a2": "Blocked", "demo-a3": "Ready", "demo-a4": "In progress",
                                          "demo-a5": "Deferred", "demo-a6": "Done", "demo-a8": "Ready", "demo-a2.1": "Blocked"})
        self.assertEqual(sorted(b["title"] for b in self.st.boards.values()), sorted(SEAT_BOARDS))
        for b in self.st.boards.values():
            self.assertEqual(b["acl"], [(1, "admin")], b["title"])
        self.assertEqual(self.st.label_titles(self.card("demo-a4")["id"]), ["P0", "bug"])
        self.assertIn("Labels: x", self.card("demo-a1")["description"])
        self.assertIn("[cut at 6000 characters; full text: bd show demo-a8]", self.card("demo-a8")["description"])
        self.st.log.clear()
        out = self.ok(ISSUES)
        self.assertIn("done: Beads, 9 issues in, create 0, update 0, relabel 0, move 0, archive 0, unarchive 0, unchanged 8", out)
        self.assertEqual(self.st.writes(), [])

    def test_changes_move_update_relabel_and_archive(self):
        self.ok(ISSUES)
        a6 = self.card("demo-a6")["id"]
        changed = [dict(i) for i in ISSUES]
        changed[0].update(status="closed", closed_at=iso(0))          # a1 done, so a2 is no longer blocked
        changed[3].update(title="Working, renamed", priority=1)        # a4 renamed and reprioritised
        changed[5].update(closed_at=iso(30))                           # a6 falls out of the Done window
        self.ok(changed)
        cols = self.columns()
        self.assertEqual((cols["demo-a1"], cols["demo-a2"], cols["demo-a2.1"]), ("Done", "Ready", "Ready"))
        self.assertNotIn("demo-a6", cols)
        self.assertTrue(self.st.cards[a6]["archived"])                  # archived, not deleted
        self.assertEqual(self.card("demo-a4")["title"], "demo-a4 · Working, renamed")
        self.assertEqual(self.st.label_titles(self.card("demo-a4")["id"]), ["P1", "bug"])
        self.assertFalse([x for x in self.st.log if x[0] == "DELETE"])

    def test_cards_not_from_the_mirror_stay(self):
        self.ok(ISSUES)
        ready = self.card("demo-a1")["stack"]
        for title in ("Call the plumber", "abc-1 · looks like an id, other prefix", "demo-Review · hand-made, known prefix"):
            self.st.add_card(ready, title, owner="someone")
        self.ok(ISSUES[:1] + [dict(i, status="closed", closed_at=iso(60)) for i in ISSUES[1:]], "--allow-mass-archive")
        self.assertEqual(sorted(self.columns()), ["Call the plumber", "abc-1", "demo-Review", "demo-a1"])

    def test_hyphenated_prefix_is_recognised(self):
        issues = [{"id": "nextcloud-home-b1", "title": "Hyphen prefix", "status": "open", "priority": 2, "issue_type": "task"}]
        self.ok(issues)
        self.assertIn("create 0", self.ok(issues))
        self.assertEqual(len(self.st.cards), 1)

    def test_dry_run_against_existing_boards_writes_nothing(self):
        self.ok(ISSUES)
        changed = [dict(i) for i in ISSUES]
        changed[0].update(status="in_progress")
        changed[1] = seat(changed[1], "seat:cio")
        self.st.log.clear()
        out = self.ok(changed, "--dry-run")
        self.assertIn("would move demo-a1: Ready -> In progress", out)
        self.assertIn("would move demo-a2 from board Beads to CIO (Blocked), comments stay", out)
        self.assertEqual(self.st.writes(), [])

    def test_unknown_status_long_title_and_label_only_change(self):
        issues = [dict(ISSUES[0], title="x" * 400), {"id": "demo-u1", "title": "Odd", "status": "pinned", "priority": 2}]
        out = self.ok(issues)
        self.assertIn("unknown status 1", out)
        self.assertEqual(len(self.card("demo-a1")["title"]), 255)
        self.assertNotIn("demo-u1", self.columns())
        self.assertIn("relabel 1", self.ok([dict(issues[0], issue_type="bug")]))

    def test_mass_archive_is_refused(self):
        many = [{"id": "demo-m%d" % n, "title": "t%d" % n, "status": "open", "priority": 2, "issue_type": "task"} for n in range(40)]
        self.ok(many)
        self.st.log.clear()
        filtered = [dict(m, title="renamed") for m in many[:5]] + [dict(m, status="closed", closed_at=iso(60)) for m in many[5:]]
        rc, out, err = self.run_cli(filtered)
        self.assertEqual(rc, 2)
        self.assertIn("would archive 35 of 40 mirror cards", err)
        self.assertEqual(self.st.writes(), [])  # stopped before any write
        self.ok(filtered, "--allow-mass-delete")  # the old name of the option still works
        self.assertEqual(len(self.st.cards_on("Beads")), 5)
        self.assertEqual(len(self.st.cards_on("Beads", archived=True)), 35)

    # --- seat routes ----------------------------------------------------------------------

    def test_seat_labels_route_and_win_over_publishing(self):
        issues = [seat(ISSUES[0], "seat:cio"), seat(ISSUES[1], "publishing"), seat(ISSUES[2], "publishing", "seat:cmo"),
                  seat(ISSUES[3], "seat:publisher")] + ISSUES[4:]
        out = self.ok(issues)
        self.assertEqual(list(self.columns("CIO")), ["demo-a1"])
        self.assertEqual(sorted(self.columns("Publisher")), ["demo-a2", "demo-a4"])
        self.assertEqual(list(self.columns("CMO")), ["demo-a3"])
        self.assertNotIn("demo-a1", self.columns())
        self.assertEqual(self.columns("CIO")["demo-a1"], "Ready")
        self.assertEqual(self.columns("Publisher")["demo-a2"], "Blocked")  # blocked by an issue on another board
        self.assertEqual([l.split(",")[0] for l in out.splitlines() if l.startswith("done:")],
                         ["done: " + b for b in SEAT_BOARDS] + ["done: links"])

    def test_publishing_board_is_renamed_with_its_cards(self):
        bid = self.st.add_board("Publishing", acl=[(1, "admin")])
        sid = self.st.add_stack(bid, "Ready")
        cid = self.st.add_card(sid, "demo-a1 · Ready task")
        mid = self.st.add_comment(cid, "[CMO] note")
        self.ok([seat(ISSUES[0], "publishing")])
        self.assertEqual(self.st.boards[bid]["title"], "Publisher")
        self.assertEqual(self.where("demo-a1"), [("Publisher", "Ready", False)])
        self.assertEqual([c["id"] for c in self.st.comments[cid]], [mid])

    def test_seat_change_moves_the_card_with_its_comments(self):
        self.ok([seat(ISSUES[0], "seat:cio")])
        cid = self.card("demo-a1", "CIO")["id"]
        mids = [self.st.add_comment(cid, "[CEO] request"), self.st.add_comment(cid, "go", actor="boss")]
        self.ok([seat(ISSUES[0], "seat:cto", "desk:sre", status="in_progress")])
        self.assertEqual(self.where("demo-a1"), [("CTO", "In progress", False)])
        self.assertEqual(self.card("demo-a1", "CTO")["id"], cid)          # the same card
        self.assertEqual([c["id"] for c in self.st.comments[cid]], mids)
        self.assertEqual(self.st.label_titles(cid), ["P1", "sre", "task"])  # desk label, priority and type
        self.assertFalse([x for x in self.st.log if x[0] == "DELETE"])

    def test_restricted_seats_show_title_state_and_path_only(self):
        issues = [seat(ISSUES[0], "seat:ciso", description=SECRET, notes=SECRET, acceptance_criteria=SECRET),
                  seat(ISSUES[1], "seat:cfo", description=SECRET), seat(ISSUES[3], "seat:revenue", description=SECRET),
                  seat(ISSUES[4], "seat:chro", notes=SECRET), seat(ISSUES[7], "seat:cto", "seat:ciso", notes=SECRET)]
        self.ok(issues)
        self.assertEqual(sorted(self.columns("CISO")), ["demo-a1", "demo-a8"])   # two seats: the restricted one wins
        self.assertEqual(sorted(self.columns("CFO")), ["demo-a2", "demo-a4"])
        self.assertEqual(self.st.label_titles(self.card("demo-a4", "CFO")["id"]), ["P0", "bug", "revenue"])
        self.assertEqual(list(self.columns("CHRO")), ["demo-a5"])
        for c in self.st.cards.values():
            self.assertNotIn(SECRET, c["description"])
            self.assertNotIn("Labels:", c["description"])
        self.assertEqual(self.card("demo-a1", "CISO")["description"],
                         "**demo-a1** · state: open  \nDetail in the vault: `bd show demo-a1`")

    def test_security_label_restricts_on_any_seat(self):
        self.ok([seat(ISSUES[0], "seat:cio", description=SECRET), seat(ISSUES[1], "seat:cto", "security", notes=SECRET),
                 seat(ISSUES[3], "security", description=SECRET)])
        self.assertIn(SECRET, self.card("demo-a1", "CIO")["description"])                 # no security label: full text
        self.assertEqual(self.card("demo-a2", "CTO")["description"],
                         "**demo-a2** · state: open  \nDetail in the vault: `bd show demo-a2`")
        self.assertEqual(self.card("demo-a4")["description"],                                # no seat: board Beads, short
                         "**demo-a4** · state: in_progress  \nDetail in the vault: `bd show demo-a4`")
        # labelled security later: the card keeps its place and loses its text
        self.ok([seat(ISSUES[0], "seat:cio", "security", description=SECRET), seat(ISSUES[1], "seat:cto", "security", notes=SECRET),
                 seat(ISSUES[3], "security", description=SECRET)])
        self.assertNotIn(SECRET, self.card("demo-a1", "CIO")["description"])

    def test_archived_and_skipped_cards_lose_their_text_when_the_issue_is_restricted_later(self):
        self.ok([dict(ISSUES[0], description=SECRET), dict(ISSUES[1], description=SECRET)])
        a1, a2 = self.card("demo-a1")["id"], self.card("demo-a2")["id"]
        self.ok([dict(ISSUES[0], description=SECRET, status="closed", closed_at=iso(30)), dict(ISSUES[1], description=SECRET)])
        self.assertTrue(self.st.cards[a1]["archived"])
        self.assertIn(SECRET, self.st.cards[a1]["description"])
        # labelled security later: the archived card and the card of an issue with an unknown status are both shortened
        out = self.ok([seat(ISSUES[0], "security", description=SECRET, status="closed", closed_at=iso(30)),
                       seat(ISSUES[1], "security", description=SECRET, status="pinned")])
        self.assertIn("shorten the text of", out)
        self.assertEqual(self.st.cards[a1]["description"], "**demo-a1** · state: closed  \nDetail in the vault: `bd show demo-a1`")
        self.assertTrue(self.st.cards[a1]["archived"])                                         # still archived
        self.assertNotIn(SECRET, self.st.cards[a2]["description"])
        self.assertFalse(self.st.cards[a2]["archived"])                                        # unknown status: stays
        self.st.log.clear()
        self.ok([seat(ISSUES[0], "security", description=SECRET, status="closed", closed_at=iso(30)),
                 seat(ISSUES[1], "security", description=SECRET, status="pinned")])
        self.assertEqual(self.st.writes(), [])                                                 # once only

    def test_card_moving_to_a_restricted_board_takes_its_new_text_in_the_move(self):
        self.ok([seat(ISSUES[0], "seat:cio", description=SECRET)])
        cid = self.card("demo-a1", "CIO")["id"]
        self.st.log.clear()
        self.ok([seat(ISSUES[0], "seat:ciso", description=SECRET)])
        self.assertNotIn(SECRET, self.st.cards[cid]["description"])
        puts = [p for m, p in self.st.log if m == "PUT" and p.endswith("/cards/%d" % cid)]
        self.assertEqual(len(puts), 1)  # one write moves it and sets the text: no step where the old text is on CISO

    def test_nothing_reaches_a_board_shared_beyond_admin(self):
        bid = self.st.add_board("CIO", acl=[(1, "admin"), (0, "someone")])
        self.st.add_stack(bid, "Ready")
        issues = [seat(ISSUES[0], "seat:cio", "security", description=SECRET), seat(ISSUES[1], "seat:cto")]
        rc, out, err = self.run_cli(issues)
        self.assertEqual(rc, 2)
        self.assertIn("board CIO is shared beyond group admin (user someone)", err)
        self.assertEqual(self.st.cards_on("CIO"), {})
        self.assertEqual(list(self.columns("CTO")), ["demo-a2"])  # the other boards are still mirrored
        for title in ("IT", "Finance", "House", "Desck"):
            self.assertNotIn(title, [b["title"] for b in self.st.boards.values()])

    def test_a_board_someone_else_owns_or_a_deleted_one_is_not_used(self):
        bid = self.st.add_board("CISO", acl=[(1, "admin")], owner="someone")
        self.st.add_stack(bid, "Ready")
        self.st.add_board("CTO", acl=[(1, "admin")], deleted=True)
        rc, out, err = self.run_cli([seat(ISSUES[0], "seat:ciso"), seat(ISSUES[1], "seat:cto")])
        self.assertEqual(rc, 2)
        self.assertIn("board CISO belongs to someone", err)
        self.assertEqual(self.st.cards_on("CISO"), {})
        live_cto = [b for b, v in self.st.boards.items() if v["title"] == "CTO" and not v["deletedAt"]]
        self.assertEqual(len(live_cto), 1)  # a new CTO board; the deleted one did not count as a second
        self.assertEqual(self.where("demo-a2"), [("CTO", "Blocked", False)])

    def test_a_refused_target_keeps_the_card_where_it_is(self):
        self.ok([seat(ISSUES[0], "seat:cio")])
        cid = self.card("demo-a1", "CIO")["id"]
        bid = self.st.board_id("CISO")
        self.st.boards[bid]["acl"].append((0, "someone"))
        rc, out, err = self.run_cli([seat(ISSUES[0], "seat:ciso")])
        self.assertEqual(rc, 2)
        self.assertIn("did keep demo-a1 on board CIO: board CISO was refused", out)
        self.assertFalse(self.st.cards[cid]["archived"])

    def test_labels_are_read_again_when_the_move_answer_has_none(self):
        self.ok([seat(ISSUES[0], "seat:cio")])
        cid = self.card("demo-a1", "CIO")["id"]
        self.st.update_without_labels = True
        self.ok([seat(ISSUES[0], "seat:cto", "desk:sre")])
        self.assertEqual(self.st.label_titles(cid), ["P1", "sre", "task"])
        self.st.log.clear()
        self.st.update_without_labels = False
        self.assertIn("unchanged 1", self.ok([seat(ISSUES[0], "seat:cto", "desk:sre")]))

    def test_unknown_status_card_stays(self):
        self.ok([ISSUES[0]])
        cid = self.card("demo-a1")["id"]
        out = self.ok([dict(ISSUES[0], status="pinned")])
        self.assertIn("unknown status 1", out)
        self.assertFalse(self.st.cards[cid]["archived"])

    def test_unarchive_brings_back_the_card_with_the_comments(self):
        self.ok([ISSUES[0]])
        talked = self.card("demo-a1")["id"]
        self.st.add_comment(talked, "[CIO] the thread")
        newer = self.st.add_card(self.st.cards[talked]["stack"], "demo-a1 · newer copy")
        self.ok([ISSUES[0]])  # the newer copy is archived as a duplicate
        self.ok([dict(ISSUES[0], status="closed", closed_at=iso(30))])
        self.assertTrue(self.st.cards[talked]["archived"] and self.st.cards[newer]["archived"])
        self.ok([ISSUES[0]])
        self.assertFalse(self.st.cards[talked]["archived"])
        self.assertTrue(self.st.cards[newer]["archived"])

    def test_duplicate_cards_are_archived_and_the_one_with_comments_stays(self):
        self.ok([seat(ISSUES[0], "seat:cio")])
        mirror = self.card("demo-a1", "CIO")["id"]
        # an urgent card, made at once on the same board, that got comments
        urgent = self.st.add_card(self.card("demo-a1", "CIO")["stack"], "demo-a1 · Ready task (urgent)")
        self.st.add_comment(urgent, "[CEO] urgent")
        # and a stray copy on board CTO without comments
        cto = self.st.board_id("CTO")
        self.st.add_card(next(s for s, v in self.st.stacks.items() if v["board"] == cto and v["title"] == "Ready"), "demo-a1 · stray")
        out = self.ok([seat(ISSUES[0], "seat:cio")])
        self.assertEqual(out.count("archive duplicate card"), 2)
        self.assertEqual(self.where("demo-a1"), [("CIO", "Ready", False), ("CIO", "Ready", True), ("CTO", "Ready", True)])
        self.assertFalse(self.st.cards[urgent]["archived"])
        self.assertTrue(self.st.cards[mirror]["archived"])
        self.assertEqual(self.st.cards[urgent]["title"], "demo-a1 · Ready task")   # adopted: the mirror's title

    def test_reopened_issue_gets_its_archived_card_back(self):
        self.ok([ISSUES[0]])
        cid = self.card("demo-a1")["id"]
        mid = self.st.add_comment(cid, "[CIO] done")
        self.ok([dict(ISSUES[0], status="closed", closed_at=iso(30))])
        self.assertTrue(self.st.cards[cid]["archived"])
        self.ok([seat(ISSUES[0], "seat:cio")])  # reopened, and now with a seat
        self.assertEqual(self.where("demo-a1"), [("CIO", "Ready", False)])
        self.assertEqual(self.card("demo-a1", "CIO")["id"], cid)
        self.assertEqual([c["id"] for c in self.st.comments[cid]], [mid])

    def test_the_mirror_never_touches_a_comment(self):
        """Through a whole life (made, commented, moved between boards, made restricted, duplicated, closed, archived,
        reopened) the mirror sends no request to a comment endpoint at all, and every comment is still there."""
        life = [
            [seat(ISSUES[0], "seat:cio"), ISSUES[1]],
            [seat(ISSUES[0], "seat:cto", status="in_progress"), seat(ISSUES[1], "publishing")],
            [seat(ISSUES[0], "seat:ciso", description=SECRET), seat(ISSUES[1], "seat:cmo")],
            [seat(ISSUES[0], "seat:ciso", status="closed", closed_at=iso(1)), ISSUES[1]],
            [seat(ISSUES[0], "seat:ciso", status="closed", closed_at=iso(30)), dict(ISSUES[1], status="closed", closed_at=iso(30))],
            [seat(ISSUES[0], "seat:cio"), ISSUES[1]],
        ]
        before = None
        for step, issues in enumerate(life):
            self.ok(issues, "--allow-mass-archive")
            for c in list(self.st.cards.values()):
                if c["title"].split(" · ")[0] in ("demo-a1", "demo-a2"):
                    self.st.add_comment(c["id"], "[CEO] step %d" % step)
                    self.st.add_comment(c["id"], "person, step %d" % step, actor="boss")
            if step == 2:
                cio = self.st.board_id("CIO")
                self.st.add_card(next(s for s, v in self.st.stacks.items() if v["board"] == cio), "demo-a1 · a duplicate")
            now = json.dumps(self.st.comments, sort_keys=True)
            if before is not None:
                kept = json.loads(before)
                for cid, cs in kept.items():
                    self.assertEqual(json.loads(now)[cid][:len(cs)], cs)  # nothing changed, nothing gone
            before = now
        self.assertFalse([x for x in self.st.log if "/comments" in x[1]], "the mirror called a comment endpoint")
        self.assertFalse([x for x in self.st.log if x[0] == "DELETE"], "the mirror deleted something")

    # --- input and options ----------------------------------------------------------------------

    def test_bad_options_and_missing_file(self):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.port, NC_PASSWORD_FILE=self.pw, **self.files())
        p = subprocess.run([sys.executable, "-I", SCRIPT, "-", "--done-days=soon"], input=b"[]", capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 64)
        self.assertNotIn("Traceback", p.stderr.decode())
        p = subprocess.run([sys.executable, "-I", SCRIPT, os.path.join(self.tmp.name, "missing.json")], capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("cannot read", p.stderr.decode())
        p = subprocess.run([sys.executable, "-I", SCRIPT, "-"], input=b"\xff\xfe[]", capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("Traceback", p.stderr.decode())

    def test_bad_input_exits_2(self):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.port, NC_PASSWORD_FILE=self.pw, **self.files())
        p = subprocess.run([sys.executable, "-I", SCRIPT, "-"], input=b"not json", capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 2)
        self.assertIn("not JSON", p.stderr.decode())
        self.assertEqual(self.st.log, [])


if __name__ == "__main__":
    unittest.main()
