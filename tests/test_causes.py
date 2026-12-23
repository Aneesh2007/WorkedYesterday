"""Break a real project in one way at a time; wy must rank that cause first."""
import os
import unittest

from harness import ProjectTest


class CauseTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.make_venv()

    def test_package_upgrade(self):
        self.install("pricelib", "1.0", "def total(x): return sum(x)\n")
        self.install("unused", "1.0", "")
        self.write("app.py", "import pricelib\nprint(pricelib.total([1, 2]))\n")
        self.passes(self.python, "app.py")
        self.install("pricelib", "2.0", "def total_price(x): return sum(x)\n")
        self.install("unused", "1.1", "")
        report = self.fails(self.python, "app.py")
        self.assertTopSuspect(report, "package pricelib: 1.0 -> 2.0")
        self.assertIn("Probably unrelated: unused", report)

    def test_major_upgrade_outranks_a_small_one(self):
        self.install("aaa", "1.0.0", "")
        self.install("dated", "2024.1", "")
        self.install("zzz", "1.9", "OK = 1\n")
        self.write("app.py", "import aaa, dated, zzz\nzzz.OK\n")
        self.passes(self.python, "app.py")
        self.install("aaa", "1.0.1", "")
        self.install("dated", "2025.1", "")
        self.install("zzz", "2.0", "")
        self.assertTopSuspect(self.fails(self.python, "app.py"), "package zzz: 1.9 -> 2.0")

    def test_package_removed(self):
        self.install("pricelib", "1.0", "")
        self.write("app.py", "import pricelib\n")
        self.passes(self.python, "app.py")
        import shutil
        shutil.rmtree(os.path.join(self.site, "pricelib"))
        shutil.rmtree(os.path.join(self.site, "pricelib-1.0.dist-info"))
        self.assertTopSuspect(self.fails(self.python, "app.py"), "removed (was 1.0)")

    def test_edited_module_that_was_loaded_from_cache(self):
        self.write("helper.py", "LIMIT = 5\n")
        self.write("app.py", "import helper\nassert helper.LIMIT == 5\n")
        self.passes(self.python, "app.py")
        self.passes(self.python, "app.py")  # this run reads only the .pyc
        self.write("helper.py", "LIMIT = 500\n")
        report = self.fails(self.python, "app.py")
        self.assertTopSuspect(report, "file helper.py: modified")
        self.assertIn("+LIMIT = 500", report)

    def test_new_file_shadows_the_standard_library(self):
        self.write("app.py", "import random\nrandom.randint(1, 2)\n")
        self.passes(self.python, "app.py")
        self.write("random.py", "")
        self.assertTopSuspect(self.fails(self.python, "app.py"), "file random.py: new")


if __name__ == "__main__":
    unittest.main()
