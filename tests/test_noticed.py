"""Changes to things a command notices without reading them: names and permissions."""
import os
import unittest

from harness import ProjectTest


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
