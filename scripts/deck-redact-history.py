#!/usr/bin/env python3
"""Remove the old text of restricted cards from Deck's history. Safe to run again.

beads-board.py writes only the title, the state and `bd show <id>` on the cards of
restricted issues (restricted() there). Deck keeps older text in two places that
the API cannot clear:
- deck_cards.description_prev: the text before the last change, until Deck's
  CardDescriptionActivity job (each cron run) turns it into an activity entry;
- activity rows of type deck_card_description: that job stores the text before
  and after a change in full (it shortens only entries over its size limit), one
  row for each user who sees the board.
So a card that once had its full text, or that moves onto a restricted board,
leaves that text in the activity table. This script finds the cards of the
restricted issues on the mirror's boards (archived ones too) and, in one
transaction, clears their description_prev and deletes their deck_card_description
activity rows. Comments, cards, titles and every other activity row stay.

  bd list --all --limit 0 --json | ssh HOST 'scripts/deck-redact-history.py -'            apply
  bd list --all --limit 0 --json | ssh HOST 'scripts/deck-redact-history.py - --dry-run'  counts only

Run it after beads-board.py, and again after the next cron run: the activity row
for a change appears only when the job has run. Runs on the machine that hosts the
stack: cards are found as the agent user through ncctl, the database is changed
through docker compose in the stack folder (NC_STACK, default the folder above
this one). NC_DB_EXEC (a command line, split on spaces, reading SQL on stdin and
printing tab-separated rows) replaces the database call, for tests; NC_DB_PREFIX
is the table prefix (default oc_). No title or text is printed, only counts.

Exit status: 0 done or nothing to do, 2 a failed call or a count that is not 0
after the change, 64 bad usage.
"""
import importlib.machinery
import importlib.util
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("beads_board", os.path.join(HERE, "beads-board.py"))
_spec = importlib.util.spec_from_loader("beads_board", _loader)
bb = importlib.util.module_from_spec(_spec)
_loader.exec_module(bb)
ncctl = bb.ncctl

STACK = os.environ.get("NC_STACK") or os.path.dirname(HERE)
PREFIX = os.environ.get("NC_DB_PREFIX", "oc_")
DB_EXEC = os.environ.get("NC_DB_EXEC", "").split() or [
    "docker", "compose", "exec", "-T", "db", "sh", "-c",
    'exec mariadb -u nextcloud -p"$(cat /run/secrets/db_password)" -N -B nextcloud']


def sql(statements):
    """Run SQL (read on stdin by the client). Returns the output rows as lists of strings."""
    try:
        p = subprocess.run(DB_EXEC, cwd=STACK, input=statements.encode(), capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ncctl.Fail("the database call failed: %s" % e, 2)
    if p.returncode != 0:
        raise ncctl.Fail("the database call failed: %s" % p.stderr.decode("utf-8", "replace")[:300], 2)
    return [line.split("\t") for line in p.stdout.decode("utf-8", "replace").splitlines() if line.strip()]


def restricted_cards(items):
    """Card ids of the restricted issues on the mirror's boards, live and archived."""
    ids = {i["id"] for i in items if bb.restricted(i)}
    if not ids:
        return ids, []
    boards = [b for b in ncctl.api("GET", ncctl.DECK + "/boards") if not b.get("deletedAt")]
    cards = set()
    for title, _ in bb.mirror_boards():
        for b in boards:
            if b["title"] == title:
                live, archived = bb.read_cards(b["id"], title, ids)
                for group in list(live.values()) + list(archived.values()):
                    cards.update(int(c["id"]) for c in group)
    return ids, sorted(cards)


def counts(cards):
    where = ",".join(str(int(c)) for c in cards)
    rows = sql("SELECT COUNT(*) FROM %sdeck_cards WHERE id IN (%s) AND description_prev IS NOT NULL;\n"
               "SELECT COUNT(*) FROM %sactivity WHERE type = 'deck_card_description' AND object_type = 'deck_card' "
               "AND object_id IN (%s);\n" % (PREFIX, where, PREFIX, where))
    try:
        return int(rows[0][0]), int(rows[1][0])
    except (IndexError, ValueError):
        raise ncctl.Fail("unexpected answer from the database: %d rows" % len(rows), 2)


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    dry = "--dry-run" in argv
    usage = "usage: deck-redact-history.py FILE|- [--dry-run]"
    if len(args) != 1 or any(a.startswith("--") and a != "--dry-run" for a in argv):
        print(usage, file=sys.stderr)
        return 64
    try:
        items = bb.load(args[0])
        ids, cards = restricted_cards(items)
        if not cards:
            print("%s: redact history, %d restricted issues, 0 cards" % ("plan" if dry else "done", len(ids)))
            return 0
        prev, rows = counts(cards)
        if not dry and (prev or rows):
            where = ",".join(str(c) for c in cards)
            sql("BEGIN;\n"
                "UPDATE %sdeck_cards SET description_prev = NULL WHERE id IN (%s);\n"
                "DELETE FROM %sactivity WHERE type = 'deck_card_description' AND object_type = 'deck_card' "
                "AND object_id IN (%s);\n"
                "COMMIT;\n" % (PREFIX, where, PREFIX, where))
            left = counts(cards)
            if left != (0, 0):
                raise ncctl.Fail("after the change %d cards still hold an earlier text and %d activity rows are left" % left, 2)
    except ncctl.Fail as e:
        print("deck-redact-history: %s" % e, file=sys.stderr)
        return e.code
    print("%s: redact history, %d restricted issues, %d cards, description_prev %s %d, activity rows %s %d" % (
        "plan" if dry else "done", len(ids), len(cards), "to clear" if dry else "cleared", prev,
        "to delete" if dry else "deleted", rows))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
