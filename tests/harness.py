"""A throwaway project with its own virtual environment, driven through bin/wy."""
import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Use a throwaway encryption key, never the one in the real home folder.
DATA = tempfile.mkdtemp(prefix="wy-data-")
atexit.register(shutil.rmtree, DATA, ignore_errors=True)
os.environ["XDG_DATA_HOME"] = DATA


class Project:
    patience = 60  # seconds that one wy command may take

    def create(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="wy-test-"))
        self.env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
                    "XDG_DATA_HOME": DATA}

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def make_venv(self):
        subprocess.run([sys.executable, "-m", "venv", "--without-pip",
                        os.path.join(self.dir, "venv")], check=True)
        self.python = os.path.join(self.dir, "venv/bin/python")
        lib = os.path.join(self.dir, "venv/lib")
        self.site = os.path.join(lib, os.listdir(lib)[0], "site-packages")

    def install(self, name, version, source):
        """Same effect as pip: remove the old version, unzip the new wheel."""
        for entry in os.listdir(self.site):
            if entry == name or entry.startswith(name + "-"):
                shutil.rmtree(os.path.join(self.site, entry))
        subprocess.run([sys.executable, os.path.join(ROOT, "demo/make_wheel.py"),
                        self.dir, name, version, source], check=True)
        wheel = os.path.join(self.dir, f"{name}-{version}-py3-none-any.whl")
        with zipfile.ZipFile(wheel) as z:
            z.extractall(self.site)

    def wy(self, *args, **env):
        return subprocess.run([sys.executable, os.path.join(ROOT, "bin/wy"), *args],
                              cwd=self.dir, env={**self.env, **env}, text=True,
                              capture_output=True, timeout=self.patience)


class ProjectTest(Project, unittest.TestCase):
    def setUp(self):
        self.create()
        self.addCleanup(shutil.rmtree, self.dir)

    def passes(self, *cmd, **env):
        result = self.wy("run", *cmd, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def fails(self, *cmd, **env):
        result = self.wy("run", *cmd, **env)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        return result.stderr

    def prove(self, *args, **env):
        return self.wy("prove", *args, **env).stderr

    def assertProven(self, report, *expected):
        """Exactly these changes, no more, are named as the proven cause."""
        self.assertIn("Proof: undoing only", report)
        named = [line.strip() for line in report.splitlines()
                 if line.startswith("       ") and line[7:8] != " "]
        self.assertEqual(len(named), len(expected), report)
        for text in expected:
            self.assertTrue(any(text in line for line in named), report)

    def assertTopSuspect(self, report, expected):
        top = [line for line in report.splitlines() if line.startswith("  1. ")]
        self.assertTrue(top and expected in top[0], report)
