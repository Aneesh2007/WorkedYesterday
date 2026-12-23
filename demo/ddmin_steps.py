"""Watch ddmin think. It uses the real wy/ddmin.py, with no files or sandbox.

usage: python3 demo/ddmin_steps.py [guilty letters] [how many changes]
       python3 demo/ddmin_steps.py BG 8
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from wy.ddmin import ddmin  # noqa: E402

guilty = set((sys.argv[1] if len(sys.argv) > 1 else "BG").upper())
size = int(sys.argv[2]) if len(sys.argv) > 2 else 8
changes = [chr(ord("A") + i) for i in range(min(size, 26))]
if not guilty <= set(changes):
    sys.exit(f"The guilty letters must be among {''.join(changes)}")
tests = 0


def fails(kept):
    """Pretend to run the command: it breaks only if every guilty change is kept."""
    global tests
    tests += 1
    failed = guilty <= set(kept)
    row = " ".join(c if c in kept else "." for c in changes)
    print(f"  test {tests:2}   {row}   {'FAILS  <- keep only these' if failed else 'passes'}")
    return failed


print(f"{len(changes)} changes. Secretly guilty: {' + '.join(sorted(guilty))}. A dot is an undone change.\n")
print("\nanswer:", " + ".join(ddmin(changes, fails)), f"  ({tests} tests)")
