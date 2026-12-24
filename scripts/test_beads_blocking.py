"""Tests for blocking in beads-board.py: bd links and waits: labels as Deck's own dependencies, both ways.

Run:  python3 -m unittest scripts/test_beads_blocking.py
The fake Deck is deckfake.py. Issue ids, titles, users and texts are made up.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deckfake  # noqa: E402

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "beads-board.py")
O = "/ocs/v2.php/apps/deck/api/v1.0/cards/"


def issue(iid, *labels, status="open", deps=(), **more):
    return dict({"id": iid, "title": "Title of " + iid, "status": status, "priority": 2, "issue_type": "task",
                 "labels": list(labels),
                 "dependencies": [{"issue_id": iid, "depends_on_id": d, "type": "blocks"} for d in deps]}, **more)


class BlockingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server, cls.port = deckfake.serve()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pw = os.path.join(self.tmp.name, "pw")
        with open(self.pw, "w") as f:
            f.write("not-a-real-password\n")
        self.state_file = os.path.join(self.tmp.name, "state", "links.json")
        self.cfg = os.path.join(self.tmp.name, "beads-board.json")
        with open(self.cfg, "w") as f:
            json.dump({"public_url": "https://nc.example", "wait_labels": {"D": "waits for the boss"}}, f)
        st = deckfake.State()
        deckfake.Handler.st = self.st = st
        self.desck = st.add_board("Desck", acl=[(0, "boss")])
        self.d_open = st.add_stack(self.desck, "Yes or no", 0)
        self.d_done = st.add_stack(self.desck, "Done", 1)
        self.d74 = st.add_card(self.d_open, "74. Pick the seats")
        self.house = st.add_board("House", acl=[(1, "house")])
        self.h_todo = st.add_stack(self.house, "To do", 0)
        self.h_done = st.add_stack(self.house, "Done", 1)
        self.h938 = st.add_card(self.h_todo, "Fix the printer", owner="user2")
        self.it = st.add_board("IT", acl=[(0, "user2")])
        self.it_card = st.add_card(st.add_stack(self.it, "Inbox"), "Hand-made IT card")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, issues, *args):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.port, NC_PASSWORD_FILE=self.pw,
                   NC_BEADS_STATE=self.state_file, NC_BEADS_CONFIG=self.cfg)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "-", *args], input=json.dumps(issues).encode(),
                           capture_output=True, env=env, timeout=60)
        self.assertNotIn("Traceback", p.stderr.decode())
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def ok(self, issues, *args):
        rc, out, err = self.run_cli(issues, *args)
        self.assertEqual(rc, 0, err + out)
        return out

    def card(self, iid):
        return next(c for c in self.st.cards.values() if c["title"].startswith(iid + " · ") and not c["archived"])

    def deps(self, iid):
        return sorted(self.card(iid)["deps"])

    def bd(self, out):
        return [l[len("bd-apply: "):] for l in out.splitlines() if l.startswith("bd-apply: ")]

    def state(self):
        with open(self.state_file) as f:
            return json.load(f)["links"]

    def assertNoRemoval(self, out):
        self.assertIn("removed in Deck 0", out)
        self.assertIn("to bd remove 0", out)
        self.assertNotIn("remove in Deck:", out)
        self.assertNotIn("bd-apply: dep remove", out)
        self.assertNotIn("bd-apply: label remove", out)

    def link_writes(self):
        return [(m, p) for m, p in self.st.writes() if "/dependentCards/" in p]

    def untouched(self, *board_ids):
        """No write of any kind went to these boards or to their cards."""
        cards = {c for c in self.st.cards if self.st.board_of(c) in board_ids}
        for m, p in self.st.writes():
            for b in board_ids:
                self.assertNotIn("/boards/%d/" % b, p)
            if p.startswith(O):
                self.assertNotIn(int(p[len(O):].split("/")[0]), cards, p)

    # --- bd to Deck --------------------------------------------------------------------------------

    def test_a_bd_link_becomes_a_deck_dependency_across_boards(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cto", deps=["demo-a1"])]
        out = self.ok(issues)
        a1, a2 = self.card("demo-a1"), self.card("demo-a2")
        self.assertEqual(a2["deps"], [a1["id"]])                                   # on the waiting card, to what it waits for
        self.assertEqual(self.st.stack_title(a2["id"]), "Blocked")
        self.assertIn("waits for CIO", self.st.label_titles(a2["id"]))
        self.assertIn("blocks others", self.st.label_titles(a1["id"]))
        self.assertTrue(a1["description"].startswith(
            "**Frees when done:** [demo-a2](https://nc.example/apps/deck/board/%d/card/%d) (CTO)." % (self.st.board_of(a2["id"]), a2["id"])))
        self.assertNotIn("Title of demo-a2", a1["description"])                     # ids and seats, no titles
        self.assertEqual(self.bd(out), [])
        self.assertEqual(self.state(), {"demo-a2|demo-a1": [a2["id"], a1["id"]]})
        self.st.log.clear()
        out = self.ok(issues)                                                     # again: nothing to do
        self.assertEqual(self.st.writes(), [])
        self.assertIn("kept 1", out)

    def test_dry_run_writes_no_link_and_no_state(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio", deps=["demo-a1"])]
        self.ok(issues)
        self.st.cards[self.card("demo-a2")["id"]]["deps"] = []
        os.remove(self.state_file)
        self.st.log.clear()
        out = self.ok(issues, "--dry-run")
        self.assertIn("would set in Deck: demo-a2 waits for demo-a1", out)
        self.assertEqual(self.st.writes(), [])
        self.assertFalse(os.path.exists(self.state_file))

    # --- Deck to bd, and removals -----------------------------------------------------------------------

    def test_a_link_removed_by_hand_in_deck_is_removed_in_bd_and_never_set_again(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio", deps=["demo-a1"])]
        self.ok(issues)
        self.st.cards[self.card("demo-a2")["id"]]["deps"] = []                     # taken off by hand in Deck
        self.st.log.clear()
        out = self.ok(issues)
        self.assertEqual(self.bd(out), ["dep remove demo-a2 demo-a1"])
        self.assertEqual(self.link_writes(), [])                                    # not set again in Deck
        out = self.ok(issues)                                                      # bd did not apply it yet: sent again
        self.assertEqual(self.bd(out), ["dep remove demo-a2 demo-a1"])
        self.assertEqual(self.link_writes(), [])
        out = self.ok([issues[0], issue("demo-a2", "seat:cio")])                    # bd has applied it
        self.assertEqual(self.bd(out), [])
        self.assertEqual(self.state(), {})
        self.assertEqual(self.link_writes(), [])

    def test_a_link_set_by_hand_in_deck_goes_to_bd_and_is_not_removed(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a3", "seat:cto")]
        self.ok(issues)
        a1, a3 = self.card("demo-a1"), self.card("demo-a3")
        self.st.cards[a1["id"]]["deps"] = [a3["id"]]                                # set by hand: a1 waits for a3
        self.st.log.clear()
        out = self.ok(issues)
        self.assertEqual(self.bd(out), ["dep add demo-a1 demo-a3"])
        self.assertEqual(self.link_writes(), [])
        self.assertEqual(self.deps("demo-a1"), [a3["id"]])                           # still there
        out = self.ok(issues)                                                      # bd not applied yet: sent again, kept
        self.assertEqual(self.bd(out), ["dep add demo-a1 demo-a3"])
        self.assertEqual(self.deps("demo-a1"), [a3["id"]])
        out = self.ok([issue("demo-a1", "seat:cio", deps=["demo-a3"]), issues[1]])  # bd has it now
        self.assertEqual(self.bd(out), [])
        self.assertEqual(self.state(), {"demo-a1|demo-a3": [a1["id"], a3["id"]]})

    def test_a_link_removed_in_bd_is_removed_in_deck(self):
        self.ok([issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio", deps=["demo-a1"])])
        out = self.ok([issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio")])
        self.assertIn("remove in Deck: demo-a2 no longer waits for demo-a1", out)
        self.assertEqual(self.deps("demo-a2"), [])
        self.assertEqual(self.state(), {})
        self.assertEqual(self.bd(out), [])
        self.assertEqual(self.st.stack_title(self.card("demo-a2")["id"]), "Ready")

    def test_without_a_trusted_state_nothing_is_removed(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio", deps=["demo-a1"]), issue("demo-a3", "seat:cio")]
        self.ok(issues)
        a1, a2, a3 = (self.card(i)["id"] for i in ("demo-a1", "demo-a2", "demo-a3"))
        self.st.cards[a2]["deps"] = []           # removed by hand ...
        self.st.cards[a3]["deps"] = [a1]         # ... and one set by hand
        for broken in ("not json", json.dumps({"links": {"x": "y"}})):
            with open(self.state_file, "w") as f:
                f.write(broken)                  # ... but the state cannot be trusted
            self.st.log.clear()
            out = self.ok(issues, "--dry-run")
            self.assertIn("starting empty, so this run only adds links", out)
            self.assertIn("would set in Deck: demo-a2 waits for demo-a1", out)  # set again, never removed in bd
            self.assertEqual(self.bd(out), [])                                  # a dry run gives no line to run ...
            self.assertIn("would bd-apply: dep add demo-a3 demo-a1", out)       # ... only what it would send
            self.assertNoRemoval(out)

    def test_a_new_card_for_the_ticket_is_not_read_as_a_removal(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio", deps=["demo-a1"])]
        self.ok(issues)
        old = self.card("demo-a2")["id"]
        newer = self.st.add_card(self.st.cards[old]["stack"], "demo-a2 · urgent copy")
        self.st.add_comment(newer, "[CEO] this one has the thread")                # so the mirror keeps the newer card
        out = self.ok(issues)
        self.assertTrue(self.st.cards[old]["archived"])
        self.assertEqual(self.deps("demo-a2"), [self.card("demo-a1")["id"]])         # set on the card that stays
        self.assertEqual(self.bd(out), [])                                          # no "removed by hand" guess

    def test_mass_unlink_is_refused(self):
        many = [issue("demo-b%d" % n, "seat:cio") for n in range(8)]
        waiting = [issue("demo-w%d" % n, "seat:cio", deps=["demo-b%d" % n]) for n in range(8)]
        self.ok(many + waiting)
        self.assertEqual(len(self.state()), 8)
        self.st.log.clear()
        cut = many + [issue("demo-w%d" % n, "seat:cio") for n in range(8)]          # a filtered input lost every link
        rc, out, err = self.run_cli(cut)
        self.assertEqual(rc, 2)
        self.assertIn("would remove 8 of 8 links", err)
        self.assertEqual(self.link_writes(), [])
        self.assertEqual(len(self.state()), 8)
        self.ok(cut, "--allow-mass-unlink")
        self.assertEqual(self.state(), {})

    def test_a_hand_link_to_a_card_that_is_no_ticket_stays_out_of_bd(self):
        issues = [issue("demo-a1", "seat:cio")]
        self.ok(issues)
        self.st.cards[self.card("demo-a1")["id"]]["deps"] = [self.it_card]
        out = self.ok(issues)
        self.assertIn("leave demo-a1 -> card %d: not a ticket or a waits: card" % self.it_card, out)
        self.assertEqual(self.bd(out), [])
        self.assertEqual(self.deps("demo-a1"), [self.it_card])

    def test_a_link_from_an_archived_card_is_not_judged(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio", deps=["demo-a1"])]
        self.ok(issues)
        closed = [issues[0], dict(issues[1], status="closed", closed_at="2026-01-01T00:00:00Z")]
        out = self.ok(closed)                                                       # a2 closed long ago: archived
        self.assertTrue(self.st.cards[next(c for c in self.st.cards if self.st.cards[c]["title"].startswith("demo-a2"))]["archived"])
        self.assertEqual(self.bd(out), [])
        self.assertIn("demo-a2|demo-a1", self.state())                              # remembered as it was

    # --- waits: labels -------------------------------------------------------------------------------------

    def test_waits_for_a_decision_links_to_the_desck_card_and_is_freed_when_done(self):
        issues = [issue("demo-a2", "seat:cio", "waits:D-74")]
        self.ok(issues)
        a2 = self.card("demo-a2")
        self.assertEqual(a2["deps"], [self.d74])
        self.assertEqual(self.st.stack_title(a2["id"]), "Blocked")
        self.assertIn("waits for the boss", self.st.label_titles(a2["id"]))         # the host's config names the person
        self.untouched(self.desck)
        self.st.cards[self.d74]["stack"] = self.d_done                              # the decision is made
        out = self.ok(issues)                                                      # seen done once: may be a hand move
        self.assertEqual(self.bd(out), [])
        self.assertEqual(self.st.stack_title(a2["id"]), "Blocked")
        self.st.cards[self.d74]["stack"] = self.d_open                              # page-board put it back: nothing lost
        self.ok(issues)
        self.st.cards[self.d74]["stack"] = self.d_done
        self.ok(issues)
        out = self.ok(issues)                                                      # done in two runs in a row: free
        self.assertEqual(self.bd(out), ["label remove demo-a2 waits:D-74"])
        self.assertEqual(self.deps("demo-a2"), [])
        self.assertEqual(self.st.stack_title(a2["id"]), "Ready")
        self.assertNotIn("waits for the boss", self.st.label_titles(a2["id"]))
        self.untouched(self.desck)

    def test_an_archived_decision_frees_at_once(self):
        issues = [issue("demo-a2", "seat:cio", "waits:D-74")]
        self.ok(issues)
        self.st.cards[self.d74]["archived"] = True
        self.assertEqual(self.bd(self.ok(issues)), ["label remove demo-a2 waits:D-74"])

    def test_many_frees_at_once_are_refused(self):
        cards = [self.st.add_card(self.h_todo, "House card %d" % n) for n in range(6)]
        issues = [issue("demo-w%d" % n, "seat:cio", "waits:House-%d" % c) for n, c in enumerate(cards)]
        self.ok(issues)
        for c in cards:
            self.st.cards[c]["archived"] = True                                     # House archived in bulk
        self.st.log.clear()
        rc, out, err = self.run_cli(issues)
        self.assertEqual(rc, 2)
        self.assertIn("would remove 6 of 6 links (frees included)", err)
        self.assertEqual(self.link_writes(), [])
        self.assertEqual(self.bd(out), [])

    def test_a_misspelt_waits_label_is_reported(self):
        out = self.ok([issue("demo-a2", "seat:cio", "waits:d-74", "waits:Desck-74")])
        self.assertIn("check demo-a2: waits:d-74 names no kind of card", out)
        self.assertIn("check demo-a2: waits:Desck-74 names no kind of card", out)

    def test_a_card_whose_links_deck_did_not_give_is_not_judged(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio", deps=["demo-a1"])]
        self.ok(issues)
        a2 = self.card("demo-a2")["id"]
        closed = [issues[0], dict(issues[1], status="closed", closed_at="2026-01-01T00:00:00Z")]
        self.ok(closed)                                                            # archived; Deck keeps its link
        self.assertTrue(self.st.cards[a2]["archived"])
        self.assertEqual(self.st.cards[a2]["deps"], [self.card("demo-a1")["id"]])
        self.st.log.clear()
        out = self.ok(issues, "--dry-run")                                         # reopened: the listing has no links
        self.assertIn("not judged 1", out)
        self.assertNoRemoval(out)
        out = self.ok(issues)                                                      # unarchived and read on its own
        self.assertEqual(self.bd(out), [])
        self.assertEqual(self.deps("demo-a2"), [self.card("demo-a1")["id"]])
        self.assertIn("kept 1", out)

    def test_a_link_deck_did_not_store_is_not_remembered(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio", deps=["demo-a1"])]
        self.st.links_not_stored = True
        out = self.ok(issues)
        self.assertIn("not remembered: Deck's answer does not show demo-a2 -> demo-a1", out)
        self.assertEqual(self.state(), {})
        out = self.ok(issues)                                                      # tried again, never read as removed
        self.assertEqual(self.bd(out), [])
        self.assertIn("set in Deck 1", out)

    def test_a_failed_link_stops_no_other_and_the_state_is_saved(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cio", deps=["demo-a1"]),
                  issue("demo-b1", "seat:cio"), issue("demo-b2", "seat:cio", deps=["demo-b1"])]
        self.ok([dict(i, dependencies=[]) for i in issues])                         # cards first, no links
        self.st.links_refused = {self.card("demo-a1")["id"]}
        out = self.ok(issues)
        self.assertIn("failed: deck-add demo-a2 -> demo-a1", out)
        self.assertEqual(self.deps("demo-b2"), [self.card("demo-b1")["id"]])
        self.assertEqual(list(self.state()), ["demo-b2|demo-b1"])

    def test_the_waits_for_label_goes_when_the_blocker_closes(self):
        self.ok([issue("demo-a1", "seat:cto"), issue("demo-a2", "seat:cio", deps=["demo-a1"])])
        self.assertIn("waits for CTO", self.st.label_titles(self.card("demo-a2")["id"]))
        self.ok([issue("demo-a1", "seat:cto", status="closed", closed_at="2026-12-23T00:00:00Z"),
                 issue("demo-a2", "seat:cio", deps=["demo-a1"])])
        self.assertNotIn("waits for CTO", self.st.label_titles(self.card("demo-a2")["id"]))
        self.assertNotIn("blocks others", self.st.label_titles(self.card("demo-a1")["id"]))
        self.assertEqual(self.st.stack_title(self.card("demo-a2")["id"]), "Ready")

    def test_waits_for_a_house_card_and_a_missing_one(self):
        issues = [issue("demo-a2", "seat:cio", "waits:House-%d" % self.h938), issue("demo-a3", "seat:cio", "waits:House-99999")]
        out = self.ok(issues)
        self.assertEqual(self.deps("demo-a2"), [self.h938])
        self.assertIn("waits for House", self.st.label_titles(self.card("demo-a2")["id"]))
        self.assertIn("check demo-a3: waits:House-99999 names no card on board House", out)
        self.assertEqual(self.st.stack_title(self.card("demo-a3")["id"]), "Blocked")  # a typo blocks until it is fixed
        self.untouched(self.house)
        self.st.cards[self.h938]["archived"] = True                                  # done and archived on House
        out = self.ok(issues)
        self.assertEqual(self.bd(out), ["label remove demo-a2 waits:House-%d" % self.h938])
        self.untouched(self.house)

    def test_a_link_to_a_decision_set_by_hand_becomes_a_label(self):
        issues = [issue("demo-a2", "seat:cio")]
        self.ok(issues)
        self.st.cards[self.card("demo-a2")["id"]]["deps"] = [self.d74]
        out = self.ok(issues)
        self.assertEqual(self.bd(out), ["label add demo-a2 waits:D-74"])

    def test_waits_for_outside(self):
        issues = [issue("demo-a5", "seat:cmo", "waits:outside", status="deferred", defer_until="2027-01-05T00:00:00Z",
                        description="Somebody outside, her draft, about 4 January.\n\nMore text.")]
        self.ok(issues)
        a5 = self.card("demo-a5")
        self.assertEqual(self.st.stack_title(a5["id"]), "Deferred")
        self.assertIn("waits for outside", self.st.label_titles(a5["id"]))
        self.assertTrue(a5["description"].startswith(
            "**Waits for:** Somebody outside, her draft, about 4 January.\n\n**Look again on:** 2027-01-05."))
        self.assertEqual(a5["deps"], [])

    # --- security and the rest --------------------------------------------------------------------------------

    def test_restricted_cards_get_labels_and_no_lines_and_are_named_by_id_only(self):
        secret = "detail of a finding"
        issues = [issue("demo-s1", "seat:cto", "security", description=secret),
                  issue("demo-a2", "seat:cto", deps=["demo-s1"], description="plain"),
                  issue("demo-s3", "seat:ciso", deps=["demo-a2"], description=secret)]
        self.ok(issues)
        s1, a2, s3 = (self.card(i) for i in ("demo-s1", "demo-a2", "demo-s3"))
        self.assertEqual(s1["description"], "**demo-s1** · state: open  \nDetail in the vault: `bd show demo-s1`")
        self.assertIn("blocks others", self.st.label_titles(s1["id"]))
        self.assertEqual(s3["deps"], [a2["id"]])
        self.assertIn("**Frees when done:** [demo-s3](", a2["description"])          # the restricted ticket, by id
        for c in self.st.cards.values():
            self.assertNotIn(secret, c["description"])
            self.assertNotIn("Title of demo-s", c["description"])

    def test_cycles_are_reported(self):
        out = self.ok([issue("demo-a1", "seat:cio", deps=["demo-a2"]), issue("demo-a2", "seat:cio", deps=["demo-a1"])])
        self.assertIn("did cycle: demo-a1 -> demo-a2 -> demo-a1", out)
        self.assertIn("cycles 1", out)

    def test_links_never_touch_comments_or_delete_a_card(self):
        issues = [issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cto", deps=["demo-a1"], labels_extra=None)]
        self.ok(issues)
        self.st.add_comment(self.card("demo-a2")["id"], "[CEO] keep")
        self.ok([issue("demo-a1", "seat:cio"), issue("demo-a2", "seat:cto")])
        self.ok(issues)
        self.assertFalse([x for x in self.st.log if "/comments" in x[1]])
        self.assertFalse([x for x in self.st.writes() if x[0] == "DELETE" and "/dependentCards/" not in x[1]])
        self.assertEqual(len(self.st.comments[self.card("demo-a2")["id"]]), 1)


if __name__ == "__main__":
    unittest.main()
