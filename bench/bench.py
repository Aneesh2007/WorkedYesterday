"""Break 50 small projects on purpose and see how often wy finds out why.

Every project gets one known cause, hidden among 3 to 40 harmless changes. The
harmless ones are files, packages and variables the program really uses, so they
cannot be dismissed as "never opened". The seed is fixed: every run is the same.

usage: python3 bench/bench.py [--workers N]
"""
import collections
import os
import random
import re
import shutil
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "tests")]
from harness import Project  # noqa: E402

KINDS = {"package upgrade": 10, "config edit": 10, "environment variable": 8,
         "new file hides a module": 6, "two packages out of step": 6,
         "config and variable together": 5, "two separate causes": 5}


class Case(Project):
    def __init__(self, number, kind):
        self.rng = random.Random(number)
        self.kind = kind
        self.create()
        self.make_venv()
        self.vars = {}
        self.code = ["import os, sys"]
        self.later = []      # functions that make the changes
        self.guilty = set()
        # Random names, so that sorting by name cannot favour the cause.
        self.names = [f"{a}{b}" for a in "bdfgkmpt" for b in ("alo", "eri", "oni", "uxa",
                      "ito", "ema", "osk", "yra")]
        self.rng.shuffle(self.names)

    def package(self, old, new, use=""):
        name = self.names.pop()
        self.install(name, "1.0", old)
        self.code.append(f"import {name}" + (f"\n{use.format(name)}" if use else ""))
        self.later.append(lambda: self.install(name, "1.1", new))
        return name

    def config(self, old="mode=1", new="mode=2"):
        name = self.names.pop() + ".conf"
        self.write(name, old + "\n")
        self.code.append(f"{name[:-5]} = open('{name}').read().strip()")
        self.later.append(lambda: self.write(name, new + "\n"))
        return name

    def variable(self):
        name = self.names.pop().upper()
        self.vars[name] = "1"
        self.code.append(f"{name} = os.environ.get('{name}')")
        self.later.append(lambda: self.vars.update({name: "2"}))
        return name

    def build(self):
        def harmless(count):
            for _ in range(count):
                self.rng.choice([lambda: self.package("X = 1\n", "X = 2\n"),
                                 self.config, self.variable])()

        total = self.rng.randint(3, 40)
        before = self.rng.randint(0, total)
        harmless(before)
        check = []
        if self.kind == "package upgrade":
            name = self.package("def go(a, b): pass\n", "def go(a): pass\n")
            check, self.guilty = [f"{name}.go(1, 2)"], {name}
        elif self.kind == "config edit":
            name = self.config()
            check, self.guilty = [f"assert {name[:-5]} == 'mode=1'"], {name}
        elif self.kind == "environment variable":
            name = self.variable()
            check, self.guilty = [f"assert {name} == '1'"], {name}
        elif self.kind == "new file hides a module":
            check, self.guilty = ["import fractions", "fractions.Fraction(1, 2)"], {"fractions.py"}
            self.later.append(lambda: self.write("fractions.py", "# notes\n"))
        elif self.kind == "two packages out of step":
            core = self.package("API = 1\n", "API = 2\n")
            text = "import {c}\nif {c}.API != {n}: raise ImportError('needs {c} {n}')\nSTYLE = {n}\n"
            front = self.package(text.format(c=core, n=1), text.format(c=core, n=2))
            check, self.guilty = [f"assert {front}.STYLE == 1"], {core, front}
        elif self.kind == "config and variable together":
            conf, var = self.config(), self.variable()
            check = [f"assert not ({conf[:-5]} == 'mode=2' and {var} == '2')"]
            self.guilty = {conf, var}
        elif self.kind == "two separate causes":
            conf = self.config()
            pack = self.package("def go(a, b): pass\n", "def go(a): pass\n")
            check = [f"{pack}.go(1, 2)", f"assert {conf[:-5]} == 'mode=1'"]
            self.guilty = {conf, pack}
        harmless(total - before)
        self.write("app.py", "\n".join(self.code + check) + "\n")

    def run(self):
        try:
            self.build()
            command = ("run", self.python, "app.py")
            first = self.wy(*command, **self.vars)
            assert first.returncode == 0, first.stderr
            self.rng.shuffle(self.later)
            for change in self.later:
                change()
            suspects = self.wy(*command, **self.vars)
            assert suspects.returncode != 0, suspects.stdout
            top = re.search(r"^  1\. \w+ (\S+?):", suspects.stderr, re.M)
            report = self.wy("prove", **self.vars).stderr
            named = set(re.findall(r"^ {7}(?:package|file|env) (\S+?):", report, re.M))
            stats = re.search(r"(\d+) test runs in ([\d.]+)s, (\d+) change", report)
            counts = stats.groups() if stats else (0, 0, 0)  # wy crashed: a miss
            return dict(kind=self.kind, guessed=bool(top) and top.group(1) in self.guilty,
                        proven="Proof: undoing only" in report and named == self.guilty,
                        runs=int(counts[0]), seconds=float(counts[1]), changes=int(counts[2]),
                        report=report, guilty=self.guilty)
        finally:
            shutil.rmtree(self.dir)


def main():
    workers = int(sys.argv[sys.argv.index("--workers") + 1]) if "--workers" in sys.argv else 6
    kinds = [kind for kind, count in KINDS.items() for _ in range(count)]
    started = time.time()
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(lambda c: Case(*c).run(), enumerate(kinds)))
    groups = collections.defaultdict(list)
    for result in results:
        groups[result["kind"]].append(result)

    def row(name, rows):
        mid = [statistics.median(r[k] for r in rows) for k in ("changes", "runs", "seconds")]
        print(f"| {name} | {len(rows)} | {sum(r['guessed'] for r in rows)} "
              f"| {sum(r['proven'] for r in rows)} | {mid[0]:g} | {mid[1]:g} | {mid[2]:.1f} |")

    print("| Cause | Projects | Top guess right | Proven exactly "
          "| Changes (median) | Test runs (median) | Seconds (median) |")
    print("|---|---|---|---|---|---|---|")
    for kind, rows in groups.items():
        row(kind, rows)
    row("**All**", results)
    print(f"\nmost test runs: {max(r['runs'] for r in results)}, "
          f"slowest: {max(r['seconds'] for r in results):.1f}s, "
          f"{workers} projects at a time, {time.time() - started:.0f}s in total")
    for r in results:
        if not r["proven"]:
            print(f"\nMISSED {r['kind']}, expected {sorted(r['guilty'])}\n{r['report']}")


if __name__ == "__main__":
    main()
