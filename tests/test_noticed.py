"""Changes to things a command notices without reading them: names and permissions."""
import os
import subprocess
import sys
import unittest

from harness import ROOT, ProjectTest


class NoticedTest(ProjectTest):
    def path(self, name):
        return os.path.join(self.dir, name)

    def broken_by(self, change, script, expected):
        """run.sh passes, then change() breaks it. wy must name and prove that."""
        self.write("run.sh", script + "\n")
        self.passes("sh", "run.sh")
        change()
        self.assertTopSuspect(self.fails("sh", "run.sh"), expected)
        self.assertProven(self.prove(), expected)

    def test_file_added_to_a_listed_folder(self):
        self.write("d/one", "")
        self.broken_by(lambda: self.write("d/two", ""),
                       "[ $(ls d | wc -l) = 1 ]", "file d/two: added")

    def test_file_added_to_an_empty_folder(self):
        os.mkdir(self.path("d"))  # undoing the change must not remove d itself
        self.broken_by(lambda: self.write("d/two", ""),
                       "[ -d d ] && [ $(ls d | wc -l) = 0 ]", "file d/two: added")

    def test_new_folder_is_one_change(self):
        self.write("d/one", "")

        def change():
            self.write("d/new/deep/x", "bad\n")
            self.write("d/new/y", "fine\n")
        self.broken_by(change, "! grep -rq bad d", "folder d/new: added")

    def test_folder_closed_in_which_only_a_temporary_file_was_made(self):
        if os.getuid() == 0:
            self.skipTest("root may write everywhere")
        os.mkdir(self.path("d"))
        self.addCleanup(os.chmod, self.path("d"), 0o755)
        self.broken_by(lambda: os.chmod(self.path("d"), 0o555),
                       "echo new > d/out && rm d/out", "folder d: can no longer be written")

    def test_file_edited_while_the_command_runs(self):
        self.write("conf", "good\n")
        self.write("run.sh", "cat conf; sleep 1\n")
        with subprocess.Popen([sys.executable, os.path.join(ROOT, "bin/wy"), "run", "sh", "run.sh"],
                              cwd=self.dir, env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as process:
            process.stdout.readline()  # it has read conf by now
            self.write("conf", "evil\n")
            report = process.stderr.read()
        self.assertIn("WARNING: conf changed while the command ran", report)
        self.write("run.sh", "cat conf; chmod 600 conf\n")
        self.assertNotIn("WARNING", self.passes("sh", "run.sh").stderr)

    def test_file_gone_that_was_never_read(self):
        self.write("marker", "")
        self.broken_by(lambda: os.unlink(self.path("marker")),
                       "[ -e marker ]", "file marker: deleted")

    def test_link_that_points_elsewhere(self):
        os.symlink("v1", self.path("current"))

        def change():
            os.unlink(self.path("current"))
            os.symlink("v2", self.path("current"))
        self.broken_by(change, '[ "$(readlink current)" = v1 ]',
                       "file current: was a link to v1, now a link to v2")

    def test_program_that_may_no_longer_run(self):
        self.write("t.sh", "#!/bin/sh\necho hi\n")
        os.chmod(self.path("t.sh"), 0o755)
        self.broken_by(lambda: os.chmod(self.path("t.sh"), 0o644), "./t.sh",
                       "file t.sh: can no longer be run (permissions changed)")

    def test_command_that_no_longer_starts(self):
        self.write("t.sh", "#!/bin/sh\necho hi\n")
        os.chmod(self.path("t.sh"), 0o755)
        self.passes("./t.sh")
        os.chmod(self.path("t.sh"), 0o644)
        self.assertTopSuspect(self.fails("./t.sh"), "file t.sh: can no longer be run")
        self.assertProven(self.prove(), "file t.sh: can no longer be run")
        os.unlink(self.path("t.sh"))
        self.fails("./t.sh")
        self.assertProven(self.prove(), "file t.sh: deleted")

    def test_file_that_may_no_longer_be_read(self):
        self.write("conf", "good\n")
        self.broken_by(lambda: os.chmod(self.path("conf"), 0), "grep -q good conf",
                       "file conf: can no longer be read")

    def test_folder_that_may_no_longer_be_entered(self):
        self.write("d/conf", "good\n")
        self.addCleanup(os.chmod, self.path("d"), 0o755)
        self.broken_by(lambda: os.chmod(self.path("d"), 0o600), "grep -q good d/conf",
                       "folder d: can no longer be entered (permissions changed)")

    def test_folder_that_may_no_longer_be_written(self):
        self.write("out/old", "")
        self.addCleanup(os.chmod, self.path("out"), 0o755)
        self.broken_by(lambda: os.chmod(self.path("out"), 0o555),
                       "echo hi > out/new.$$",
                       "folder out: can no longer be written (permissions changed)")

    def test_no_noise_from_caches_or_the_commands_own_files(self):
        self.write("conf", "good\n")
        self.write("run.sh", "find . >/dev/null; grep -q good conf && exit 0\n"
                             "mkdir -p out d; date > out/$$.log; date > d.$$; exit 1\n")
        self.passes("sh", "run.sh")
        self.write("conf", "evil\n")
        for name in (".git/x", "__pycache__/x.pyc", ".pytest_cache/x", "conf"):
            self.write(name, "evil\n")
        report = self.fails("sh", "run.sh")
        self.assertIn("1 change(s) since then", report)
        # What an earlier failure left behind may matter, but comes last.
        report = self.fails("sh", "run.sh")
        self.assertTopSuspect(report, "file conf: modified")
        self.assertNotIn("  2. ", report)
        self.assertProven(self.prove(), "file conf: modified")


if __name__ == "__main__":
    unittest.main()
