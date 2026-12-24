"""Step 3, COMPARE: what differs between the last success and this failure?

We do not simply compare the two traces. A crash at line 2 means the files used
from line 3 on were never opened, and that is a result of the bug, not its
cause. So each input of the good run is checked against the disk as it is now.
"""

import os
import re
from dataclasses import dataclass, field

from . import packages, redact, snapshot


@dataclass
class Change:
    kind: str    # package, file, env
    name: str
    what: str    # human-readable description of the change
    score: int   # higher means more suspicious
    why: str     # the reason for that score
    paths: list = field(default_factory=list)
    old_hash: str = None
    old: list = None   # what to put back when there are no old contents (see sandbox.run)
    entry: dict = None  # what we know about the old file, if we have its contents
    stuck: str = None  # why it cannot be undone, if we know already


def compare(store, good, bad):
    changes = _package_changes(good, bad)
    changed_packages = {c.name: c for c in changes}
    edited_packages = {}

    for path, what, old, stuck in _file_changes(good, bad):
        entry = {**(old or {}), **bad["files"].get(path, {})}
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
            entry["result"] = (old is None and path not in bad["files"]
                               and path in bad.get("written", []))
            change = _file_change(path, what, old and old["hash"], entry)
            change.entry, change.stuck = old, stuck
            changes.append(change)

    changes += _noticed_changes(store, good, bad, changes)
    changes += edited_packages.values()
    changes += _env_changes(store, good, bad)
    return sorted(changes, key=lambda c: (-c.score, c.kind, c.name))


def _package_changes(good, bad):
    used = {f["package"] for run in (good, bad)
            for f in run["files"].values() if "package" in f}
    changes = []
    for name in sorted(good["packages"].keys() | bad["packages"].keys()):
        old, new = good["packages"].get(name), bad["packages"].get(name)
        if old == new or _only_found_elsewhere(name, good, bad):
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


def _only_found_elsewhere(name, good, bad):
    """Was nothing installed or removed, and does Python just look in other folders now?"""
    before, now = (run.get("package_homes", {}).get(name) for run in (good, bad))
    if not now or before == now:
        return False
    if before and packages.scan([os.path.dirname(before)])[0].get(name) != good["packages"][name]:
        return False
    return max(os.stat(path).st_ctime for path in (now, os.path.join(now, "METADATA"))
               ) <= good["finished"]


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
    """Yield (path, what happened, the old file, why it can't be undone)."""
    for path, old in good["files"].items():
        if "real" in old and _link_moved(good, path):
            # The link is a change by itself. What about the file that it led to?
            path = old["real"]
            if path in good["files"]:
                continue
        new = bad["files"].get(path)
        new_hash = new["hash"] if new else snapshot.hash_file(path)
        lost = _lost_access(old.get("access", ""), path, "x" if old.get("program") else "")
        if new_hash is None and _is_gone(path):
            yield path, "deleted", old, None
        elif new_hash is None:
            # Something is there. If its folder is closed, that is the change.
            if os.access(os.path.dirname(path), os.X_OK):
                yield path, "can no longer be read", old, None
        elif new_hash != old["hash"]:
            yield path, "modified" + (f", {lost}" if lost else ""), old, None
        elif lost:
            yield path, lost, old, None

    was_missing = set(good["missing"])
    for path in was_missing:
        if os.path.isfile(path) or (os.path.isdir(path) and not packages.SITE_DIR.match(path)
                                    and not snapshot.NOISY_NAME.fullmatch(os.path.basename(path))):
            yield path, "appeared (the good run looked for it and found nothing)", None, None

    for path, new in bad["files"].items():
        if path in good["files"] or path in was_missing:
            continue
        # Used only by the failing run. If it is older than the good run it was
        # there all along, for example a source file opened to print a traceback.
        if new["ctime"] <= good["finished"]:
            continue
        if "package" in new or _was_absent(good, path):
            yield path, "new since the last success", None, None
        else:
            # Deleting it would not bring back the past, if it was there already.
            yield (path, "changed or added since the last success, which did not read it",
                   None, "wy never saw its old contents, or that there were none")


def _was_absent(good, path):
    """Do we know that the good run could not have found this path?"""
    seen = {**good.get("beside", {}), **good.get("listed", {})}
    if path in good.get("places", {}):
        return False
    for folder in snapshot.parents(path):
        name = os.path.basename(path)
        if folder in seen:
            return name not in seen[folder] and not snapshot.NOISY_NAME.fullmatch(name)
        path = folder
    return False


def _link_moved(good, path):
    """Does a symbolic link on the way to this path lead somewhere else than before?"""
    places = good.get("places", {})
    return any(places[p][0].startswith("-> ") and snapshot.kind_of(p) != places[p][0]
               for p in (path, *snapshot.parents(path)) if p in places)


def _is_gone(path):
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass  # there, or hidden behind a folder that we may not enter
    return False


def _lost_access(old, path, needed):
    """What the good run could do with a path, and may have needed, but we can't."""
    now = snapshot.access_to(path)
    lost = [verb for letter, verb in (("r", "read"), ("w", "written"), ("x", "run"))
            if letter in needed and letter in old and letter not in now]
    return f"can no longer be {' or '.join(lost)} (permissions changed)" if lost else ""


def _noticed_changes(store, good, bad, known):
    """Changes to things the good run did not read, but may have noticed.

    `ls` reads the names in a folder, not the files. A test such as `[ -x tool ]`
    asks only whether a file is there and may be used.
    """
    places, listed = good.get("places", {}), good.get("listed", {})
    changes, handled = [], {path for change in known for path in change.paths}

    def inside(path, folders):
        return path in folders or any(folder in folders for folder in snapshot.parents(path))

    def add(path, what, score, why, old=None, stuck=None):
        kind = "folder" if "folder" in (snapshot.kind_of(path), (old or [""])[0]) else "file"
        changes.append(Change(kind, path, what, score, why, [path], old=old, stuck=stuck))
        handled.add(path)

    # Added to a folder that the command lists. Leave out what the command itself
    # creates. What an earlier failure left behind could matter, but is unlikely to.
    made, leftovers = set(bad.get("written", [])), None
    for folder, before in listed.items():
        for name in sorted((snapshot.names_in(folder) or {}).keys() - before.keys()):
            path = os.path.join(folder, name)
            if path in handled or inside(path, made):
                continue
            if leftovers is None:
                leftovers = {path for run in store.runs() for path in run.get("written", [])
                             if run["argv"] == bad["argv"] and run["cwd"] == bad["cwd"]}
            if inside(path, leftovers):
                add(path, "added", 5, "an earlier run of this command created it")
            else:
                add(path, "added", 50, "the command lists the folder it was added to")
    # A new folder is one change, not one for each file in it.
    added = {change.name: change for change in changes if change.kind == "folder"}
    for change in [c for c in known if c.kind == "file" and c.old_hash is None]:
        for folder in snapshot.parents(change.name):
            if folder in added:
                added[folder].paths.append(change.name)
                added[folder].score = max(added[folder].score, change.score)
                known.remove(change)
                break

    # Gone from such a folder, or from a place where the command looked.
    own = set(good.get("written", []))
    before = {os.path.join(folder, name): [kind, 0o755 if kind == "folder" else 0o644, ""]
              for folder, names in listed.items() for name, kind in names.items()}
    before.update(places)
    gone = {path for path in before if _is_gone(path)} | {
        path for path in handled if _is_gone(path)}
    crowded = {folder for path in gone for folder in snapshot.parents(path)}
    for path, (kind, mode, access) in sorted(before.items()):
        if (path in handled and not kind.startswith("-> ")) or path in crowded or (
                path in gone and inside(path, own)):
            continue
        old = ["link", kind[3:]] if kind.startswith("-> ") else [kind, mode]
        if path in gone:
            add(path, "deleted", 60, "the command looked for it, or listed its folder", old)
            continue
        now = snapshot.kind_of(path)
        if now is None or now != kind:
            if now is not None:
                link = kind.startswith("-> ")
                add(path, f"was {_describe(kind)}, now {_describe(now)}", 70 if link else 30,
                    "the command looked at it", old,
                    None if link else "wy did not save everything that was in it")
            continue
        if kind.startswith("-> "):
            continue  # its target has an entry of its own
        writes = path in own or any(os.path.dirname(p) == path for p in own)
        lost = _lost_access(access, path, "rwx" if writes else "rx")
        if lost:
            if kind == "folder":
                lost = lost.replace("run", "entered")
            add(path, lost, 90, "the command uses it", ["mode", mode])
    return changes


def _describe(kind):
    return f"a link to {kind[3:]}" if kind.startswith("-> ") else f"a {kind}"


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
    return Change("folder" if os.path.isdir(path) else "file", path, what, score, why,
                  [path], old_hash)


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


def both_versions(store, change):
    """The text of a changed file before and now, or None if we cannot read it."""
    if change.kind != "file" or not change.old_hash or change.stuck:
        return None
    old, new = store.get(change.old_hash), snapshot.read_file(change.name)
    if old is None or new is None:
        return None
    try:
        return old.decode(), new[0].decode()
    except UnicodeDecodeError:
        return None


def text_diff(store, change):
    texts = both_versions(store, change)
    return redact.diff(change.name, *texts) if texts else []
