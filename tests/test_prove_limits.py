"""wy prove must not harm real files, and must admit what it cannot prove."""
import os
import socket
import unittest

from harness import ProjectTest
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
