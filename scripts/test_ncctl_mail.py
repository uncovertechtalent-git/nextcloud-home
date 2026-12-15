"""Tests for `ncctl mail` against a fake Nextcloud Mail.

Run:  python3 -m unittest scripts/test_ncctl_mail.py
No network, no Nextcloud needed. Every test also checks its writes: creating a
draft and putting it in the Drafts folder, reading a folder again, and, only in
the tests that name the drafts they remove, moving those drafts to Trash.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ncctl")
SECRET = "test-app-password-not-real"
MAIL = "/index.php/apps/mail/api"

ACCOUNT = {"accountId": 1, "emailAddress": "stefan@utt.example", "name": "Stefan C", "isDelegated": True,
           "draftsMailboxId": 12, "trashMailboxId": 15,
           "aliases": [{"id": 7, "alias": "info@utt.example", "name": "UTT"},
                       {"id": 8, "alias": "s@other.example", "name": "Stefan"}]}
SECOND = {"accountId": 2, "emailAddress": "home@else.example", "name": "Home", "isDelegated": True, "aliases": []}
BOXES = {1: [{"databaseId": 11, "name": "INBOX", "displayName": "INBOX", "specialRole": "inbox", "specialUse": ["inbox"], "unread": 3},
             {"databaseId": 12, "name": "Drafts", "displayName": "Drafts", "specialRole": "drafts", "specialUse": ["drafts"], "unread": 0},
             {"databaseId": 13, "name": "Sent", "displayName": "Sent", "specialRole": "sent", "specialUse": ["sent"], "unread": 0},
             {"databaseId": 14, "name": "Projects/Acme", "displayName": "Projects/Acme", "specialRole": None, "specialUse": [], "unread": 1},
             {"databaseId": 15, "name": "Trash", "displayName": "Trash", "specialRole": "trash", "specialUse": ["trash"], "unread": 0}],
         2: [{"databaseId": 21, "name": "INBOX", "displayName": "INBOX", "specialRole": "inbox", "specialUse": ["inbox"], "unread": 0}]}

ANN = {"label": "Ann Example", "email": "ann@example.org"}
MESSAGES = {
    101: {"id": 101, "mailboxId": 11, "subject": "Grüße", "dateInt": 1796757840, "from": [ANN],
          "to": [{"label": "stefan@utt.example", "email": "stefan@utt.example"}],
          "cc": [{"label": "Bob", "email": "bob@example.org"}, {"label": "UTT", "email": "info@utt.example"}],
          "replyTo": [], "messageId": "<m1@example.org>", "hasHtmlBody": False,
          "body": "Hello Stefan,\nthe offer is attached.\n",
          "attachments": [{"fileName": "offer.pdf", "mime": "application/pdf", "size": 1234}]},
    102: {"id": 102, "mailboxId": 11, "subject": "Re: Invoice", "dateInt": 1796800000,
          "from": [{"label": "Shop", "email": "noreply@shop.example"}],
          "to": [{"label": "", "email": "s@other.example"}], "cc": [],
          "replyTo": [{"label": "", "email": "help@shop.example"}], "messageId": "<m2@shop.example>",
          "hasHtmlBody": True,
          "body": "<html><head><style>p{}</style></head><body><p>Your invoice &amp; receipt</p><br>Thanks</body></html>",
          "attachments": []},
    103: {"id": 103, "mailboxId": 13, "subject": "Proposal", "dateInt": 1796700000,
          "from": [{"label": "Stefan C", "email": "stefan@utt.example"}],
          "to": [{"label": "Carl", "email": "carl@example.org"}], "cc": [], "replyTo": [],
          "messageId": "<m3@utt.example>", "hasHtmlBody": False, "body": "See attached.", "attachments": []},
    201: {"id": 201, "mailboxId": 21, "subject": "Home", "dateInt": 1796700000,
          "from": [{"label": "", "email": "x@else.example"}], "to": [{"label": "", "email": "home@else.example"}],
          "cc": [], "replyTo": [], "messageId": "<h1@else.example>", "hasHtmlBody": False, "body": "hi", "attachments": []},
}


def a_draft(mid, subject, **more):
    return dict({"id": mid, "mailboxId": 12, "subject": subject, "dateInt": 1796800000 + mid,
                 "from": [{"label": "Stefan C", "email": "stefan@utt.example"}], "to": [ANN], "cc": [], "replyTo": [],
                 "messageId": "<d%d@utt.example>" % mid, "hasHtmlBody": True, "body": "<p>old text</p>", "attachments": []}, **more)


class Fake(BaseHTTPRequestHandler):
    log = []
    every = []  # all requests of the current test, across run_cli calls
    accounts = [ACCOUNT]
    cached = {11, 13, 14, 21}
    move_fails = False
    server_side = {}     # drafts on the mail server that Mail has not read yet
    gone = set()         # drafts Mail still lists, already gone from the mail server
    shows_new = True     # a saved draft turns up in the folder at the next refresh
    sync_answers = []    # status codes to give before a sync succeeds
    delete_fails = set()

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        u = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        Fake.log.append((self.command, u.path, q, body))
        Fake.every.append((self.command, u.path))
        p, m = u.path, self.command
        if m == "GET" and p == MAIL + "/accounts":
            return self._send(200, Fake.accounts)
        if m == "GET" and p == MAIL + "/mailboxes":
            return self._send(200, {"mailboxes": BOXES.get(int(q["accountId"]), []), "delimiter": "/"})
        if m == "GET" and p == MAIL + "/messages":
            box = int(q["mailboxId"])
            if box not in Fake.cached:
                return self._send(400, {"status": "fail", "data": {"message": "mailbox %d is not cached" % box,
                                                                     "type": "OCA\\Mail\\Exception\\MailboxNotCachedException"}})
            msgs = [x for x in MESSAGES.values() if x["mailboxId"] == box]
            if "unread" in q.get("filter", ""):
                msgs = msgs[:1]
            out = [{"databaseId": x["id"], "dateInt": x["dateInt"], "from": x["from"], "to": x["to"],
                    "subject": x["subject"], "flags": {"seen": x["id"] != 101, "hasAttachments": bool(x["attachments"])},
                    "previewText": x["body"][:50], "mailboxId": box} for x in msgs]
            return self._send(200, out[: int(q.get("limit", 20))])
        if m == "GET" and p.startswith(MAIL + "/messages/"):
            mid = int(p.rsplit("/", 1)[1])
            if mid not in MESSAGES:
                return self._send(403, [])
            x = MESSAGES[mid]
            return self._send(200, {"databaseId": mid, "mailboxId": x["mailboxId"], "subject": x["subject"], "to": x["to"], "dateInt": x["dateInt"]})
        if m == "DELETE" and p.startswith(MAIL + "/messages/"):
            mid = int(p.rsplit("/", 1)[1])
            if mid in Fake.delete_fails:
                return self._send(500, {"message": "imap says no"})
            MESSAGES[mid]["mailboxId"] = 15
            return self._send(200, [])
        if m == "GET" and p.startswith("/ocs/v2.php/apps/mail/message/"):
            mid = int(p.rsplit("/", 1)[1])
            if mid not in MESSAGES:
                return self._send(404, {"ocs": {"data": "Account not found."}})
            return self._send(200, {"ocs": {"meta": {"status": "ok"}, "data": MESSAGES[mid]}})
        if m == "POST" and p.startswith(MAIL + "/mailboxes/") and p.endswith("/sync"):
            box = int(p.split("/")[-2])
            if Fake.sync_answers:
                return self._send(Fake.sync_answers.pop(0), [])
            if box not in Fake.cached:
                if not json.loads(body)["init"]:
                    return self._send(428, [])
                Fake.cached.add(box)
            if box == 12:
                MESSAGES.update(Fake.server_side)
                Fake.server_side = {}
                for mid in Fake.gone:
                    MESSAGES.pop(mid, None)
            return self._send(200, {"newMessages": [], "changedMessages": [], "vanishedMessages": []})
        if m == "POST" and p == MAIL + "/drafts":
            return self._send(201, {"status": "success", "data": {"id": 555}})
        if m == "POST" and p == MAIL + "/drafts/move/555":
            if Fake.move_fails:
                return self._send(500, {"status": "error", "data": "Could not move draft to IMAP"})
            if Fake.shows_new:
                made = [json.loads(b) for mm, pp, _, b in Fake.log if mm == "POST" and pp == MAIL + "/drafts"][-1]
                Fake.server_side = {900: a_draft(900, made["subject"], to=made["to"], body=made["bodyHtml"] or "")}
            return self._send(202, {"status": "success", "data": "Message moved to IMAP"})
        if m == "DELETE" and p == MAIL + "/drafts/555":
            return self._send(200, {"status": "success"})
        return self._send(404, {})

    do_GET = do_POST = do_PUT = do_DELETE = _handle


class MailTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.pw = os.path.join(cls.tmp.name, "pw")
        with open(cls.pw, "w") as f:
            f.write(SECRET + "\n")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def setUp(self):
        Fake.accounts = [ACCOUNT]
        Fake.cached = {11, 13, 14, 21}
        Fake.every = []
        Fake.move_fails = False
        Fake.server_side, Fake.gone, Fake.sync_answers, Fake.delete_fails = {}, set(), [], set()
        Fake.shows_new = True
        self.may_trash = set()  # the drafts this test removes
        keep = {k: dict(v) for k, v in MESSAGES.items()}
        self.addCleanup(lambda: (MESSAGES.clear(), MESSAGES.update(keep)))

    def tearDown(self):
        writes = [(m, p) for m, p in Fake.every if m != "GET"]
        allowed = {("POST", MAIL + "/drafts"), ("POST", MAIL + "/drafts/move/555")}
        allowed |= {("POST", MAIL + "/mailboxes/%d/sync" % b["databaseId"]) for bs in BOXES.values() for b in bs}
        allowed |= {("DELETE", MAIL + "/messages/%d" % i) for i in self.may_trash}
        if Fake.move_fails:  # only then may the half-made draft be removed
            allowed.add(("DELETE", MAIL + "/drafts/555"))
        self.assertTrue(set(writes) <= allowed, writes)

    def run_cli(self, *args, stdin=None):
        Fake.log.clear()
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "mail", *args], input=stdin, capture_output=True, env=env, timeout=30)
        out, err = p.stdout.decode(), p.stderr.decode()
        self.assertNotIn(SECRET, out + err)
        return p.returncode, out, err

    def ok(self, *args, stdin=None):
        rc, out, err = self.run_cli(*args, stdin=stdin)
        self.assertEqual(rc, 0, err)
        return json.loads(out)

    def draft_payload(self):
        posts = [json.loads(b) for m, p, _, b in Fake.log if m == "POST" and p == MAIL + "/drafts"]
        self.assertEqual(len(posts), 1)
        self.assertIn(("POST", MAIL + "/drafts/move/555"), [(m, p) for m, p, _, _ in Fake.log])
        return posts[0]

    # --- reading

    def test_accounts(self):
        r = self.ok("accounts")
        self.assertEqual(r[0]["id"], 1)
        self.assertTrue(r[0]["delegated"])
        self.assertEqual([a["alias"] for a in r[0]["aliases"]], ["info@utt.example", "s@other.example"])

    def test_mailboxes(self):
        r = self.ok("mailboxes")
        self.assertEqual([(b["id"], b["use"]) for b in r][:2], [(11, "inbox"), (12, "drafts")])

    def test_list_defaults_to_inbox(self):
        r = self.ok("list")
        self.assertEqual([m["id"] for m in r], [101, 102])
        self.assertEqual(r[0]["from"], ["Ann Example <ann@example.org>"])
        self.assertFalse(r[0]["seen"])
        self.assertTrue(r[0]["attachments"])
        q = [q for m, p, q, _ in Fake.log if p == MAIL + "/messages"][0]
        self.assertEqual(q, {"mailboxId": "11", "limit": "20", "view": "singleton"})  # every message, not one per conversation

    def test_list_by_name_role_and_id(self):
        self.ok("list", "sent")
        self.assertEqual([q for _, p, q, _ in Fake.log if p == MAIL + "/messages"][0]["mailboxId"], "13")
        self.ok("list", "projects/acme")
        self.assertEqual([q for _, p, q, _ in Fake.log if p == MAIL + "/messages"][0]["mailboxId"], "14")
        self.ok("list", "13", "-n", "5")
        self.assertNotIn(MAIL + "/accounts", [p for _, p, _, _ in Fake.log])  # an id needs no lookup

    def test_uncached_folder_gets_a_first_sync(self):
        r = self.ok("list", "drafts")
        self.assertEqual(r, [])
        calls = [(m, p) for m, p, _, _ in Fake.log if p.startswith(MAIL + "/m")]
        sync = ("POST", MAIL + "/mailboxes/12/sync")
        self.assertEqual(calls[-3:], [sync, sync, ("GET", MAIL + "/messages")])
        self.assertEqual([json.loads(b)["init"] for m, p, _, b in Fake.log if p.endswith("/sync")], [False, True])

    def test_list_reads_the_folder_again_first(self):
        Fake.cached.add(12)
        Fake.server_side = {301: a_draft(301, "Saved a minute ago")}
        self.assertEqual([m["id"] for m in self.ok("list", "drafts")], [301])

    def test_list_waits_for_an_unfinished_sync(self):
        Fake.sync_answers = [202, 202]
        start = time.monotonic()
        self.ok("list")
        self.assertEqual(len([1 for _, p, _, _ in Fake.log if p.endswith("/sync")]), 3)
        self.assertGreater(time.monotonic() - start, 1.4)  # pauses of 0.5 and 1 second

    def test_list_still_answers_when_the_refresh_fails(self):
        Fake.sync_answers = [503]
        rc, out, err = self.run_cli("list")
        self.assertEqual((rc, [m["id"] for m in json.loads(out)]), (3, [101, 102]))  # 3: an answer, maybe an old one
        self.assertIn("may be out of date", err)

    def test_list_filter_passed_through(self):
        r = self.ok("list", "--filter", "is:unread from:ann", "-n", "3")
        q = [q for _, p, q, _ in Fake.log if p == MAIL + "/messages"][0]
        self.assertEqual((q["filter"], q["limit"]), ("is:unread from:ann", "3"))
        self.assertEqual(len(r), 1)

    def test_list_refuses_line_break_and_bad_n(self):
        self.assertEqual(self.run_cli("list", "--filter", "a\nb")[0], 1)
        self.assertEqual(self.run_cli("list", "-n", "500")[0], 1)

    def test_unknown_folder(self):
        rc, _, err = self.run_cli("list", "Nope")
        self.assertEqual(rc, 1)
        self.assertIn("no folder", err)

    def test_read_plain_with_attachment(self):
        r = self.ok("read", "101")
        self.assertEqual(r["subject"], "Grüße")
        self.assertIn("the offer is attached", r["text"])
        self.assertEqual(r["text_type"], "plain")
        self.assertEqual(r["attachments"], [{"name": "offer.pdf", "type": "application/pdf", "bytes": 1234}])
        self.assertEqual([p for _, p, _, _ in Fake.log], ["/ocs/v2.php/apps/mail/message/101"])

    def test_read_html_to_text_and_truncate(self):
        r = self.ok("read", "102")
        self.assertEqual(r["text_type"], "html")
        self.assertIn("Your invoice & receipt", r["text"])
        self.assertNotIn("<p>", r["text"])
        self.assertNotIn("p{}", r["text"])
        self.assertEqual(r["reply_to"], ["help@shop.example"])
        r = self.ok("read", "101", "--max-chars", "5")
        self.assertEqual((r["text"], r["truncated"]), ("Hello", True))

    def test_read_missing_exit_2(self):
        rc, _, err = self.run_cli("read", "999")
        self.assertEqual(rc, 2)
        self.assertIn("HTTP 404", err)

    # --- drafts

    def test_new_draft(self):
        r = self.ok("draft", "--to", "Ann <ann@example.org>, bob@example.org", "--subject", "Offer", "Hi Ann")
        d = self.draft_payload()
        self.assertEqual(d["accountId"], 1)
        self.assertEqual(d["to"], [{"label": "Ann", "email": "ann@example.org"}, {"label": "bob@example.org", "email": "bob@example.org"}])
        self.assertEqual((d["subject"], d["bodyPlain"], d["isHtml"], d["aliasId"]), ("Offer", "Hi Ann", True, None))
        self.assertEqual((d["bodyHtml"], d["editorBody"]), ("<p>Hi Ann</p>", "<p>Hi Ann</p>"))
        self.assertIsNone(d["inReplyToMessageId"])
        self.assertEqual((r["saved"], r["from"], r["folder"]), (True, "stefan@utt.example", "Drafts"))

    def test_new_draft_from_alias_and_stdin(self):
        r = self.ok("draft", "--to", "a@b.example", "--subject", "S", "--alias", "7", "-", stdin=b"line one\nline two\n")
        d = self.draft_payload()
        self.assertEqual((d["aliasId"], d["bodyPlain"]), (7, "line one\nline two\n"))
        self.assertEqual(d["editorBody"], "<p>line one<br>line two</p>")
        self.assertEqual(r["from"], "info@utt.example")

    def test_draft_editor_body_keeps_paragraphs_and_escapes(self):
        # Mail reopens a draft from the IMAP Drafts folder: a plain-text draft opens as one run-on line,
        # so the draft is HTML (as Mail writes its own) with the plain text kept beside it
        body = "Hi Sarah,\n\nPoint 1 <a> & b.\nSecond line.\n\n\nBest,\nStefan\n"
        self.ok("draft", "--to", "a@b.example", "--subject", "S", "-", stdin=body.encode())
        d = self.draft_payload()
        self.assertEqual(d["bodyPlain"], body)
        self.assertEqual(d["editorBody"],
                         "<p>Hi Sarah,</p><p>Point 1 &lt;a&gt; &amp; b.<br>Second line.</p><p>Best,<br>Stefan</p>")
        self.assertEqual((d["bodyHtml"], d["isHtml"]), (d["editorBody"], True))

    def test_draft_body_with_crlf(self):
        self.ok("draft", "--to", "a@b.example", "--subject", "S", "-", stdin=b"a\r\n\r\nb\r\nc")
        self.assertEqual(self.draft_payload()["editorBody"], "<p>a</p><p>b<br>c</p>")

    def test_empty_reply_stays_plain(self):
        self.ok("draft", "--reply", "101")
        d = self.draft_payload()
        self.assertEqual((d["bodyPlain"], d["bodyHtml"], d["editorBody"], d["isHtml"]), ("", None, "", False))

    def test_draft_refusals(self):
        for args in (("--to", "a@b.example", "body"),                       # no subject
                     ("--to", "not-an-address", "--subject", "s"),          # bad address
                     ("--to", "a@b.example", "--subject", "x\nBcc: e@x.example"),
                     ("--to", "a@b.example", "--subject", "s", "--alias", "99"),
                     ("--reply", "101", "--to", "x@y.example")):
            rc, _, err = self.run_cli("draft", *args)
            self.assertEqual(rc, 1, (args, err))
            self.assertNotIn(("POST", MAIL + "/drafts"), [(m, p) for m, p, _, _ in Fake.log])

    def test_reply(self):
        r = self.ok("draft", "--reply", "101", "Thanks, Ann.")
        d = self.draft_payload()
        self.assertEqual(d["to"], [{"label": "Ann Example", "email": "ann@example.org"}])
        self.assertEqual(d["cc"], [])
        self.assertEqual(d["subject"], "Re: Grüße")
        self.assertEqual(d["inReplyToMessageId"], "<m1@example.org>")
        self.assertIsNone(d["aliasId"])  # sent to the main address: answer from it, not from the alias on Cc
        self.assertFalse(r["reply_to_used"])
        self.assertEqual(r["original_from"], ["Ann Example <ann@example.org>"])

    def test_reply_from_alias_when_main_address_absent(self):
        MESSAGES[104] = dict(MESSAGES[101], id=104, to=[{"label": "", "email": "INFO@utt.example"}], cc=[])
        try:
            self.ok("draft", "--reply", "104", "ok")
            self.assertEqual(self.draft_payload()["aliasId"], 7)
        finally:
            del MESSAGES[104]

    def test_reply_all_skips_own(self):
        self.ok("draft", "--reply", "101", "--all", "ok")
        self.assertEqual([c["email"] for c in self.draft_payload()["cc"]], ["bob@example.org"])

    def test_reply_uses_reply_to_quote_and_alias(self):
        r = self.ok("draft", "--reply", "102", "--quote", "Paid.")
        d = self.draft_payload()
        self.assertEqual(d["to"], [{"label": "help@shop.example", "email": "help@shop.example"}])
        self.assertEqual(d["subject"], "Re: Invoice")
        self.assertEqual(d["aliasId"], 8)
        self.assertTrue(d["bodyPlain"].startswith("Paid.\n\nOn "))
        self.assertIn("> Your invoice & receipt", d["bodyPlain"])
        self.assertTrue(d["editorBody"].startswith("<p>Paid.</p><p>On "))
        self.assertIn("&gt; Your invoice &amp; receipt", d["editorBody"])
        self.assertTrue(r["reply_to_used"])
        self.assertEqual(r["original_reply_to"], ["help@shop.example"])
        self.assertEqual(r["from"], "s@other.example")

    def test_reply_to_own_sent_mail(self):
        self.ok("draft", "--reply", "103", "follow-up")
        d = self.draft_payload()
        self.assertEqual(d["to"], [{"label": "Carl", "email": "carl@example.org"}])
        self.assertIsNone(d["aliasId"])

    # --- accounts

    def test_no_delegated_account(self):
        Fake.accounts = []
        rc, _, err = self.run_cli("list")
        self.assertEqual(rc, 1)
        self.assertIn("delegation", err)

    def test_two_accounts(self):
        Fake.accounts = [ACCOUNT, SECOND]
        rc, _, err = self.run_cli("list")
        self.assertEqual(rc, 1)
        self.assertIn("--account", err)
        self.ok("list", "--account", "2")
        self.assertEqual([q for _, p, q, _ in Fake.log if p == MAIL + "/messages"][0]["mailboxId"], "21")
        self.ok("draft", "--reply", "201", "ok")  # the account comes from the message's folder
        self.assertEqual(self.draft_payload()["accountId"], 2)
        self.assertEqual(self.run_cli("list", "--account", "9")[0], 1)

    def test_names_stay_readable(self):
        MESSAGES[105] = dict(MESSAGES[101], id=105, **{"from": [{"label": "Jürgen Müller", "email": "j@example.de"}]})
        MESSAGES[106] = dict(MESSAGES[101], id=106, **{"from": [{"label": "Doe, Jane", "email": "jd@example.org"}]})
        try:
            self.assertEqual(self.ok("read", "105")["from"], ["Jürgen Müller <j@example.de>"])
            self.assertEqual(self.ok("read", "106")["from"], ['"Doe, Jane" <jd@example.org>'])
        finally:
            del MESSAGES[105], MESSAGES[106]

    def test_raw_refuses_mail_writes(self):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw)
        for method, path in (("POST", "/index.php/apps/mail/api/outbox/1/send"), ("DELETE", "/apps/mail/api/messages/101"),
                             ("PUT", "/index.php/apps//MAIL/api/messages/101/flags"), ("POST", "/index.php/apps/mail%2Fapi/drafts")):
            p = subprocess.run([sys.executable, "-I", SCRIPT, "raw", method, path], capture_output=True, env=env, timeout=30)
            self.assertEqual(p.returncode, 1, path)
            self.assertIn(b"does not write to Mail", p.stderr)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "raw", "GET", MAIL + "/accounts"], capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 0)

    def test_failed_move_removes_the_draft(self):
        Fake.move_fails = True
        rc, _, err = self.run_cli("draft", "--to", "a@b.example", "--subject", "S", "x")
        self.assertEqual(rc, 2)
        self.assertIn("removed again", err)
        self.assertIn(("DELETE", MAIL + "/drafts/555"), Fake.every)

    def test_folder_id_with_account_refused(self):
        rc, _, err = self.run_cli("list", "13", "--account", "1")
        self.assertEqual(rc, 1)
        self.assertIn("folder id already names its account", err)

    def test_raw_refuses_dot_segments(self):
        env = dict(os.environ, NC_BASE="http://127.0.0.1:%d" % self.server.server_port, NC_PASSWORD_FILE=self.pw)
        for path in ("/index.php/apps/x/../mail/api/drafts", "/index.php/apps/x/%2e%2e/mail/api/drafts", "/a/./b"):
            p = subprocess.run([sys.executable, "-I", SCRIPT, "raw", "POST", path], capture_output=True, env=env, timeout=30)
            self.assertEqual(p.returncode, 1, path)
        p = subprocess.run([sys.executable, "-I", SCRIPT, "raw", "POST", "/index.php/apps/m%2561il/api/drafts"], capture_output=True, env=env, timeout=30)
        self.assertIn(b"does not write to Mail", p.stderr)

    def test_nc_agent_guard(self):
        script = os.path.join(os.path.dirname(SCRIPT), "nc-agent")
        env = dict(os.environ, NC_AGENT_BASE="http://127.0.0.1:9")  # nothing listens: allowed calls fail later, not with 64
        refused = [["POST", MAIL + "/outbox/1/send"],
                   ["GET", MAIL + "/accounts", "-X", "POST"],
                   ["GET", MAIL + "/accounts", "--json", "{}"],
                   ["GET", "/ocs/v2.php/cloud/user", "http://127.0.0.1:8380" + MAIL + "/outbox/1/send", "-d", "x"],
                   ["POST", "/index.php/apps/x/../mail/api/drafts"],
                   ["POST", "/index.php/apps/m%61il/api/drafts"],
                   ["GET", "/ocs/v2.php/cloud/user", "-K", "/tmp/cfg"],
                   ["GET", "/ocs/v2.php/cloud/user", "--next"],
                   ["GET", "/ocs/v2.php/cloud/user", "--path-as-is"]]
        for args in refused:
            p = subprocess.run(["bash", script, *args], capture_output=True, env=env, timeout=30)
            self.assertEqual(p.returncode, 64, (args, p.stderr))
        for args in (["GET", MAIL + "/accounts"], ["PUT", "/remote.php/dav/files/agent/a%20b.txt"]):
            p = subprocess.run(["bash", script, *args], capture_output=True, env=env, timeout=30)
            self.assertNotEqual(p.returncode, 64, (args, p.stderr))

    # --- replacing and deleting drafts

    def drafts(self, **more):
        Fake.cached.add(12)
        MESSAGES[301] = a_draft(301, "Offer")
        MESSAGES[302] = a_draft(302, "Re: Grüße")
        for k, v in more.items():
            MESSAGES[int(k[1:])] = v

    def deletes(self):
        return [p for m, p in Fake.every if m == "DELETE"]

    def test_saved_draft_reports_its_id(self):
        self.drafts()
        r = self.ok("draft", "--to", "ann@example.org", "--subject", "Offer", "new text")  # an older draft has the same subject
        self.assertEqual((r["id"], r["replaced"]), (900, None))
        self.assertEqual(self.deletes(), [])

    def test_saved_draft_that_does_not_show_up_is_still_reported(self):
        self.drafts()
        Fake.shows_new = False
        rc, out, err = self.run_cli("draft", "--to", "ann@example.org", "--subject", "S", "x")
        self.assertEqual((rc, json.loads(out)["saved"], json.loads(out)["id"]), (0, True, None))
        self.assertIn("could not be found", err)

    def test_replace_saves_first_and_then_trashes_the_old_one(self):
        self.drafts()
        self.may_trash = {302}
        r = self.ok("draft", "--reply", "101", "--quote", "--replace", "302", "-", stdin=b"better text")
        self.assertEqual((r["id"], r["replaced"]["id"], r["replaced"]["subject"]), (900, 302, "Re: Grüße"))
        self.assertEqual((MESSAGES[302]["mailboxId"], MESSAGES[301]["mailboxId"]), (15, 12))
        calls = [(m, p) for m, p in Fake.every]
        self.assertLess(calls.index(("POST", MAIL + "/drafts/move/555")), calls.index(("DELETE", MAIL + "/messages/302")))
        self.assertTrue(self.draft_payload()["bodyPlain"].startswith("better text\n\nOn "))

    def test_replace_keeps_the_old_one_when_saving_fails(self):
        self.drafts()
        Fake.move_fails = True
        rc, _, err = self.run_cli("draft", "--reply", "101", "--replace", "302", "x")
        self.assertEqual((rc, self.deletes()), (2, [MAIL + "/drafts/555"]), err)

    def test_replace_keeps_the_old_one_when_the_new_one_does_not_show_up(self):
        self.drafts()
        Fake.shows_new = False
        rc, out, err = self.run_cli("draft", "--reply", "101", "--replace", "302", "x")
        self.assertEqual((rc, out, self.deletes()), (2, "", []))
        self.assertIn("draft 302 was kept", err)

    def test_replace_reports_two_drafts_when_the_old_one_stays(self):
        self.drafts()
        self.may_trash, Fake.delete_fails = {302}, {302}
        rc, _, err = self.run_cli("draft", "--reply", "101", "--replace", "302", "x")
        self.assertEqual(rc, 2)
        self.assertIn("saved as 900, but draft 302 could not be moved to Trash", err)

    def test_a_draft_edited_since_is_not_replaced_or_deleted(self):
        self.drafts()
        Fake.gone, Fake.server_side = {302}, {303: a_draft(303, "Re: Grüße", body="<p>the person typed here</p>")}
        for args in (("draft", "--reply", "101", "--replace", "302", "x"), ("draft-delete", "302")):
            rc, _, err = self.run_cli(*args)
            self.assertEqual(rc, 1, err)
            self.assertIn("edited since you listed it", err)
        self.assertNotIn(("POST", MAIL + "/drafts"), Fake.every)
        self.assertEqual(MESSAGES[303]["mailboxId"], 12)

    def test_only_drafts_can_be_replaced_or_deleted(self):
        self.drafts(m401=a_draft(401, "Was a draft", mailboxId=15))
        for mid in ("101", "103", "401"):  # inbox, sent, trash (where a delete is final)
            for args in (("draft", "--reply", "101", "--replace", mid, "x"), ("draft-delete", mid)):
                rc, _, err = self.run_cli(*args)
                self.assertEqual(rc, 1, (args, err))
                self.assertIn("not in a Drafts folder", err)
        self.assertNotIn(("POST", MAIL + "/drafts"), Fake.every)

    def test_replace_refuses_a_draft_with_attachments(self):
        self.drafts(m304=a_draft(304, "With file", attachments=[{"fileName": "a.pdf", "mime": "application/pdf", "size": 1}]))
        rc, _, err = self.run_cli("draft", "--reply", "101", "--replace", "304", "x")
        self.assertEqual(rc, 1)
        self.assertIn("has attachments", err)
        self.assertNotIn(("POST", MAIL + "/drafts"), Fake.every)

    def test_delete_moves_drafts_to_trash(self):
        self.drafts()
        self.may_trash = {301, 302}
        r = self.ok("draft-delete", "301", "302", "301")
        self.assertEqual(([d["id"] for d in r["deleted"]], r["folder"]), ([301, 302], "Trash"))
        self.assertEqual(self.deletes(), [MAIL + "/messages/301", MAIL + "/messages/302"])

    def test_delete_checks_all_ids_before_the_first_one_goes(self):
        self.drafts()
        self.assertEqual(self.run_cli("draft-delete", "301", "101")[0], 1)
        self.assertEqual(self.deletes(), [])

    def test_delete_reports_what_is_gone_when_one_fails(self):
        self.drafts()
        self.may_trash, Fake.delete_fails = {301, 302}, {302}
        rc, _, err = self.run_cli("draft-delete", "301", "302")
        self.assertEqual(rc, 2)
        self.assertIn("draft 302 could not be deleted", err)
        self.assertIn("already in Trash: [301]", err)

    def test_delete_needs_a_separate_trash_folder_in_the_settings(self):
        # Mail moves a deleted message to the folder in the account's settings, and deletes for good when it is there already
        self.drafts()
        for trash in (None, 12, 14, 999):  # none set, the Drafts folder itself, a folder without the role, a folder that is gone
            Fake.accounts = [dict(ACCOUNT, trashMailboxId=trash)]
            for args in (("draft-delete", "301"), ("draft", "--reply", "101", "--replace", "301", "x")):
                rc, _, err = self.run_cli(*args)
                self.assertEqual((rc, self.deletes()), (1, []), (trash, args))
                self.assertIn("no separate Trash folder", err)
        self.assertNotIn(("POST", MAIL + "/drafts"), Fake.every)

    def test_delete_refuses_a_folder_that_is_drafts_and_trash_at_once(self):
        self.drafts()
        Fake.accounts = [dict(ACCOUNT, trashMailboxId=12)]
        drafts = BOXES[1][1]
        self.addCleanup(drafts.update, specialUse=["drafts"])
        drafts["specialUse"] = ["drafts", "trash"]
        rc, _, err = self.run_cli("draft-delete", "301")
        self.assertEqual((rc, self.deletes()), (1, []))
        self.assertIn("no separate Trash folder", err)

    def test_the_drafts_folder_is_the_one_in_the_settings(self):
        self.drafts(m305=a_draft(305, "In another folder", mailboxId=14))
        for drafts in (None, 14):  # 14 is set, but is no Drafts folder on the mail server
            Fake.accounts = [dict(ACCOUNT, draftsMailboxId=drafts)]
            for mid in ("301", "305"):
                rc, _, err = self.run_cli("draft-delete", mid)
                self.assertEqual((rc, self.deletes()), (1, []), (drafts, mid))
                self.assertIn("not in a Drafts folder", err)

    def test_delete_in_a_named_account(self):
        self.drafts()
        Fake.accounts = [ACCOUNT, SECOND]
        self.may_trash = {301}
        self.assertEqual(self.run_cli("draft-delete", "301", "--account", "2")[0], 1)
        self.assertEqual(self.ok("draft-delete", "301", "--account", "1")["deleted"][0]["id"], 301)

    def test_delete_and_replace_refuse_bad_ids(self):
        for args in (("draft-delete",), ("draft-delete", "x"), ("draft-delete", "-1"), ("draft-delete", "1/../2"),
                     ("draft", "--reply", "101", "--replace", "../1", "x")):
            self.assertEqual(self.run_cli(*args)[0], 1, args)
        self.assertEqual([p for m, p in Fake.every if m != "GET"], [])

    def test_no_change_commands(self):
        for sub in ("send", "delete", "move", "flag"):
            rc, _, err = self.run_cli(sub, "101")
            self.assertEqual(rc, 1, sub)
            self.assertIn("unknown mail command", err)


if __name__ == "__main__":
    unittest.main()
