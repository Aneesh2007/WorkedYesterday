"""Config, environment, child processes, secrets and exit codes."""
import os
import unittest

from harness import ProjectTest


class BehaviourTest(ProjectTest):
    def test_config_edit_read_by_a_child_process(self):
        self.write("conf.ini", "mode=fast\n")
        self.write("run.sh", "sh -c 'grep -q mode=fast conf.ini'\n")
        self.passes("sh", "run.sh")
        self.write("conf.ini", "mode=slow\n")
        report = self.fails("sh", "run.sh")
        self.assertTopSuspect(report, "file conf.ini: modified")
        self.assertIn("-mode=fast", report)

    def test_config_that_appears(self):
        self.write("run.sh", "if [ -e extra.conf ]; then exit 4; fi\n")
        self.passes("sh", "run.sh")
        self.write("extra.conf", "x\n")
        self.assertTopSuspect(self.fails("sh", "run.sh"), "file extra.conf: appeared")

    def test_file_made_by_the_failure_is_not_a_suspect(self):
        self.write("conf", "good\n")
        self.write("run.sh", "[ -e failures.txt ]; grep -q good conf && exit 0\n"
                             "echo conf > failures.txt; exit 1\n")
        self.passes("sh", "run.sh")
        self.write("conf", "evil\n")
        report = self.fails("sh", "run.sh")
        self.assertTopSuspect(report, "file conf: modified")
        self.assertIn("Probably unrelated: failures.txt", report)

    def test_environment_change_hides_the_value(self):
        self.write("run.sh", '[ "$API_TOKEN" = hunter2 ]\n')
        self.passes("sh", "run.sh", API_TOKEN="hunter2", OTHER="1")
        report = self.fails("sh", "run.sh", API_TOKEN="hunter3", OTHER="2")
        self.assertTopSuspect(report, "env API_TOKEN: value changed")
        self.assertIn("Probably unrelated: OTHER", report)
        self.assertNotIn("hunter", report)

    def test_no_change_is_reported_honestly(self):
        # Fails on every second run through a counter outside wy's view: the clock.
        self.write("run.sh", '[ "$(date +%s)" -lt "$1" ]\n')
        import time
        deadline = str(int(time.time()) + 2)
        self.passes("sh", "run.sh", deadline)
        time.sleep(2.1)
        self.assertIn("No recorded input changed", self.fails("sh", "run.sh", deadline))

    def test_output_and_exit_code_pass_through(self):
        result = self.wy("run", "sh", "-c", "echo hello; exit 7")
        self.assertEqual((result.stdout, result.returncode), ("hello\n", 7))
        self.assertIn("no recorded", result.stderr)
        self.assertEqual(self.wy("run", "no-such-command").returncode, 127)

    def test_help_and_version(self):
        for option in ("--help", "-h"):
            result = self.wy(option)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            self.assertIn("wy prove", result.stdout)
        result = self.wy("--version")
        self.assertEqual(result.returncode, 0)
        self.assertRegex(result.stdout, r"^wy \d+\.\d+\.\d+\n$")
        for mistake in ((), ("rnu", "x"), ("prove", "--netwrok")):
            result = self.wy(*mistake)
            self.assertEqual((result.returncode, result.stdout), (2, ""))
            self.assertIn("usage", result.stderr)

    def test_log_and_show(self):
        self.write("a.txt", "x")
        self.passes("cat", "a.txt")
        self.assertIn("cat a.txt", self.wy("log").stdout)
        self.assertIn("project   a.txt", self.wy("show").stdout)


if __name__ == "__main__":
    unittest.main()
