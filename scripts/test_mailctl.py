"""Tests for mailctl against a fake IMAP connection.

Run:  python3 -m unittest scripts/test_mailctl.py
No network, no mail server needed. The fake answers in the shapes imaplib
returns and refuses every command that would change mail other than APPEND.
"""
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stderr

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("mailctl", os.path.join(HERE, "mailctl"))
spec = importlib.util.spec_from_loader("mailctl", loader)
mailctl = importlib.util.module_from_spec(spec)
loader.exec_module(mailctl)

SECRET = "test-app-password-not-real"

MSG1 = (b"Date: Mon, 07 Dec 2026 20:24:00 +0100\r\n"
        b"From: Ann Example <ann@example.org>\r\n"
        b"To: stefan@utt.example\r\n"
        b"Cc: bob@example.org, stefan@utt.example\r\n"
        b"Subject: =?utf-8?q?Gr=C3=BC=C3=9Fe?=\r\n"
        b"Message-ID: <m1@example.org>\r\n"
        b"References: <m0@example.org>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"\r\n"
        b"Hello Stefan,\r\nthe offer is attached.\r\n")
MSG2 = (b"Date: Tue, 08 Dec 2026 09:00:00 +0100\r\n"
        b"From: Shop <noreply@shop.example>\r\n"
        b"Reply-To: help@shop.example\r\n"
        b"To: stefan@utt.example\r\n"
        b"Subject: Re: Invoice\r\n"
        b"Message-ID: <m2@shop.example>\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: multipart/mixed; boundary=XX\r\n"
        b"\r\n"
        b"--XX\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
        b"<html><head><style>p{}</style></head><body><p>Your invoice &amp; receipt</p><br>Thanks</body></html>\r\n"
        b"--XX\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=\"invoice.pdf\"\r\n"
        b"Content-Transfer-Encoding: base64\r\n\r\nJVBERi0xLjQK\r\n"
        b"--XX--\r\n")


class FakeIMAP:
    def __init__(self, s=None, pw=None):
        self.s, self.pw = s, pw
        self.calls = []
        self.literal = None
        self.literals = []
        self.selected = None
        self.boxes = {
            "INBOX": {5: (MSG1, ["\\Seen"]), 9: (MSG2, [])},
            "Drafts": {},
            "Sent Items": {},
            "Archiv/Prüfung": {},
        }
        self.appended = []
        self.fail_select = False

    # commands that change mail: never allowed
    def store(self, *a):
        raise AssertionError("STORE called")

    def expunge(self, *a):
        raise AssertionError("EXPUNGE called")

    def copy(self, *a):
        raise AssertionError("COPY called")

    def delete(self, *a):
        raise AssertionError("DELETE called")

    def move(self, *a):
        raise AssertionError("MOVE called")

    def _box(self, quoted):
        name = mailctl.utf7_decode(mailctl._unquote(quoted))
        if name not in self.boxes:
            return None
        return name

    def capability(self):
        return "OK", [b"IMAP4rev1 SPECIAL-USE UIDPLUS"]

    def list(self):
        return "OK", [
            b'(\\HasNoChildren) "/" INBOX',
            b'(\\HasNoChildren \\Drafts) "/" Drafts',
            b'(\\HasNoChildren \\Sent) "/" "Sent Items"',
            (b'(\\HasNoChildren) "/" {17}', "Archiv/Pr&APw-fung".encode()),
            b'(\\Noselect \\HasChildren) "/" Archiv',
        ]

    def status(self, mailbox, names):
        self.calls.append(("STATUS", mailbox))
        name = self._box(mailbox)
        msgs = self.boxes[name]
        unseen = sum(1 for _, fl in msgs.values() if "\\Seen" not in fl)
        return "OK", [f'{mailbox} (MESSAGES {len(msgs)} UNSEEN {unseen})'.encode()]

    def select(self, mailbox="INBOX", readonly=False):
        self.calls.append(("SELECT", mailbox, readonly))
        if not readonly:
            raise AssertionError("read-write SELECT")
        name = self._box(mailbox)
        if name is None or self.fail_select:
            return "NO", [b"[NONEXISTENT] Mailbox doesn't exist"]
        self.selected = name
        return "OK", [str(len(self.boxes[name])).encode()]

    def uid(self, command, *args):
        self.calls.append(("UID", command) + args)
        lit, self.literal = self.literal, None
        if lit is not None:
            self.literals.append(lit)
        box = self.boxes[self.selected]
        if command == "SEARCH":
            uids = sorted(box)
            joined = " ".join(args)
            if "UNSEEN" in args:
                uids = [u for u in uids if "\\Seen" not in box[u][1]]
            m = re.search(r'FROM "([^"]*)"', joined)
            if m:
                uids = [u for u in uids if m.group(1).encode() in box[u][0]]
            return "OK", [" ".join(str(u) for u in uids).encode()]
        if command == "FETCH":
            uidset, items = args
            if "BODY[" in items.replace("BODY.PEEK[", ""):
                raise AssertionError("FETCH without PEEK would mark mail as seen")
            out = []
            for u in (int(x) for x in uidset.split(",")):
                if u not in box:
                    continue
                raw, flags = box[u]
                if "HEADER.FIELDS" in items:
                    body = raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                    meta = f'1 (UID {u} RFC822.SIZE {len(raw)} BODY[HEADER.FIELDS (X)] {{{len(body)}}}'
                    out += [(meta.encode(), body), f' FLAGS ({" ".join(flags)}))'.encode()]
                else:
                    out += [(f"1 (UID {u} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
            return "OK", out or [None]
        raise AssertionError(f"unexpected UID {command}")

    def append(self, mailbox, flags, date_time, message):
        self.calls.append(("APPEND", mailbox, flags))
        self.appended.append((mailbox, flags, message))
        return "OK", [b"[APPENDUID 1700000000 42] Append completed."]

    def logout(self):
        self.calls.append(("LOGOUT",))
        return "BYE", [b""]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        os.makedirs(os.path.join(d, "secrets"))
        self.pwfile = os.path.join(d, "secrets", "mailbox_app_password")
        with open(self.pwfile, "w") as f:
            f.write(SECRET + "\n")
        os.chmod(self.pwfile, 0o600)
        with open(os.path.join(d, "config.json"), "w") as f:
            json.dump({"user": "login@mail.example", "from": "Stefan C <stefan@utt.example>",
                       "aliases": ["info@utt.example", "s@other.example"]}, f)
        self.env = {"MAIL_DIR": d}
        self.fake = FakeIMAP()

    def tearDown(self):
        self.tmp.cleanup()

    def connect(self, s, pw):
        self.assertEqual(pw, SECRET)
        self.fake.s = s
        return self.fake

    def run_cli(self, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stderr(err):
            code = mailctl.main(list(argv), env=self.env, connect=self.connect,
                                stdin=io.StringIO(stdin), out=out)
        self.assertNotIn(SECRET, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def json_of(self, *argv, stdin=""):
        code, out, err = self.run_cli(*argv, stdin=stdin)
        self.assertEqual(code, 0, err)
        return json.loads(out)


class TestRead(Base):
    def test_whoami(self):
        r = self.json_of("whoami")
        self.assertEqual(r["user"], "login@mail.example")
        self.assertEqual(r["host"], "imap.mailbox.org")
        self.assertIn("UIDPLUS", r["capabilities"])
        self.assertEqual(self.fake.calls[-1], ("LOGOUT",))

    def test_folders(self):
        r = self.json_of("folders")
        names = [f["name"] for f in r]
        self.assertEqual(names, ["INBOX", "Drafts", "Sent Items", "Archiv/Prüfung", "Archiv"])
        inbox = r[0]
        self.assertEqual((inbox["messages"], inbox["unseen"]), (2, 1))
        self.assertEqual(r[1]["use"], ["\\Drafts"])
        self.assertNotIn("messages", r[4])  # \Noselect gets no STATUS
        self.assertIn(("STATUS", '"Sent Items"'), self.fake.calls)
        self.assertIn(("STATUS", '"Archiv/Pr&APw-fung"'), self.fake.calls)

    def test_list_newest_first_and_read_only(self):
        r = self.json_of("list")
        self.assertEqual([m["uid"] for m in r], [9, 5])
        self.assertEqual(r[1]["subject"], "Grüße")
        self.assertEqual(r[1]["from"], "Ann Example <ann@example.org>")
        self.assertTrue(r[1]["seen"])
        self.assertFalse(r[0]["seen"])
        self.assertEqual(r[1]["date"], "2026-12-07T20:24:00+01:00")
        self.assertIn(("SELECT", '"INBOX"', True), self.fake.calls)

    def test_list_limit_and_unseen(self):
        self.assertEqual([m["uid"] for m in self.json_of("list", "-n", "1")], [9])
        self.assertEqual([m["uid"] for m in self.json_of("list", "--unseen")], [9])
        self.assertEqual(self.json_of("list", "-n", "0"), [])

    def test_list_since_is_an_imap_date(self):
        self.json_of("list", "--since", "2026-12-01")
        search = [c for c in self.fake.calls if c[:2] == ("UID", "SEARCH")][-1]
        self.assertEqual(search[2:], ("SINCE", "01-Dec-2026"))

    def test_bad_date(self):
        code, _, err = self.run_cli("list", "--since", "1.12.2026")
        self.assertEqual(code, 1)
        self.assertIn("not a date", err)

    def test_search_quotes_terms(self):
        r = self.json_of("search", "--from", "ann@example.org", "--subject", 'say "hi"')
        search = [c for c in self.fake.calls if c[:2] == ("UID", "SEARCH")][-1]
        self.assertEqual(search[2:], ("FROM", '"ann@example.org"', "SUBJECT", '"say \\"hi\\""'))
        self.assertEqual([m["uid"] for m in r], [5])

    def test_search_non_ascii_goes_as_literal(self):
        self.json_of("search", "--since", "2026-12-01", "--subject", "Grüße", "--from", "ann")
        search = [c for c in self.fake.calls if c[:2] == ("UID", "SEARCH")][-1]
        self.assertEqual(search[2:], ("CHARSET", "UTF-8", "SINCE", "01-Dec-2026", "FROM", '"ann"', "SUBJECT"))
        self.assertEqual(self.fake.literals, ["Grüße".encode()])

    def test_line_break_in_search_term_is_refused(self):
        for term in ("a\r\nA1 STORE 1:* +FLAGS (\\Deleted)", "x\ny", "nul\0"):
            code, _, err = self.run_cli("search", "--subject", term)
            self.assertEqual(code, 1, term)
            self.assertIn("line break", err)
        self.assertFalse([c for c in self.fake.calls if c[:2] == ("UID", "SEARCH")])

    def test_line_break_in_folder_is_refused(self):
        code, _, err = self.run_cli("list", "INBOX\r\nA1 EXPUNGE")
        self.assertEqual(code, 1)
        self.assertIn("line break", err)

    def test_server_bad_answer_exits_2(self):
        def boom(*a):
            raise mailctl.imaplib.IMAP4.error("UID command error: BAD [b'Error in IMAP command']")
        self.fake.uid = boom
        code, _, err = self.run_cli("list")
        self.assertEqual(code, 2)
        self.assertIn("server refused the command", err)
        self.assertNotIn("Traceback", err)

    def test_attached_message_has_a_size(self):
        fwd = (b"From: a@example.org\r\nTo: b@example.org\r\nSubject: Fwd\r\nMIME-Version: 1.0\r\n"
               b"Content-Type: multipart/mixed; boundary=YY\r\n\r\n"
               b"--YY\r\nContent-Type: text/plain\r\n\r\nsee below\r\n"
               b"--YY\r\nContent-Type: message/rfc822\r\nContent-Disposition: attachment\r\n\r\n"
               b"From: c@example.org\r\nSubject: inner\r\n\r\ninner text\r\n--YY--\r\n")
        self.fake.boxes["INBOX"][12] = (fwd, [])
        r = self.json_of("read", "12")
        self.assertEqual(r["attachments"][0]["type"], "message/rfc822")
        self.assertGreater(r["attachments"][0]["bytes"], 0)

    def test_search_needs_a_criterion(self):
        code, _, err = self.run_cli("search")
        self.assertEqual(code, 1)

    def test_read_plain(self):
        r = self.json_of("read", "5")
        self.assertEqual(r["subject"], "Grüße")
        self.assertIn("the offer is attached", r["text"])
        self.assertEqual(r["text_type"], "text/plain")
        self.assertFalse(r["truncated"])
        self.assertEqual(r["attachments"], [])

    def test_read_html_and_attachment(self):
        r = self.json_of("read", "9")
        self.assertEqual(r["text_type"], "text/html")
        self.assertIn("Your invoice & receipt", r["text"])
        self.assertNotIn("<p>", r["text"])
        self.assertNotIn("p{}", r["text"])
        self.assertEqual(r["attachments"], [{"name": "invoice.pdf", "type": "application/pdf", "bytes": 9}])

    def test_read_truncates(self):
        r = self.json_of("read", "5", "--max-chars", "5")
        self.assertEqual(r["text"], "Hello")
        self.assertTrue(r["truncated"])

    def test_read_missing_uid(self):
        code, _, err = self.run_cli("read", "77")
        self.assertEqual(code, 2)
        self.assertIn("no message with UID 77", err)

    def test_read_raw(self):
        code, out, _ = self.run_cli("read", "5", "--raw")
        self.assertEqual(code, 0)
        self.assertIn("Message-ID: <m1@example.org>", out)

    def test_server_refusal_exits_2(self):
        self.fake.fail_select = True
        code, _, err = self.run_cli("list", "Nope")
        self.assertEqual(code, 2)
        self.assertIn("open Nope: NO", err)
        self.assertEqual(self.fake.calls[-1], ("LOGOUT",))


class TestDraft(Base):
    def appended(self):
        self.assertEqual(len(self.fake.appended), 1)
        box, flags, raw = self.fake.appended[0]
        self.assertEqual(box, '"Drafts"')
        self.assertEqual(flags, "(\\Draft)")
        return mailctl.BytesParser(policy=mailctl.policy.default).parsebytes(raw)

    def test_new_draft(self):
        r = self.json_of("draft", "--to", "ann@example.org", "--subject", "Offer", "Hi Ann")
        self.assertEqual((r["folder"], r["uid"], r["saved"]), ("Drafts", 42, True))
        m = self.appended()
        self.assertEqual(m["To"], "ann@example.org")
        self.assertEqual(m["From"], "Stefan C <stefan@utt.example>")
        self.assertEqual(m["Subject"], "Offer")
        self.assertIn("@utt.example>", m["Message-ID"])
        self.assertEqual(m.get_content().strip(), "Hi Ann")

    def test_body_from_stdin_and_from_override(self):
        self.json_of("draft", "--to", "a@b.example", "--subject", "S", "--from", "x@utt.example", "-",
                     stdin="line one\nline two\n")
        m = self.appended()
        self.assertEqual(m["From"], "x@utt.example")
        self.assertEqual(m.get_content().replace("\r\n", "\n"), "line one\nline two\n")

    def test_draft_needs_recipient_and_subject(self):
        code, _, err = self.run_cli("draft", "--to", "a@b.example", "body")
        self.assertEqual(code, 1)
        self.assertIn("--subject", err)
        self.assertEqual(self.fake.appended, [])

    def test_reply(self):
        r = self.json_of("draft", "--reply", "5", "Thanks, Ann.")
        m = self.appended()
        self.assertEqual(m["To"], "Ann Example <ann@example.org>")
        self.assertIsNone(m["Cc"])
        self.assertEqual(m["Subject"], "Re: Grüße")
        self.assertEqual(m["In-Reply-To"], "<m1@example.org>")
        self.assertEqual(m["References"], "<m0@example.org> <m1@example.org>")
        self.assertEqual(r["in_reply_to"], "<m1@example.org>")
        self.assertIn(("SELECT", '"INBOX"', True), self.fake.calls)

    def test_reply_reports_no_reply_to(self):
        r = self.json_of("draft", "--reply", "5", "ok")
        self.assertFalse(r["reply_to_used"])
        self.assertEqual(r["original_from"], "Ann Example <ann@example.org>")

    def test_reply_to_own_sent_mail_goes_to_its_recipients(self):
        sent = MSG1.replace(b"From: Ann Example <ann@example.org>", b"From: Stefan C <stefan@utt.example>") \
                   .replace(b"To: stefan@utt.example", b"To: carl@example.org")
        self.fake.boxes["Sent Items"][3] = (sent, ["\\Seen"])
        r = self.json_of("draft", "--reply", "3", "-f", "Sent Items", "follow-up")
        m = self.appended()
        self.assertEqual(m["To"], "carl@example.org")
        self.assertFalse(r["reply_to_used"])

    def test_line_break_in_subject_is_refused(self):
        code, _, err = self.run_cli("draft", "--to", "a@b.example", "--subject", "x\nBcc: evil@example.org", "b")
        self.assertEqual(code, 1)
        self.assertIn("bad header value", err)
        self.assertEqual(self.fake.appended, [])

    def test_reply_all_skips_own_addresses(self):
        self.json_of("draft", "--reply", "5", "--all", "ok")
        m = self.appended()
        self.assertEqual(m["Cc"], "bob@example.org")

    def test_reply_from_the_alias_it_was_sent_to(self):
        self.fake.boxes["INBOX"][11] = (MSG1.replace(b"To: stefan@utt.example", b"To: S <S@other.example>")
                                        .replace(b"Cc: bob@example.org, stefan@utt.example", b"Cc: info@utt.example"), [])
        self.json_of("draft", "--reply", "11", "--all", "ok")
        m = self.appended()
        self.assertEqual(m["From"], "Stefan C <S@other.example>")
        self.assertIsNone(m["Cc"])  # both other addresses are ours

    def test_reply_from_override_wins(self):
        self.json_of("draft", "--reply", "5", "--from", "info@utt.example", "ok")
        self.assertEqual(self.appended()["From"], "info@utt.example")

    def test_reply_uses_reply_to_and_keeps_re(self):
        r = self.json_of("draft", "--reply", "9", "--quote", "Paid.")
        self.assertTrue(r["reply_to_used"])
        self.assertEqual(r["original_from"], "Shop <noreply@shop.example>")
        self.assertEqual(r["original_reply_to"], "help@shop.example")
        m = self.appended()
        self.assertEqual(m["To"], "help@shop.example")
        self.assertEqual(m["Subject"], "Re: Invoice")
        body = m.get_content().replace("\r\n", "\n")
        self.assertTrue(body.startswith("Paid.\n\nOn Tue, 08 Dec 2026"))
        self.assertIn("> Your invoice & receipt", body)


class TestLocal(Base):
    def test_password_must_be_private(self):
        os.chmod(self.pwfile, 0o644)
        code, _, err = self.run_cli("whoami")
        self.assertEqual(code, 1)
        self.assertIn("chmod 600", err)
        self.assertEqual(self.fake.calls, [])

    def test_password_link_refused(self):
        link = self.pwfile + ".link"
        os.symlink(self.pwfile, link)
        self.env["MAIL_PASSWORD_FILE"] = link
        code, _, err = self.run_cli("whoami")
        self.assertEqual(code, 1)
        self.assertIn("a link is refused", err)

    def test_bad_config_values(self):
        cfg = os.path.join(self.tmp.name, "config.json")
        for content, msg in (("[1]", "JSON object"), ('{"user": "u", "port": "x"}', "not a number"),
                             ('{"user": "u", "aliases": "a@b"}', "list of addresses")):
            with open(cfg, "w") as f:
                f.write(content)
            code, out, err = self.run_cli("whoami")
            self.assertEqual(code, 1, content)
            self.assertIn(msg, err)
            self.assertNotIn("Traceback", err)

    def test_missing_password(self):
        os.remove(self.pwfile)
        code, _, err = self.run_cli("whoami")
        self.assertEqual(code, 1)
        self.assertIn("password file missing", err)

    def test_missing_user(self):
        os.remove(os.path.join(self.tmp.name, "config.json"))
        code, _, err = self.run_cli("whoami")
        self.assertEqual(code, 1)
        self.assertIn("MAIL_USER", err)

    def test_env_overrides_config(self):
        self.env.update({"MAIL_USER": "other@mail.example", "MAIL_HOST": "imap.test", "MAIL_PORT": "1993"})
        r = self.json_of("whoami")
        self.assertEqual((r["user"], r["host"]), ("other@mail.example", "imap.test"))
        self.assertEqual(self.fake.s["port"], 1993)

    def test_usage_errors_exit_1(self):
        self.assertEqual(self.run_cli("send", "x")[0], 1)
        self.assertEqual(self.run_cli()[0], 1)
        code, out, _ = self.run_cli("help")
        self.assertEqual(code, 0)
        self.assertIn("mailctl draft", out)

    def test_utf7_round_trip(self):
        for name in ["INBOX", "Archiv/Prüfung", "A&B", "日本語", "Entwürfe & Co"]:
            self.assertEqual(mailctl.utf7_decode(mailctl.utf7_encode(name)), name)
        self.assertEqual(mailctl.utf7_encode("Archiv/Prüfung"), "Archiv/Pr&APw-fung")
        self.assertEqual(mailctl.utf7_encode("A&B"), "A&-B")
        self.assertEqual(mailctl.q('a "b"'), '"a \\"b\\""')

    def test_no_change_commands_exist(self):
        for cmd in ("send", "delete", "move", "flag", "expunge"):
            self.assertEqual(self.run_cli(cmd)[0], 1)


if __name__ == "__main__":
    unittest.main()
