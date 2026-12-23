"""Step 3, COMPARE: what differs between the last success and this failure?

We do not simply compare the two traces. A crash at line 2 means the files used
from line 3 on were never opened, and that is a result of the bug, not its
cause. So each input of the good run is checked against the disk as it is now.
"""

import difflib
import os
import re
from dataclasses import dataclass, field

from . import packages, snapshot


@dataclass
class Change:
    kind: str    # package, file, env
    name: str
    what: str    # human-readable description of the change
    score: int   # higher means more suspicious
    why: str     # the reason for that score
    paths: list = field(default_factory=list)
    old_hash: str = None


def compare(store, good, bad):
    changes = _package_changes(good, bad)
    changed_packages = {c.name: c for c in changes}
    edited_packages = {}

    for path, what, old_hash in _file_changes(good, bad):
        entry = {**good["files"].get(path, {}), **bad["files"].get(path, {})}
        package = entry.get("package")
        if package in changed_packages:
            # 300 changed files from one upgrade are one change, not 300.
            changed_packages[package].paths.append(path)
        elif package:
            if package not in edited_packages:
                edited_packages[package] = Change(
                    "package", package, "same version, but its files changed", 75,
                    "installed files were edited by hand or reinstalled")
            edited_packages[package].paths.append(path)
        else:
            if path.startswith(store.root + os.sep) and not packages.SITE_DIR.match(path):
                entry["project"] = True
            # Written by the failing run and not read by it first: a result of
            # the failure, such as pytest's list of failed tests.
            entry["result"] = (old_hash is None and path not in bad["files"]
                               and path in bad.get("written", []))
            changes.append(_file_change(path, what, old_hash, entry))

    changes += edited_packages.values()
    changes += _env_changes(store, good, bad)
    return sorted(changes, key=lambda c: (-c.score, c.kind, c.name))


def _package_changes(good, bad):
    used = {f["package"] for run in (good, bad)
            for f in run["files"].values() if "package" in f}
    changes = []
    for name in sorted(good["packages"].keys() | bad["packages"].keys()):
        old, new = good["packages"].get(name), bad["packages"].get(name)
        if old == new:
            continue
        what = (f"installed {new}" if old is None else
                f"removed (was {old})" if new is None else f"{old} -> {new}")
        if name in used:
            score, jump = _version_jump(old, new)
            changes.append(Change("package", name, what, score,
                                  f"this command loads it ({jump})"))
        else:
            changes.append(Change("package", name, what, 10,
                                  "this command never opened its files"))
    return changes


def _version_jump(old, new):
    """Under semantic versioning, a new first number may break its users."""
    if old is None:
        return 92, "newly installed"
    if new is None:
        return 100, "no longer installed"
    a, b = ([int(n) for n in re.findall(r"\d+", v)[:2]] + [0, 0] for v in (old, new))
    by_date = a[0] >= 1990  # versions like 2024.7 say nothing about breakage
    if a[0] != b[0] and not by_date:
        return 100, "major version change"
    if a[0] == 0 and a[1] != b[1]:
        return 99, "0.x versions may break at any release"
    if a[1] != b[1]:
        return 96, "minor version change"
    return 94, "small version change"


def _file_changes(good, bad):
    for path, old in good["files"].items():
        new = bad["files"].get(path)
        new_hash = new["hash"] if new else snapshot.hash_file(path)
        if new_hash is None:
            yield path, "deleted", old["hash"]
        elif new_hash != old["hash"]:
            yield path, "modified", old["hash"]

    was_missing = set(good["missing"])
    for path in was_missing:
        if os.path.isfile(path):
            yield path, "appeared (the good run looked for it and found nothing)", None

    for path, new in bad["files"].items():
        if path in good["files"] or path in was_missing:
            continue
        # Used only by the failing run. If it is older than the good run it was
        # there all along, for example a source file opened to print a traceback.
        if new["ctime"] > good["finished"]:
            yield path, "new since the last success", None


def _file_change(path, what, old_hash, entry):
    if entry.get("result"):
        score, why = 5, "the failing run created it"
    elif entry.get("self_modified"):
        score, why = 15, "the command rewrites this file itself"
    elif entry.get("program"):
        score, why = 85, "this command runs it as a program"
    elif entry.get("project"):
        score, why = 90, "a project file this command reads"
    else:
        score, why = 50, "a file outside the project that this command reads"
    return Change("file", path, what, score, why, [path], old_hash)


def _env_changes(store, good, bad):
    changes = []
    for name in sorted(good["env"].keys() | bad["env"].keys()):
        old, new = good["env"].get(name), bad["env"].get(name)
        if old == new:
            continue
        what = "added" if old is None else "removed" if new is None else "value changed"
        # getenv() is a memory read, so strace cannot see it. As a substitute,
        # check whether the project's own files mention the variable.
        mention = _mentioned_in(store, name, good, bad)
        if mention:
            score, why = 88, f"mentioned in {os.path.relpath(mention, store.root)}"
        elif name in ("PATH", "PYTHONPATH", "VIRTUAL_ENV", "LD_LIBRARY_PATH"):
            score, why = 60, "it affects which programs or libraries get loaded"
        else:
            score, why = 20, "no project file mentions it"
        changes.append(Change("env", name, what, score, why))
    return changes


def _mentioned_in(store, name, *runs):
    for run in runs:
        for path, entry in sorted(run["files"].items()):
            if entry.get("project"):
                data = store.get(entry["hash"])
                if data and name.encode() in data:
                    return path
    return None


def text_diff(store, change, limit=8):
    """The changed lines of a project file, when both versions are readable text."""
    if not change.old_hash or snapshot.is_secret_file(change.name):
        return []
    old, new = store.get(change.old_hash), snapshot.read_file(change.name)
    if old is None or new is None:
        return []
    try:
        old, new = old.decode().splitlines(), new[0].decode().splitlines()
    except UnicodeDecodeError:
        return []
    lines = [line for line in difflib.unified_diff(old, new, lineterm="", n=0)
             if line[:1] in "+-" and line[:3] not in ("+++", "---")]
    extra = len(lines) - limit
    return lines[:limit] + ([f"... {extra} more changed lines"] if extra > 0 else [])
