"""Step 4, PROVE: find the cause by experiment.

Each experiment keeps some of the changes, undoes the others in a sandbox, and
reruns the command. ddmin decides which experiments to do.
"""

import os
import re
from dataclasses import dataclass, field

from . import compare, redact, sandbox, snapshot
from .ddmin import ddmin

ERROR_LINE = re.compile(
    r"^(?:E\s+)?((?:\w+\.)*\w*(?:Error|Exception|Exit|Interrupt)\b.*)$")
# The parts of pytest's output that say which test failed, and why.
PYTEST_SUMMARY = re.compile(r"^=+ short test summary info =+$")
PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR) (.+?)(?: - (.*))?$")
PYTEST_SECTION = re.compile(r"^_+ (.*[^_ ].*) _+$")


class ProveError(Exception):
    pass


@dataclass
class Outcome:
    passed: bool
    exit_code: int
    output: str = ""

    def __post_init__(self):
        self.failures = [] if self.passed else read_failures(self.output)

    @property
    def error(self):
        return in_words(*self.failures[0]) if self.failures else ""


@dataclass
class Cause:
    changes: list
    error: str      # the failure they lead to
    fails: object   # does this failure appear with only these changes kept?
    fixes: list = field(default_factory=list)  # changes that are enough to undo alone


@dataclass
class Verdict:
    status: str     # proven, passes, flaky, unrestorable
    causes: list = field(default_factory=list)
    skipped: list = field(default_factory=list)   # (change, reason it can't be undone)
    outcome: Outcome = None
    experiments: int = 0


def read_failures(output):
    """What went wrong: a list of (test, message). Only pytest names its tests."""
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", line).rstrip() for line in output.splitlines()]
    starts = [i for i, line in enumerate(lines) if PYTEST_SUMMARY.match(line)]
    if starts:
        messages, section = {}, None   # section title: its error messages
        for line in lines[:starts[-1]]:
            if title := PYTEST_SECTION.match(line):
                section = messages.setdefault(title.group(1), [])
            elif section is not None and re.match(r"E\s+\S", line):
                section.append(line[1:].strip())
        found = []
        for match in filter(None, map(PYTEST_FAILED.match, lines[starts[-1]:])):
            test, short = match.groups("")
            # The summary cuts long messages off, so look up the whole line.
            name = test.split("::", 1)[-1].replace("::", ".")
            full = [message for title, lines_ in messages.items()
                    if title == name or title.endswith(" " + name) for message in lines_]
            start = re.sub(r"\.\.\.$", "", short)
            found.append((test, next((m for m in full if m.startswith(start)), short)))
        if found:
            return found
    errors = [m.group(1) for m in map(ERROR_LINE.match, lines) if m]
    return [("", errors[-1] if errors else next(filter(None, map(str.strip, lines[::-1])), ""))]


def in_words(test, message):
    return f"{message or 'it fails'} (in {test})" if test else message


def without_numbers(message):
    """Numbers and addresses vary between identical failures."""
    return re.sub(r"\d+", "#", re.sub(r"0x[0-9a-fA-F]+", "#", message))


def same_message(one, other):
    """The same test with the same message, even if one of them was printed shorter."""
    (test_a, a), (test_b, b) = one, other
    a, b = (without_numbers(re.sub(r"\.\.\.$", "", message)) for message in (a, b))
    if test_a and test_b:
        return test_a == test_b and (a.startswith(b) or b.startswith(a))
    return a == b


def same_test(one, other):
    return one[0] == other[0]


def same_exit_code(one, other):
    return True  # we only compare failures with equal exit codes


def by_evidence(changes, output):
    """Put changes the error output mentions first, nearest to the end first.

    The end of a traceback is where things went wrong. This only decides what
    to test first, so a misleading message costs time but not correctness.
    """
    lines = output.splitlines()[::-1]

    def distance(change):
        names = {os.path.basename(change.name)}
        if change.kind == "package":
            # Installed as typing-extensions, but imported as typing_extensions.
            names |= {re.split(r"[/.]", path.split("-packages/", 1)[1])[0]
                      for path in change.paths if "-packages/" in path}
        words = re.compile(r"(?<![\w-])(?:" + "|".join(map(re.escape, names)) + r")(?![\w-])")
        return next((i for i, line in enumerate(lines) if words.search(line)), len(lines))

    return sorted(changes, key=distance)  # ties keep their earlier ranking


def undo(store, change, good, bad):
    """How to undo a change: (file edits, environment edits), or a reason why not."""
    if change.kind == "env":
        old = good["env"].get(change.name)
        if old is None:
            return {}, {change.name: None}
        value = store.get(old)
        if value is None:
            return "its old value was not saved"
        return {}, {change.name: os.fsdecode(value)}

    if change.kind == "package":
        old = store.get_tree(good["trees"].get(change.name)) if "trees" in good else None
        new = store.get_tree(bad["trees"].get(change.name)) or {}
        if change.name not in good["packages"]:
            old = {}
        if old is None:
            return "the good run did not load it, so its old files were not saved"
        edits = {path: None for path in new if path not in old}
        for path, (digest, executable) in old.items():
            if new.get(path) != [digest, executable]:
                if not store.has(digest):
                    return "its old files were not saved"
                edits[path] = ["file", 0o755 if executable else 0o644,
                               store.object_path(digest), digest]
        return edits, {}

    if change.stuck:
        return change.stuck
    if change.old_hash is None:
        return {change.name: change.old}, {}
    if not store.has(change.old_hash):
        if redact.is_secret_file(change.name):
            return "it looks like a personal key, so wy never copied it"
        return "its old contents were not saved (a system file, or too large)"
    old = change.entry
    # Write to the file itself. Replacing a link by a file would be another change.
    return {old.get("real", change.name): [
        "file", old.get("mode", 0o644), store.object_path(change.old_hash),
        change.old_hash, old.get("mtime")]}, {}


def failing_env(store, bad):
    """The environment of the failed run, even if this shell's is different."""
    env = {k: v for k, v in os.environ.items() if k in snapshot.NOISY_ENV}
    for name, wanted in bad["env"].items():
        current = os.environ.get(name)
        if current is not None and store.fingerprint(current) == wanted:
            env[name] = current
            continue
        value = store.get(wanted)
        if value is None:
            raise ProveError(f"{name} is not set as it was in the failed run, and its value "
                             "was not saved.\n     Set it again and retry.")
        env[name] = os.fsdecode(value)
    if "PWD" in env:
        env["PWD"] = bad["cwd"]  # wy prove may have been started in another folder
    return env


def existing(folder):
    while not os.path.isdir(folder):
        folder = os.path.dirname(folder)
    return folder


class Lab:
    """Runs experiments, and never runs the same one twice."""

    def __init__(self, store, good, bad, network=False, notify=lambda text: None):
        self.bad, self.network, self.notify = bad, network, notify
        self.key = store.box.master
        self.env = failing_env(store, bad)
        self.changes, self.undos, self.skipped = [], {}, []
        for change in compare.compare(store, good, bad):
            plan = undo(store, change, good, bad)
            if isinstance(plan, str):
                self.skipped.append((change, plan))
            else:
                self.changes.append(change)
                self.undos[id(change)] = plan
        self.secrets = self._secrets(store, good, bad)
        touched = {os.path.dirname(p) for edits, _ in self.undos.values() for p in edits}
        self.writable = [store.root, bad["cwd"], os.path.expanduser("~"),
                         "/tmp", "/var/tmp", *map(existing, touched)]
        self.timeout = max(20, 10 * bad["duration"], 10 * good["duration"])
        # Emptying one of these must not remove it: it was there before.
        self.keep = list(good.get("places", {}))
        self.seen, self.count = {}, 0

    def _secrets(self, store, good, bad):
        """Every secret we know of, so that no error message can repeat one."""
        found = redact.arguments(bad["argv"])
        for run in (good, bad):
            for name, digest in run["env"].items():
                value = os.fsdecode(store.get(digest) or b"")
                if (redact.SECRET_WORD.search(name) and len(value) >= 4
                        and not redact.HARMLESS_VARIABLE.fullmatch(name)):
                    found.add(value)
            for path, entry in run["files"].items():
                if "package" not in entry and not path.startswith(snapshot.SYSTEM_ROOTS):
                    text = (store.get(entry["hash"]) or b"").decode("utf-8", "replace")
                    if text and redact.holds_secrets(path, text):
                        found |= redact.secret_values(path, text)
        return found

    def run(self, kept, repeat=False):
        """Rerun the command with only the `kept` changes in place."""
        key = frozenset(map(id, kept))
        if key in self.seen and not repeat:
            return self.seen[key]
        edits, env = {}, dict(self.env)
        for change in self.changes:
            if id(change) not in key:
                files, variables = self.undos[id(change)]
                for path, edit in files.items():
                    # Two packages can own one file. Then putting it back wins.
                    if edit is not None or path not in edits:
                        edits[path] = edit
                env.update(variables)
        env = {name: value for name, value in env.items() if value is not None}
        result = sandbox.run(self.bad["argv"], self.bad["cwd"], env, edits,
                             self.keep, self.writable, self.network, self.timeout, self.key)
        self.count += 1
        if result.exit_code is None:
            outcome = Outcome(False, -1, f"no result after {self.timeout:.0f} seconds")
        else:
            code = result.exit_code
            outcome = Outcome(code == 0, code, result.output)
        self.notify(f"test {self.count}: {len(kept)} of {len(self.changes)} changes kept: "
                    + ("passes" if outcome.passed else "fails"))
        self.seen[key] = outcome
        return outcome


def prove(lab):
    def verdict(status, causes=(), outcome=None):
        return Verdict(status, list(causes), lab.skipped, outcome, lab.count)

    # First check that the experiment itself can be trusted. Undoing nothing
    # must fail, undoing everything must pass, and both must do so twice.
    failing = [lab.run(lab.changes, repeat=True) for _ in range(2)]
    if all(o.passed for o in failing):
        return verdict("passes")
    if any(o.passed for o in failing):
        return verdict("flaky")
    passing = [lab.run([], repeat=True) for _ in range(2)]
    if not any(o.passed for o in passing):
        return verdict("unrestorable", outcome=passing[-1])
    if not all(o.passed for o in passing):
        return verdict("flaky")

    # How can we recognise a failure? Use the strictest way in which two identical
    # runs agree: test and message, or only the test, or only the exit code.
    def shows(outcome, failure):
        return any(same(failure, other) for other in outcome.failures)

    for same in (same_message, same_test, same_exit_code):
        if any(shows(failing[1], failure) for failure in failing[0].failures):
            break

    causes, remaining = [], by_evidence(lab.changes, failing[0].output)
    repeated = failing[0]
    while True:
        target = lab.run(remaining)
        if target.passed:
            break
        # Several tests may fail for different reasons. Chase one failure; the
        # others get their turn when this one is fixed. Skip those that come and go.
        repeated = repeated or lab.run(remaining, repeat=True)
        chosen = next((f for f in target.failures if shows(repeated, f)), None)
        if chosen is None:
            return verdict("flaky")
        repeated = None

        # A combination can fail in a new way, such as a half-finished upgrade.
        # That says nothing about our failure, so it does not count.
        def fails(kept, repeat=False, code=target.exit_code, chosen=chosen):
            result = lab.run(kept, repeat)
            return result.exit_code == code and shows(result, chosen)

        # Try the top-ranked suspect alone first. Usually it is the cause.
        guess = remaining[:1]
        cause = guess if fails(guess) else ddmin(remaining, fails)
        # Undo this cause for good. If it still fails, there is another one.
        before, remaining = remaining, [c for c in remaining if c not in cause]
        after = lab.run(remaining)

        # Several changes may be needed to cause a failure while undoing one is
        # enough to fix it: a new pydantic needs a new pydantic-core, but putting
        # the old pydantic back is a complete repair.
        def repairs(change):
            result = lab.run([c for c in before if c is not change])
            if after.passed or result.passed:
                return result.passed
            return (result.exit_code == after.exit_code and not shows(result, chosen)
                    and all(shows(after, failure) for failure in result.failures))

        fixes = cause if len(cause) == 1 else [c for c in cause if repairs(c)]
        causes.append(Cause(cause, in_words(*chosen), fails, fixes))

    # A flaky command can get this far by luck, so repeat the decisive tests.
    confirmed = bool(causes) and lab.run(remaining, repeat=True).passed and all(
        c.fails(c.changes, repeat=True) for c in causes)
    return verdict("proven", causes) if confirmed else verdict("flaky")


def current_state(store, good, bad):
    """The failed run, brought up to date with the files as they are now."""
    from .tracer import Trace
    trace = Trace(reads=set(bad["files"]), missing=set(bad["missing"]),
                  programs={p for p, f in bad["files"].items() if f.get("program")},
                  writes={p for p, f in bad["files"].items() if f.get("self_modified")})
    # Sites seen by either run, so an uninstalled package is still noticed.
    previous = {"site_dirs": sorted({*good["site_dirs"], *bad["site_dirs"]}),
                "trees": {**good.get("trees", {}), **bad.get("trees", {})}}
    state = {**bad, **snapshot.describe(store, trace, previous)}
    store.save_index()
    return state
