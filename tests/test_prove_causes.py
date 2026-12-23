"""wy prove must name exactly the guilty changes."""
import os
import shutil
import unittest

from harness import ProjectTest
from wy.tracer import find_strace


class ProveCauseTest(ProjectTest):
    def test_config_among_many_harmless_changes(self):
        names = [f"part{i}.txt" for i in range(12)]
        for name in names:
            self.write(name, "ok\n")
        self.write("run.sh", "cat part*.txt >/dev/null; ! grep -q bad part7.txt\n")
        self.passes("sh", "run.sh")
        for name in names:
            self.write(name, "bad\n" if name == "part7.txt" else "fine\n")
        self.fails("sh", "run.sh")
        self.assertProven(self.prove(), "file part7.txt: modified")

    def test_two_packages_that_must_match(self):
        self.make_venv()
        self.install("core", "1.0", "API = 1\n")
        self.install("front", "1.0", "import core\nassert core.API == 1, 'mismatch'\nMODE = 'old'\n")
        self.write("app.py", "import front\nif front.MODE != 'old': raise ValueError('new mode')\n")
        self.passes(self.python, "app.py")
        self.install("core", "2.0", "API = 2\n")
        self.install("front", "2.0", "import core\nassert core.API == 2, 'mismatch'\nMODE = 'new'\n")
        self.fails(self.python, "app.py")
        # Half an upgrade fails too, with "mismatch", but that is another failure.
        report = self.prove()
        self.assertProven(report, "core: 1.0 -> 2.0", "front: 1.0 -> 2.0")
        self.assertNotIn("undoing only this fixes it", report)  # both must go back

    def test_upgrade_that_brings_a_helper_package(self):
        self.make_venv()
        self.install("front", "1.0", "MODE = 'old'\n")
        self.write("app.py", "import front\nassert front.MODE == 'old'\n")
        self.passes(self.python, "app.py")
        self.install("front", "2.0", "import helper\nMODE = helper.MODE\n")
        self.install("helper", "2.0", "MODE = 'new'\n")
        self.fails(self.python, "app.py")
        report = self.prove()
        self.assertProven(report, "package front", "package helper")
        fix = [line for line in report.splitlines() if "undoing only this fixes it" in line]
        self.assertEqual(len(fix), 1, report)
        self.assertIn("package front: 1.0 -> 2.0", fix[0])

    def test_two_independent_causes(self):
        self.write("a.conf", "1\n")
        self.write("b.conf", "1\n")
        self.write("run.sh", "grep -q 1 a.conf || { echo 'a Error'; exit 1; }\n"
                             "grep -q 1 b.conf || { echo 'b Error'; exit 1; }\n")
        self.passes("sh", "run.sh")
        self.write("a.conf", "2\n")
        self.write("b.conf", "2\n")
        self.fails("sh", "run.sh")
        report = self.prove()
        self.assertIn("CAUSE 1 of 2", report)
        self.assertProven(report, "file a.conf", "file b.conf")

    def test_added_and_removed_packages(self):
        self.make_venv()
        self.install("needed", "1.0", "")
        self.write("app.py", "import needed\n")
        self.passes(self.python, "app.py")
        shutil.rmtree(os.path.join(self.site, "needed"))
        shutil.rmtree(os.path.join(self.site, "needed-1.0.dist-info"))
        self.fails(self.python, "app.py")
        self.assertProven(self.prove(), "needed: removed (was 1.0)")

        self.write("app.py", "try:\n    import extra\nexcept ImportError:\n    extra = None\n"
                             "assert extra is None, 'extra got in'\n")
        self.passes(self.python, "app.py")
        self.install("extra", "3.0", "")
        self.fails(self.python, "app.py")
        self.assertProven(self.prove(), "extra: installed 3.0")

    def test_edited_module_with_a_stale_compiled_copy(self):
        self.make_venv()
        self.write("helper.py", "LIMIT = 5\n")
        self.write("app.py", "import helper\nassert helper.LIMIT == 5\n")
        self.passes(self.python, "app.py")
        self.write("helper.py", "LIMIT = 6\n")  # same length on purpose
        # Python compares whole seconds, so an instant edit would go unnoticed.
        os.utime(os.path.join(self.dir, "helper.py"), (1, 1))
        self.fails(self.python, "app.py")
        self.assertProven(self.prove(), "file helper.py: modified")

    def test_environment_variable(self):
        self.write("run.sh", '[ "$MODE" = fast ]\n')
        self.passes("sh", "run.sh", MODE="fast")
        self.fails("sh", "run.sh", MODE="slow")
        # The failing value is restored even though this shell does not have it.
        self.assertProven(self.prove(), "env MODE: value changed")

    def test_file_outside_the_project(self):
        self.write("home/.toolrc", "good\n")
        self.write("work/run.sh", "grep -q good $HOME/.toolrc\n")
        home, self.dir = os.path.join(self.dir, "home"), os.path.join(self.dir, "work")
        self.addCleanup(setattr, self, "dir", self.dir)
        self.env["WY_STRACE"] = find_strace()  # may live in the real home folder
        self.passes("sh", "run.sh", HOME=home)
        with open(os.path.join(home, ".toolrc"), "w") as f:
            f.write("evil\n")
        self.fails("sh", "run.sh", HOME=home)
        self.assertProven(self.prove(HOME=home), ".toolrc: modified")


if __name__ == "__main__":
    unittest.main()
