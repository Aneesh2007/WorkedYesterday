"""wy prove must not harm real files, and must admit what it cannot prove."""
import os
import socket
import unittest

from harness import ProjectTest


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

    def test_secret_value_is_named_as_the_remaining_suspect(self):
        self.write("run.sh", '[ "$API_TOKEN" = hunter2 ]\n')
        self.passes("sh", "run.sh", API_TOKEN="hunter2")
        self.fails("sh", "run.sh", API_TOKEN="hunter3")
        report = self.prove(API_TOKEN="hunter3")
        self.assertIn("NOT PROVEN", report)
        self.assertIn("could not undo env API_TOKEN", report)
        self.assertIn("API_TOKEN is not set", self.prove())

    def test_changed_secret_does_not_block_an_innocent_verdict(self):
        self.write("conf", "good\n")
        self.write("run.sh", "grep -q good conf\n")
        self.passes("sh", "run.sh", API_TOKEN="hunter2")
        self.write("conf", "evil\n")
        self.fails("sh", "run.sh", API_TOKEN="hunter3")
        self.assertProven(self.prove(API_TOKEN="hunter3"), "file conf: modified")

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
