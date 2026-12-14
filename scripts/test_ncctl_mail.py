"""Tests for `ncctl mail` against a fake Nextcloud Mail.

Run:  python3 -m unittest scripts/test_ncctl_mail.py
No network, no Nextcloud needed. Every test also checks that the only writes
are the two draft calls (create, then put in the Drafts folder).
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ncctl")
SECRET = "test-app-password-not-real"
MAIL = "/index.php/apps/mail/api"

ACCOUNT = {"accountId": 1, "emailAddress": "stefan@utt.example", "name": "Stefan C", "isDelegated": True,
           "aliases": [{"id": 7, "alias": "info@utt.example", "name": "UTT"},
                       {"id": 8, "alias": "s@other.example", "name": "Stefan"}]}
SECOND = {"accountId": 2, "emailAddress": "home@else.example", "name": "Home", "isDelegated": True, "aliases": []}
BOXES = {1: [{"databaseId": 11, "name": "INBOX", "displayName": "INBOX", "specialRole": "inbox", "specialUse": ["inbox"], "unread": 3},
             {"databaseId": 12, "name": "Drafts", "displayName": "Drafts", "specialRole": "drafts", "specialUse": ["drafts"], "unread": 0},
             {"databaseId": 13, "name": "Sent", "displayName": "Sent", "specialRole": "sent", "specialUse": ["sent"], "unread": 0},
             {"databaseId": 14, "name": "Projects/Acme", "displayName": "Projects/Acme", "specialRole": None, "specialUse": [], "unread": 1}],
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


class Fake(BaseHTTPRequestHandler):
    log = []
    every = []  # all requests of the current test, across run_cli calls
    accounts = [ACCOUNT]
    cached = {11, 13, 14, 21}
    move_fails = False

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
            return self._send(200, {"databaseId": mid, "mailboxId": MESSAGES[mid]["mailboxId"]})
        if m == "GET" and p.startswith("/ocs/v2.php/apps/mail/message/"):
            mid = int(p.rsplit("/", 1)[1])
            if mid not in MESSAGES:
                return self._send(404, {"ocs": {"data": "Account not found."}})
            return self._send(200, {"ocs": {"meta": {"status": "ok"}, "data": MESSAGES[mid]}})
        if m == "POST" and p.startswith(MAIL + "/mailboxes/") and p.endswith("/sync"):
            Fake.cached.add(int(p.split("/")[-2]))
            return self._send(200, {"newMessages": [], "changedMessages": [], "vanishedMessages": []})
        if m == "POST" and p == MAIL + "/drafts":
            return self._send(201, {"status": "success", "data": {"id": 555}})
        if m == "POST" and p == MAIL + "/drafts/move/555":
            if Fake.move_fails:
                return self._send(500, {"status": "error", "data": "Could not move draft to IMAP"})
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

    def tearDown(self):
        writes = [(m, p) for m, p in Fake.every if m != "GET"]
        allowed = {("POST", MAIL + "/drafts"), ("POST", MAIL + "/drafts/move/555"), ("POST", MAIL + "/mailboxes/12/sync")}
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
        self.assertEqual(q, {"mailboxId": "11", "limit": "20"})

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
        self.assertEqual(calls[-3:], [("GET", MAIL + "/messages"), ("POST", MAIL + "/mailboxes/12/sync"), ("GET", MAIL + "/messages")])
        sync = [json.loads(b) for m, p, _, b in Fake.log if p.endswith("/sync")][0]
        self.assertTrue(sync["init"])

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

    def test_no_change_commands(self):
        for sub in ("send", "delete", "move", "flag"):
            rc, _, err = self.run_cli(sub, "101")
            self.assertEqual(rc, 1, sub)
            self.assertIn("unknown mail command", err)


if __name__ == "__main__":
    unittest.main()
