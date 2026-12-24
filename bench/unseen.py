"""Real upgrades that wy was never tuned on, with the answers written down first.

unseen.json holds the cases: a source for each, the packages, a small test, and the
expected answer. It was committed before wy ran on any of them.

usage: python3 bench/unseen.py --download   fetch the packages once (from PyPI)
       python3 bench/unseen.py              run every case, offline
"""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from real import HERE, RealCase, named

WHEELS = os.path.expanduser("~/.cache/wy-fresh")

with open(os.path.join(HERE, "unseen.json"), encoding="utf-8") as f:
    CASES = json.load(f)


def download():
    os.makedirs(WHEELS, exist_ok=True)

    def fetch(requirements):  # the lists are complete, so nothing else is needed
        subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--only-binary=:all:",
                        "--no-deps", "--disable-pip-version-check", "-d", WHEELS,
                        *requirements], check=True)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(fetch, [case[side] for case in CASES for side in ("old", "new")]))


def judge(case):
    """Right means: proven, exactly the expected packages named, and every package
    marked "undoing only this fixes it" really is enough."""
    real = RealCase(case["old"], case["new"], case["test"], WHEELS)
    real.patience = 900
    suspects, report = real.run()
    if suspects is None:
        return "INVALID", False, report
    causes, enough = named(report)
    fixes = [set(fix) for fix in case["fix"]]
    right = ("Proof: undoing only" in report and causes == set(case["cause"])
             and all({name} in fixes for name in enough))
    first = next((line for line in suspects.splitlines() if line.startswith("  1. ")), "")
    guessed = any(f" {name}: " in first for name in case["cause"])
    return ("RIGHT" if right else "WRONG" if "Proof: undoing only" in report
            else "NOT PROVEN"), guessed, report


def main():
    if "--download" in sys.argv:
        return download()
    started = time.time()
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(judge, CASES))
    for case, (result, guessed, report) in zip(CASES, results):
        print(f"\n=== {case['name']}: {result} (first guess {'right' if guessed else 'wrong'})")
        print(f"expected: {' + '.join(case['cause'])}    source: {case['source']}")
        print("\n".join(line for line in report.splitlines() if line.strip()))
    print(f"\n{sum(r[0] == 'RIGHT' for r in results)} of {len(results)} right, first guess "
          f"right in {sum(r[1] for r in results)}, {time.time() - started:.0f}s")


if __name__ == "__main__":
    main()
