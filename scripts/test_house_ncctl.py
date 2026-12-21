"""Tests for house-ncctl, the ssh wrapper that runs the host's ncctl from another machine.

Run:  python3 -m unittest scripts/test_house_ncctl.py
A stand-in for ssh runs the remote command in a local shell, and a stand-in for ncctl prints what it got.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "house-ncctl")


class HouseNcctlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.ssh = os.path.join(d, "ssh")
        with open(self.ssh, "w") as f:
            f.write("#!%s\nimport json, os, sys\n"
                    "open(os.path.join(os.path.dirname(sys.argv[0]), 'ssh-args'), 'w').write(json.dumps(sys.argv[1:]))\n"
                    "os.execvp('sh', ['sh', '-c', sys.argv[-1]])\n" % sys.executable)
        self.ncctl = os.path.join(d, "fake ncctl")
        with open(self.ncctl, "w") as f:
            f.write("#!%s\nimport json, sys\nprint(json.dumps({'args': sys.argv[1:], 'stdin': sys.stdin.read()}))\n" % sys.executable)
        for p in (self.ssh, self.ncctl):
            os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)

    def tearDown(self):
        self.tmp.cleanup()

    def run_it(self, *args, stdin="", host=None):
        env = dict(os.environ, HOUSE_NC_SSH=self.ssh, HOUSE_NC_NCCTL=self.ncctl)
        env.pop("HOUSE_NC_HOST", None)
        if host:
            env["HOUSE_NC_HOST"] = host
        p = subprocess.run(["sh", SCRIPT, *args], input=stdin.encode(), capture_output=True, env=env, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        with open(os.path.join(self.tmp.name, "ssh-args")) as f:
            return json.loads(p.stdout), json.load(f)

    def test_arguments_arrive_as_typed(self):
        tricky = ["deck", "comment", "proj-4f2a", "[CIO, 21 Dec 12:50] it's $HOME, `date`, \"quoted\"; rm -rf / && echo"]
        got, ssh_args = self.run_it(*tricky)
        self.assertEqual(got["args"], tricky)
        self.assertEqual(ssh_args[:5], ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "house-nc"])

    def test_stdin_passes_through_and_host_can_be_set(self):
        got, ssh_args = self.run_it("deck", "comment", "D-61", "-", stdin="[CEO] line one\nline two\n", host="elsewhere")
        self.assertEqual(got, {"args": ["deck", "comment", "D-61", "-"], "stdin": "[CEO] line one\nline two\n"})
        self.assertEqual(ssh_args[4], "elsewhere")

    def test_empty_argument_survives(self):
        got, _ = self.run_it("deck", "ticket", "CIO", "Title", "")
        self.assertEqual(got["args"], ["deck", "ticket", "CIO", "Title", ""])


if __name__ == "__main__":
    unittest.main()
