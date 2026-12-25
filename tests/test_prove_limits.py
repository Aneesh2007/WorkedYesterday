"""wy prove must not harm real files, and must admit what it cannot prove."""
import os
import shlex
import socket
import subprocess
import sys
import unittest

from harness import ROOT, ProjectTest
from wy.tracer import find_strace


class ProveLimitsTest(ProjectTest):
    def break_config(self, script):
        self.write("conf", "good\n")
        self.write("run.sh", script + "\ngrep -q good conf\n")
        self.passes("sh", "run.sh")
        self.write("conf", "evil\n")
        self.fails("sh", "run.sh")

    def snapshot_of_disk(self):
        found = {}
        for folder, _, names in os.walk(self.dir):
            if ".wy" not in folder:
                for name in names:
                    with open(os.path.join(folder, name)) as f:
                        found[os.path.join(folder, name)] = f.read()
        return found

    def test_destructive_command_cannot_touch_real_files(self):
        self.write("precious/data.txt", "keep me\n")
        self.break_config("[ -z \"$ARMED\" ] || { rm -rf precious; echo x > stray; echo x >> conf; }")
        # Record the same failure again, now with a command that destroys things.
        self.write("precious/data.txt", "keep me\n")
        self.write("run.sh", "rm -rf precious; echo x > stray\ngrep -q good conf\n")
        before = self.snapshot_of_disk()
        report = self.prove()
        self.assertProven(report, "file conf: modified")
        self.assertEqual(self.snapshot_of_disk(), before)

    def test_command_runs_as_the_same_user_and_folder(self):
        self.break_config(f'[ "$(id -u)" = {os.getuid()} ] || exit 9; [ "$PWD" = "{self.dir}" ] || exit 8')
        self.assertProven(self.prove(), "file conf: modified")

    def test_network_is_off_unless_asked_for(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            self.break_config(f"bash -c 'echo > /dev/tcp/127.0.0.1/{port}' || exit 3")
            offline = self.prove()
            self.assertIn("NOT PROVEN", offline)
            self.assertIn("--network", offline)
            self.assertProven(self.prove("--network"), "file conf: modified")

    def with_personal_key(self, script):
        """A project beside a home folder that holds a key wy must not copy."""
        self.write("home/.netrc", "one\n")
        self.write("work/conf", "good\n")
        self.write("work/run.sh", script)
        root = self.dir
        self.addCleanup(setattr, self, "dir", root)
        self.dir = os.path.join(root, "work")
        self.env.update(HOME=os.path.join(root, "home"), WY_STRACE=find_strace())
        self.passes("sh", "run.sh")
        with open(os.path.join(root, "home/.netrc"), "w") as f:
            f.write("two\n")

    def test_change_that_cannot_be_undone_is_named_as_the_suspect(self):
        self.with_personal_key("grep -q one $HOME/.netrc\n")
        self.fails("sh", "run.sh")
        report = self.prove()
        self.assertIn("NOT PROVEN", report)
        self.assertRegex(report, r"could not undo file \S+\.netrc.*personal key")

    def test_change_that_cannot_be_undone_does_not_block_a_proof(self):
        self.with_personal_key("cat $HOME/.netrc; grep -q good conf\n")
        self.write("conf", "evil\n")
        self.fails("sh", "run.sh")
        self.assertProven(self.prove(), "file conf: modified")

    def test_secret_variable_is_proven_and_not_shown(self):
        self.write("run.sh", '[ "$API_TOKEN" = hunter2 ]\n')
        self.passes("sh", "run.sh", API_TOKEN="hunter2")
        self.fails("sh", "run.sh", API_TOKEN="hunter3")
        report = self.prove()  # this shell does not have the variable at all
        self.assertProven(report, "env API_TOKEN: value changed")
        self.assertNotIn("hunter", report)

    def test_pipes_end_normally(self):
        # Python ignores SIGPIPE. If the command inherited that, `yes` would complain.
        self.break_config("[ -z \"$( (yes | head -1 >/dev/null) 2>&1 )\" ] || exit 6")
        self.assertProven(self.prove(), "file conf: modified")

    def typed(self, script, answer="10\n"):
        """Run a Python script as a user who types the answer."""
        self.write("ask.py", script)
        return subprocess.run([sys.executable, os.path.join(ROOT, "bin/wy"), "run", "python3",
                               "ask.py"], cwd=self.dir, env=self.env, input=answer, text=True,
                              capture_output=True).returncode

    def test_command_that_waits_for_typing(self):
        self.assertEqual(self.typed("a = int(input())\nprint(a)\n"), 0)
        self.assertEqual(self.typed("a = int(input())\nprint(b)\n"), 1)
        report = self.prove()
        self.assertIn("NOT PROVEN. The command waits for typed input", report)
        self.assertNotIn("--network", report)
        advice = next(line for line in report.splitlines() if "wy run" in line)
        command = shlex.split(advice.replace("YOUR-ANSWER", "10"))[1:]
        self.write("ask.py", "a = int(input())\nprint(a)\n")
        self.passes(*command[1:])
        self.write("ask.py", "a = int(input())\nprint(b)\n")
        self.fails(*command[1:])
        report = self.prove()
        self.assertProven(report, "file ask.py: modified")
        self.assertIn("name 'b' is not defined", report)

    def test_new_question_is_not_blamed_for_another_failure(self):
        # Asking a question is harmless when somebody answers it. Only conf is to blame.
        script = "import helper\nassert open('conf').read() == 'good\\n', 'bad conf'\n"
        ask, check = script.splitlines(keepends=True)
        for script in (ask + check, check + ask):
            with self.subTest(script=script):
                self.write("helper.py", "")
                self.write("conf", "good\n")
                self.assertEqual(self.typed(script), 0)
                self.write("helper.py", "answer = input()\n")
                self.assertEqual(self.typed(script), 0)
                self.write("helper.py", "")
                self.assertEqual(self.typed(script), 0)
                self.write("helper.py", "answer = input()\n")
                self.write("conf", "evil\n")
                self.assertEqual(self.typed(script), 1)
                report = self.prove()
                self.assertNotIn("PROVEN CAUSE", report)
                self.assertIn("waits for typed input", report)

    def test_failure_from_input_that_was_really_empty(self):
        self.write("ask.py", "print(1)\n")
        self.passes("python3", "ask.py")
        self.write("ask.py", "print(input())\n")
        subprocess.run([sys.executable, os.path.join(ROOT, "bin/wy"), "run", "python3", "ask.py"],
                       cwd=self.dir, env=self.env, stdin=subprocess.DEVNULL, capture_output=True)
        report = self.prove()
        self.assertProven(report, "file ask.py: modified")
        self.assertIn("EOF when reading a line", report)

    def test_flaky_command(self):
        # The result depends on the clock, so identical runs disagree.
        self.write("run.sh", "[ $(( $(date +%s%N) / 1000 % 2 )) = 0 ]\n")
        for _ in range(40):
            if self.wy("run", "sh", "run.sh").returncode == 0:
                break
        for _ in range(40):
            if self.wy("run", "sh", "run.sh").returncode != 0:
                break
        report = self.prove()
        self.assertNotIn("PROVEN CAUSE", report)
        self.assertRegex(report, "FLAKY|NOT PROVEN")

    def test_problem_that_is_already_fixed(self):
        self.break_config("")
        self.write("conf", "good\n")
        self.assertIn("With nothing undone, the command passes", self.prove())

    def test_nothing_to_prove(self):
        self.assertIn("nothing to prove", self.prove())
        self.write("a", "x")
        self.passes("cat", "a")
        self.assertIn("nothing to prove", self.prove())


if __name__ == "__main__":
    unittest.main()
