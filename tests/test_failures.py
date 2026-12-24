"""Reading a failure: which test failed, with which message."""
import unittest

from harness import ProjectTest
from wy.prove import Outcome


def failures(output):
    return Outcome(False, 1, output).failures


SUMMARY = "=========================== short test summary info ============================\n"


class FailureTest(unittest.TestCase):
    def test_pytest_shows_the_assertion_and_not_the_timing(self):
        output = """\
F                                                                        [100%]
=================================== FAILURES ===================================
__________________________________ test_total __________________________________

    def test_total():
>       assert total([1, 2]) == 4
E       assert 3 == 4
E        +  where 3 = total([1, 2])

test_shop.py:5: AssertionError
""" + SUMMARY + """\
FAILED test_shop.py::test_total - assert 3 == 4
1 failed in 0.51s
"""
        self.assertEqual(failures(output), [("test_shop.py::test_total", "assert 3 == 4")])
        self.assertEqual(Outcome(False, 1, output).error,
                         "assert 3 == 4 (in test_shop.py::test_total)")

    def test_every_failing_test_is_read(self):
        output = SUMMARY + """\
FAILED test_a.py::TestX::test_one[a-1] - KeyError: 'x'
ERROR test_a.py::test_two - RuntimeError: no
ERROR test_b.py
3 failed, 1 passed in 0.10s
"""
        self.assertEqual(failures(output), [("test_a.py::TestX::test_one[a-1]", "KeyError: 'x'"),
                                            ("test_a.py::test_two", "RuntimeError: no"),
                                            ("test_b.py", "")])

    def test_message_cut_off_by_the_line_width(self):
        output = """\
____________________________ ERROR collecting test_b.py ____________________________
E   ModuleNotFoundError: No module named 'something_with_a_long_name'
_______________________________ TestX.test_one _______________________________
E       KeyError: 'inner'
_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _

During handling of the above exception, another exception occurred:

E       ValueError: the outer message is much longer than the space that is left
""" + SUMMARY + """\
ERROR test_b.py
FAILED test_a.py::TestX::test_one - ValueError: the outer mess...
"""
        self.assertEqual(failures(output), [
            ("test_b.py", "ModuleNotFoundError: No module named 'something_with_a_long_name'"),
            ("test_a.py::TestX::test_one",
             "ValueError: the outer message is much longer than the space that is left")])

    def test_other_programs(self):
        self.assertEqual(failures("Traceback:\n  File x\nTypeError: bad\nbye\n"),
                         [("", "TypeError: bad")])
        self.assertEqual(failures("one\ntwo\n\n"), [("", "two")])
        self.assertEqual(failures(""), [("", "")])
        # A log message that looks like pytest's summary, without the summary.
        self.assertEqual(failures("FAILED to connect - giving up\nlast\n"), [("", "last")])


# Stands for pytest, which these tests cannot install. It prints the same summary.
FAKE_PYTEST = """\
import os, random, sys, tests
failed = []
for name in sorted(n for n in dir(tests) if n.startswith("test_")):
    try:
        getattr(tests, name)()
    except Exception as error:
        failed.append(f"FAILED tests.py::{name} - {type(error).__name__}: {error}")
if os.path.exists("style") and open("style").read() == "short":
    failed = [line[:55] + "..." for line in failed]
if failed:
    print("=== short test summary info ===", *failed, sep="\\n")
    print(f"{len(failed)} failed in 0.{random.randrange(10, 99)}s")
sys.exit(bool(failed))
"""


class SeveralFailuresTest(ProjectTest):
    def suite(self, tests):
        self.write("pytest.py", FAKE_PYTEST)
        self.write("tests.py", "def read(name): return open(name).read()\n" + tests)
        for name in ("a", "b", "c"):
            self.write(name, "old")
        self.passes("python3", "-B", "pytest.py")
        for name in ("a", "b", "c"):
            self.write(name, "new")
        self.fails("python3", "-B", "pytest.py")
        return self.prove()

    def test_name_of_a_test_with_a_dash_in_it(self):
        self.assertEqual(failures(SUMMARY + "FAILED t.py::test_p[a - b] - ValueError: no [x] - y"),
                         [("t.py::test_p[a - b]", "ValueError: no [x] - y")])
        self.assertEqual(failures(SUMMARY + "FAILED t.py::test_p[a] - assert [1] == [2]"),
                         [("t.py::test_p[a]", "assert [1] == [2]")])
        self.assertEqual(failures(SUMMARY + "ERROR t.py"), [("t.py", "")])

    def test_two_tests_with_their_own_causes(self):
        report = self.suite("def test_a(): assert read('a') == 'old', 'a changed'\n"
                            "def test_b(): assert read('b') == 'old', 'b changed'\n")
        self.assertProven(report, "file a: modified", "file b: modified")
        for name in "ab":
            self.assertIn(f"leads to: AssertionError: {name} changed (in tests.py::test_{name})",
                          report)

    def test_half_an_upgrade_is_another_failure(self):
        # Undoing only a or only b fails as well, but not in the same way.
        report = self.suite("def test_a():\n"
                            "    assert read('a') == read('b'), 'out of step'\n"
                            "    assert read('a') == 'old', 'new behaviour'\n")
        self.assertProven(report, "file a: modified", "file b: modified")
        self.assertIn("these cause it together", report)
        self.assertIn("leads to: AssertionError: new behaviour (in tests.py::test_a)", report)

    def test_how_a_failure_is_printed_does_not_matter(self):
        # An edit that only shortens messages must not be blamed with the cause.
        for before, after in (("long", "short"), ("short", "long")):
            self.write("style", before)
            tests = "def test_a(): assert read('a') == 'old', 'the value of a has changed'\n"
            if before == "long":
                self.suite(tests)
            for name in "abc":
                self.write(name, "old")
            self.passes("python3", "-B", "pytest.py")
            self.write("style", after)
            self.write("a", "new")
            self.fails("python3", "-B", "pytest.py")
            self.assertProven(self.prove(), "file a: modified")

    def test_a_test_that_fails_only_sometimes_beside_a_real_cause(self):
        report = self.suite("import random\n"
                            "def test_a(): assert read('a') == 'old', 'a changed'\n"
                            "def test_z(): assert read('a') == 'old' or random.random() < .5\n")
        self.assertProven(report, "file a: modified")


if __name__ == "__main__":
    unittest.main()
