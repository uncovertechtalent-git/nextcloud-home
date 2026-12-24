"""Tests for the ticket commands of ncctl deck (comment, comments, inbox, ticket, move, search, export).

Run:  python3 -m unittest scripts/test_ncctl_deck.py
A fake Deck (deckfake.py) stands in for Nextcloud. Board titles, ids, users and texts are made up.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deckfake  # noqa: E402

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ncctl")


class DeckTicketTest(unittest.TestCase):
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
        st = deckfake.State()
        deckfake.Handler.st = self.st = st
        self.house = st.add_board("House", acl=[(1, "house")])
        self.desck = st.add_board("Desck", acl=[(0, "boss")])
        self.cio = st.add_board("CIO", acl=[(1, "admin")])
        self.cto = st.add_board("CTO", acl=[(1, "admin")])
        self.h_inbox = st.add_stack(self.house, "Inbox", 0)
        st.add_stack(self.house, "Done", 4)
        self.d_yes = st.add_stack(self.desck, "Yes or no", 0)
        self.c_ready = st.add_stack(self.cio, "Ready", 0)
        self.c_prog = st.add_stack(self.cio, "In progress", 1)
        self.t_ready = st.add_stack(self.cto, "Ready", 0)
        self.hand = st.add_card(self.h_inbox, "Fix the printer", owner="ann", cid=857)
        self.d61 = st.add_card(self.d_yes, "61. Go for the build")
        self.d64 = st.add_card(self.d_yes, "D-64. Something newer")
        st.add_card(self.d_yes, "610. Not sixty-one")
        self.bead = st.add_card(self.c_ready, "proj-4f2a · Ticket build")
        st.add_card(self.c_ready, "proj-4f2a.1 · A child, other id")
        self.old = st.add_card(self.c_ready, "proj-zz9 · Closed long ago", archived=True)

    def run_cli(self, *args, stdin=None):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.port, NC_PASSWORD_FILE=self.pw)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "deck", *args], input=(stdin or "").encode(),
                           capture_output=True, env=env, timeout=60)
        out = p.stdout.decode()
        return p.returncode, out, p.stderr.decode()

    def ok(self, *args, stdin=None):
        rc, out, err = self.run_cli(*args, stdin=stdin)
        self.assertEqual(rc, 0, err)
        self.assertNotIn("Traceback", err)
        return json.loads(out) if out.lstrip().startswith(("{", "[")) else out

    # --- names -------------------------------------------------------------

    def test_three_name_forms_find_the_card(self):
        for name, cid in (("D-61", self.d61), ("d-64", self.d64), ("proj-4f2a", self.bead), ("House-857", self.hand),
                          ("house-857", self.hand), ("proj-zz9", self.old)):
            got = self.ok("comments", name)
            self.assertEqual(got["id"], cid, name)
        self.assertEqual(self.ok("comments", "D-61")["name"], "D-61")
        self.assertEqual(self.ok("comments", "House-857")["name"], "House-857")
        self.assertEqual(self.ok("comments", "proj-4f2a")["name"], "proj-4f2a")

    def test_bad_names_are_refused(self):
        for name, msg in (("857", "a bare number"), ("D-62", "no card D-62"), ("House-999", "no card 999 on board House"),
                          ("proj-nope", "no card for proj-nope"), ("CIO-857", "no card 857 on board CIO")):
            rc, out, err = self.run_cli("comments", name)
            self.assertEqual(rc, 1, name)
            self.assertIn(msg, err, name)
            self.assertNotIn("Traceback", err)

    def test_two_live_cards_for_one_bead_are_named_not_guessed(self):
        self.st.add_card(self.t_ready, "proj-4f2a · Ticket build, urgent copy")
        rc, out, err = self.run_cli("comments", "proj-4f2a")
        self.assertEqual(rc, 1)
        self.assertIn("CIO-%d" % self.bead, err)
        self.assertIn("CTO-", err)

    def test_live_card_wins_over_archived_one(self):
        self.st.add_card(self.c_ready, "proj-4f2a · Old copy", archived=True)
        self.assertEqual(self.ok("comments", "proj-4f2a")["id"], self.bead)

    # --- comment and comments -------------------------------------------------

    def test_comment_then_read(self):
        got = self.ok("comment", "proj-4f2a", "[CIO, 21 Dec 12:50] built, see the PR")
        self.assertEqual(got["card"], "proj-4f2a")
        self.ok("comment", "House-857", "-", stdin="[CEO, 21 Dec 12:51] from stdin\nsecond line\n")
        self.assertEqual(self.st.comments[self.hand][0]["message"], "[CEO, 21 Dec 12:51] from stdin\nsecond line")
        got = self.ok("comments", "proj-4f2a")
        self.assertEqual([c["message"] for c in got["comments"]], ["[CIO, 21 Dec 12:50] built, see the PR"])
        self.assertEqual(got["comments"][0]["author"], "agent")

    def test_comment_rules(self):
        rc, _, err = self.run_cli("comment", "proj-4f2a", "no tag here")
        self.assertEqual(rc, 1)
        self.assertIn("starts with its sender", err)
        rc, _, err = self.run_cli("comment", "proj-4f2a", "[CIO, 21 Dec] " + "x" * 1000)
        self.assertEqual(rc, 1)
        self.assertIn("1000", err)
        rc, _, err = self.run_cli("comment", "proj-4f2a", "   ")
        self.assertEqual(rc, 1)
        self.assertEqual(self.st.writes(), [])

    def test_comments_after_and_paging(self):
        ids = [self.st.add_comment(self.bead, "[CTO, 1] n%d" % i) for i in range(230)]
        got = self.ok("comments", "proj-4f2a")
        self.assertEqual([c["id"] for c in got["comments"]], ids)  # oldest first, both pages
        got = self.ok("comments", "proj-4f2a", "--after", str(ids[-3]))
        self.assertEqual([c["id"] for c in got["comments"]], ids[-2:])

    # --- inbox -------------------------------------------------------------

    def test_inbox_skips_own_tag_and_keeps_people(self):
        st = self.st
        mine = st.add_comment(self.bead, "[CIO, 21 Dec 12:00] my own note")
        theirs = st.add_comment(self.bead, "[CEO, 21 Dec 12:01] a request")
        person = st.add_comment(self.bead, "yes, go", actor="boss")
        person_tagged_cio = st.add_comment(self.bead, "[CIO] typed by a person", actor="boss")
        untagged = st.add_comment(self.bead, "no tag from the agent")
        old = st.add_comment(self.old, "[CTO, 20 Dec] on an archived card")
        st.add_comment(self.hand, "[CEO] on another board")
        got = self.ok("inbox", "CIO")
        self.assertEqual([c["id"] for c in got["comments"]], [theirs, person, person_tagged_cio, untagged, old])
        self.assertEqual(got["mark"], old)
        self.assertEqual(got["comments"][0]["card"], "proj-4f2a")
        got = self.ok("inbox", "CIO", "--after", str(person))
        self.assertEqual([c["id"] for c in got["comments"]], [person_tagged_cio, untagged, old])
        got = self.ok("inbox", "CIO", "--after", str(old))
        self.assertEqual((got["comments"], got["mark"]), ([], old))
        got = self.ok("inbox", "CIO", "--me", "CEO")
        self.assertIn(mine, [c["id"] for c in got["comments"]])
        self.assertNotIn(theirs, [c["id"] for c in got["comments"]])

    def test_inbox_reads_only_cards_with_comments(self):
        self.st.add_comment(self.bead, "[CEO] hi")
        self.st.log.clear()
        self.ok("inbox", "CIO")
        comment_reads = sorted(int(p.split("/cards/")[1].split("/")[0]) for m, p in self.st.log if "/comments" in p)
        self.assertEqual(comment_reads, sorted([self.bead, self.old]))  # the card with comments, and the archived one

    # --- ticket and move ------------------------------------------------------

    def test_ticket_makes_a_card_at_once(self):
        got = self.ok("ticket", "CIO", "proj-new1 · Urgent thing", "Details")
        card = self.st.cards[got["id"]]
        self.assertEqual((card["title"], self.st.stack_title(got["id"])), ("proj-new1 · Urgent thing", "Ready"))
        self.assertEqual(got["name"], "proj-new1")
        got = self.ok("ticket", "House", "Hand-made", "-", "--stack", "Done", stdin="from stdin")
        self.assertEqual(got["name"], "House-%d" % got["id"])
        self.assertEqual(self.st.stack_title(got["id"]), "Done")
        got = self.ok("ticket", "House", "Second", "x")
        self.assertEqual(self.st.stack_title(got["id"]), "Inbox")  # no Ready: the first stack

    def test_move_in_board_and_to_another_board_keeps_comments(self):
        mid = self.st.add_comment(self.bead, "[CEO] keep me")
        got = self.ok("move", "proj-4f2a", "In progress")
        self.assertEqual(self.st.stack_title(self.bead), "In progress")
        self.assertIn("mirror", got.get("note", ""))  # a mirrored card goes back unless bd changes
        got = self.ok("move", "proj-4f2a", "Ready", "--board", "CTO")
        self.assertEqual(self.st.board_of(self.bead), self.cto)
        self.assertEqual(got["id"], self.bead)
        self.assertEqual([c["id"] for c in self.st.comments[self.bead]], [mid])
        self.assertFalse([x for x in self.st.log if "/comments" in x[1] and x[0] != "GET"])
        self.ok("move", "House-857", "Done")
        self.assertEqual(self.st.stack_title(self.hand), "Done")

    def test_move_never_widens_who_sees_a_card(self):
        self.st.add_stack(self.house, "Waiting", 2)
        rc, out, err = self.run_cli("move", "proj-4f2a", "Waiting", "--board", "House")
        self.assertEqual(rc, 1)
        self.assertIn("seen by group house", err)
        self.assertEqual(self.st.board_of(self.bead), self.cio)
        other = self.st.add_board("Elsewhere", acl=[(1, "admin")], owner="someone")
        self.st.add_stack(other, "Ready")
        rc, out, err = self.run_cli("move", "proj-4f2a", "Ready", "--board", "Elsewhere")
        self.assertEqual(rc, 1)
        self.assertIn("user someone", err)  # the owner of a board sees all of it
        self.assertEqual(self.st.writes(), [])
        rc, out, err = self.run_cli("export")
        self.assertEqual(rc, 1)
        self.assertIn("name the boards", err)

    def test_two_boards_with_one_title(self):
        self.st.add_board("House", acl=[(1, "admin")])
        rc, out, err = self.run_cli("comments", "House-857")
        self.assertEqual(rc, 1)
        self.assertIn("2 boards are called House", err)

    # --- search and export ------------------------------------------------------

    def test_search_comments_and_cards(self):
        self.st.add_comment(self.bead, "[CEO] the router needs a reboot")
        got = self.ok("search", "router")
        self.assertEqual(len(got["comments"]), 1)
        hit = got["comments"][0]
        self.assertEqual((hit["board"], hit["card"], hit["message"]), ("CIO", "proj-4f2a", "[CEO] the router needs a reboot"))
        self.st.add_comment(self.hand, "[CEO] the router in the hall")
        self.st.add_comment(self.d61, "router: yes", actor="boss")
        got = self.ok("search", "router")
        self.assertEqual(sorted(c["card"] for c in got["comments"]), ["D-61", "House-857", "proj-4f2a"])
        # an archived card is named by Board-number, so the name never leads to a live card with the same bead id
        old_copy = self.st.add_card(self.c_ready, "proj-4f2a · old copy", archived=True)
        self.st.add_comment(old_copy, "[CTO] router, archived")
        hit = next(c for c in self.ok("search", "archived")["comments"])
        self.assertEqual((hit["card"], hit["archived"]), ("CIO-%d" % old_copy, True))
        # a board the agent no longer sees: the bare ids, as before
        self.st.boards[self.cto]["deletedAt"] = 1
        gone = self.st.add_card(self.t_ready, "proj-gone · on a deleted board")
        self.st.add_comment(gone, "[CTO] router, deleted board")
        hit = next(c for c in self.ok("search", "deleted board")["comments"])
        self.assertEqual((hit["card"], hit["archived"]), ("%d-%d" % (self.cto, gone), None))
        got = self.ok("search", "printer")
        self.assertEqual([c["card"] for c in got["cards"]], ["House-857"])

    def test_export_is_plain_text_with_archived_cards(self):
        self.st.add_comment(self.bead, "[CEO] first\nsecond line")
        self.st.add_comment(self.old, "[CTO] on an archived card")
        self.st.add_comment(self.d61, "yes", actor="boss")
        out = self.ok("export", "House", "Desck", "CIO")
        self.assertIn("## CIO (board %d)" % self.cio, out)
        self.assertIn("### proj-4f2a · Ticket build", out)
        self.assertIn("  second line", out)
        self.assertIn("Ready, archived)", out)
        self.assertIn("boss: yes", out)
        self.assertNotIn("Fix the printer", out)  # no comments: not listed
        self.assertEqual([l for l in self.ok("export", "Desck").splitlines() if l.startswith("## ")], ["## Desck (board %d)" % self.desck])


if __name__ == "__main__":
    unittest.main()
