"""Real upgrades that broke real projects, diagnosed by wy.

Each case is a small project whose tests pass with the old packages. Then
everything is upgraded at once, as `pip install -U` would do, and wy has to say
which upgrade did it.

usage: python3 bench/real.py --download   fetch the packages once (from PyPI)
       python3 bench/real.py              run every case, offline
"""
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "tests")]
from harness import Project  # noqa: E402

WHEELS = os.path.expanduser("~/.cache/wy-real")
OLD_TOOLS = ["pytest==8.3.3", "packaging==24.1", "pluggy==1.5.0"]
NEW_TOOLS = ["pytest==8.4.1", "packaging==25.0", "pluggy==1.6.0"]

# name: (guilty packages, old versions, new versions, test file)
CASES = {
    "Flask 2 with Werkzeug 3": (
        {"werkzeug"},
        ["flask==2.2.2", "werkzeug==2.2.2", "jinja2==3.1.4", "itsdangerous==2.1.2", "click==8.1.7"],
        ["flask==2.2.2", "werkzeug==3.0.1", "jinja2==3.1.6", "itsdangerous==2.2.0", "click==8.1.8"],
        "from flask import Flask\n"
        "def test_home():\n"
        "    app = Flask('demo')\n"
        "    app.route('/')(lambda: 'hello')\n"
        "    assert app.test_client().get('/').data == b'hello'\n"),
    "Starlette test client with httpx 0.28": (
        {"httpx"},
        ["starlette==0.27.0", "httpx==0.27.2", "anyio==4.4.0", "certifi==2024.7.4", "idna==3.7"],
        ["starlette==0.27.0", "httpx==0.28.1", "anyio==4.8.0", "certifi==2025.1.31", "idna==3.10"],
        "from starlette.applications import Starlette\n"
        "from starlette.responses import PlainTextResponse\n"
        "from starlette.routing import Route\n"
        "from starlette.testclient import TestClient\n"
        "def test_home():\n"
        "    app = Starlette(routes=[Route('/', lambda request: PlainTextResponse('hello'))])\n"
        "    assert TestClient(app).get('/').text == 'hello'\n"),
    "Typer with Click 8.2": (
        {"click"},
        ["typer==0.12.5", "click==8.1.7", "rich==13.8.0", "typing-extensions==4.12.2"],
        ["typer==0.12.5", "click==8.2.0", "rich==14.0.0", "typing-extensions==4.13.2"],
        "import typer\n"
        "from typer.testing import CliRunner\n"
        "app = typer.Typer()\n"
        "@app.command()\n"
        "def hi(name: str): print('hi', name)\n"
        "def test_help():\n"
        "    result = CliRunner().invoke(app, ['--help'])\n"
        "    if result.exception: raise result.exception\n"
        "    assert result.exit_code == 0\n"),
    "Pydantic 1 to 2": (
        {"pydantic"},
        ["pydantic==1.10.21", "typing-extensions==4.12.2", "python-dotenv==1.0.0"],
        ["pydantic==2.10.0", "typing-extensions==4.13.2", "python-dotenv==1.1.0"],
        "from pydantic import BaseModel, validator\n"
        "import dotenv\n"
        "class User(BaseModel):\n"
        "    age: int\n"
        "    nick: str = None\n"
        "def test_user():\n"
        "    assert User(age='7', nick=None).dict() == {'age': 7, 'nick': None}\n"),
    "urllib3 1 to 2": (
        {"urllib3"},
        ["urllib3==1.26.18", "certifi==2024.7.4", "idna==3.7"],
        ["urllib3==2.2.1", "certifi==2025.1.31", "idna==3.10"],
        "import certifi, idna\n"
        "from urllib3.util.retry import Retry\n"
        "def test_retry():\n"
        "    assert Retry(total=3, method_whitelist=['GET']).total == 3\n"),
}

# New packages that the guilty one brings along. They are part of the cause too.
HELPERS = {"pydantic-core", "annotated-types"}


def download():
    os.makedirs(WHEELS, exist_ok=True)

    def fetch(requirements):
        subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--only-binary=:all:",
                        "--disable-pip-version-check", "-d", WHEELS, *requirements], check=True)
    sets = [reqs for _, old, new, _ in CASES.values() for reqs in (old + OLD_TOOLS, new + NEW_TOOLS)]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(fetch, sets))


class RealCase(Project):
    """Pass with the old packages, upgrade everything, fail, and ask wy why."""

    def __init__(self, old, new, test, wheels=WHEELS):
        self.old, self.new, self.test, self.wheels = old, new, test, wheels
        self.create()

    def pip(self, requirements):
        subprocess.run([self.python, "-m", "pip", "install", "-q", "--no-index",
                        "--disable-pip-version-check", "--find-links", self.wheels,
                        *requirements], check=True, capture_output=True, text=True)

    def run(self):
        """Returns (first list of suspects, proof), or (None, what went wrong)."""
        try:
            subprocess.run([sys.executable, "-m", "venv", f"{self.dir}/venv"], check=True)
            self.python = f"{self.dir}/venv/bin/python"
            self.pip(self.old)
            self.write("test_app.py", self.test)
            self.write("pytest.ini", "[pytest]\naddopts = -q\n")
            command = ("run", self.python, "-m", "pytest", "test_app.py")
            first = self.wy(*command)
            assert first.returncode == 0, first.stdout + first.stderr
            self.pip(self.new)
            self.write("pytest.ini", "[pytest]\naddopts = -q --tb=short\n")
            suspects = self.wy(*command)
            assert suspects.returncode != 0, suspects.stdout
            return suspects.stderr, self.wy("prove").stderr
        except subprocess.CalledProcessError as error:
            return None, f"could not set up: {error.stderr}"
        except AssertionError as error:
            return None, f"the case itself is wrong:\n{error}"
        finally:
            shutil.rmtree(self.dir)


def named(report):
    """(everything named as a cause, those marked as enough to undo)."""
    line = r"^ {7}(?:package|file|folder|env) (\S+?):.*"
    return (set(re.findall(line, report, re.M)),
            set(re.findall(line + "<- undoing only this", report, re.M)))


def judge(name):
    guilty, old, new, test = CASES[name]
    suspects, report = RealCase(old + OLD_TOOLS, new + NEW_TOOLS, test).run()
    causes, enough = named(report)
    # What to undo: the marked lines, or everything named if none is marked.
    exact = ("Proof: undoing only" in report and causes - HELPERS == guilty
             and (enough or causes) == guilty)
    return exact, suspects, report


def main():
    if "--download" in sys.argv:
        return download()
    verbose = "-v" in sys.argv
    started = time.time()
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(judge, CASES))
    for name, (exact, suspects, report) in zip(CASES, results):
        print(f"\n=== {name}: {'PROVEN EXACTLY' if exact else 'MISSED'}")
        if verbose or not exact:
            print(suspects)
        print("\n".join(line for line in report.splitlines() if line.strip()))
    print(f"\n{sum(r[0] for r in results)} of {len(results)} proven exactly "
          f"in {time.time() - started:.0f}s")


if __name__ == "__main__":
    main()
