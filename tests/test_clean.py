"""Cleaning must free space without ever losing something still needed."""
import os
import unittest

from harness import ProjectTest
from wy import prove, snapshot
from wy.compare import Change


class CleanTest(ProjectTest):
    def objects(self):
        return sum(len(n) for _, _, n in os.walk(os.path.join(self.dir, ".wy/objects")))

    def test_old_runs_go_but_the_last_success_can_still_be_proven(self):
        self.make_venv()
        self.install("lib", "1.0", "OK = True\n")
        self.write("app.py", "import lib\nassert lib.OK\n")
        self.passes(self.python, "app.py")
        self.install("lib", "2.0", "OK = False\n")
        for i in range(8):  # push the only success far down the list
            self.write("app.py", f"import lib\n# edit {i}\nassert lib.OK\n")
            self.fails(self.python, "app.py")
        before = self.objects()
        dropped, deleted, _ = snapshot.Store(self.dir).clean(keep=2, grace=0)
        self.assertEqual(dropped, 6)
        self.assertGreaterEqual(deleted, 6)  # one per forgotten version of app.py
        self.assertEqual(self.objects(), before - deleted)
        self.assertProven(self.prove(), "package lib: 1.0 -> 2.0")
        self.assertIn("proven cause: package lib", self.wy("log").stdout)

    def test_recent_objects_are_left_alone(self):
        self.write("a", "one")
        self.passes("cat", "a")
        store = snapshot.Store(self.dir)
        store.put(b"written by another wy right now", "ab" * 32)
        self.assertEqual(store.clean()[1], 0)
        self.assertTrue(store.has("ab" * 32))
        self.assertIn("Deleted 0 old run(s)", self.wy("clean").stdout)


class EvidenceTest(unittest.TestCase):
    def test_nearest_to_the_error_comes_first(self):
        def change(kind, name, *paths):
            return Change(kind, name, "", 0, "", list(paths))
        output = ("File /v/site-packages/early/x.py\nFile /p/late_one/y.py\n"
                  "TypeError: bad call in helper")
        changes = [change("package", "never"), change("package", "early"),
                   change("package", "late-one", "/v/site-packages/late_one/y.py"),
                   change("file", "/p/help")]  # "help" is not the word "helper"
        self.assertEqual([c.name for c in prove.by_evidence(changes, output)],
                         ["late-one", "early", "never", "/p/help"])


if __name__ == "__main__":
    unittest.main()
