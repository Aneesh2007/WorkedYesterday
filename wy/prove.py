"""Step 4, PROVE: find the cause by experiment.

Each experiment keeps some of the changes, undoes the others in a sandbox, and
reruns the command. ddmin decides which experiments to do.
"""

import difflib
import os
import re
from dataclasses import dataclass, field
from itertools import combinations

from . import compare, redact, sandbox, snapshot
from .ddmin import ddmin

ERROR_LINE = re.compile(
    r"^(?:E\s+)?((?:\w+\.)*\w*(?:Error|Exception|Exit|Interrupt)\b.*)$")
# The parts of pytest's output that say which test failed, and why.
PYTEST_SUMMARY = re.compile(r"^=+ short test summary info =+$")
PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR) ([^\[]+?(?:\[.*?\])?)(?: - (.*))?$")
PYTEST_SECTION = re.compile(r"^_+ (.*[^_ ].*) _+$")
ERROR_TYPE = re.compile(r"((?:\w+\.)*\w*(?:Error|Exception|Exit|Interrupt))\b")
# Errors that come from the sandbox: files on an overlay cannot do everything.
SANDBOX_LIMIT = re.compile("Invalid cross-device link|Device or resource busy|"
                           "Value too large for defined data type|Bad owner or permissions")
# What Python's input() says when nobody is there to type an answer.
NO_ANSWER = "EOF when reading a line"
MAX_COMBINED = 6  # changes of which we try every combination
# Errors that may come from being cut off from a service.
NO_CONNECTION = re.compile(r"refused|unreachable|unavailable|resol(?:ve|ution)|not known"
                           r"|connection|(?:not|n't|to) connect|getaddrinfo", re.I)


class ProveError(Exception):
    pass


@dataclass
class Outcome:
    passed: bool
    exit_code: int
    output: str = ""
    usual: set = field(default_factory=set)  # lines that are printed on success as well

    @property
    def failures(self):
        return [] if self.passed else read_failures(self.output, self.usual)

    @property
    def error(self):
        return in_words(*self.failures[0]) if self.failures else ""


@dataclass
class Cause:
    changes: list
    failure: tuple  # the (test, message) they lead to
    others: list = field(default_factory=list)  # part of this failure, but not to blame
    fixes: list = field(default_factory=list)  # changes that are enough to undo alone

    @property
    def error(self):
        return in_words(*self.failure)


@dataclass
class Verdict:
    status: str     # proven, passes, flaky, unrestorable, different, services, limited, input
    causes: list = field(default_factory=list)
    skipped: list = field(default_factory=list)   # (change, reason it can't be undone)
    outcome: Outcome = None
    experiments: int = 0
    services: list = field(default_factory=list)
    all_needed: bool = False  # must every change that we name be undone?


class Unclear(Exception):
    """This way of recognising a failure does not work for this command."""


class GiveUp(Exception):
    """There will be no proof: (status, outcome)."""


def read_failures(output, usual=()):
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
    lines = [line for line in lines if without_numbers(line) not in usual]
    errors = [m.group(1) for m in map(ERROR_LINE.match, lines) if m]
    return [("", errors[-1] if errors else next(filter(None, map(str.strip, lines[::-1])), ""))]


def in_words(test, message):
    return f"{message or 'it fails'} (in {test})" if test else message


def without_numbers(message):
    """Numbers and addresses vary between identical failures."""
    return re.sub(r"\d+", "#", re.sub(r"0x[0-9a-fA-F]+", "#", message))


def words(message):
    return re.findall(r"\w+", without_numbers(message))


def error_type(message):
    match = ERROR_TYPE.match(message)
    return match and match.group(1)


# Four ways to say that two failures are the same one, the strictest first.

def same_message(one, other):
    """The same test with the same message, even if one of them was printed shorter."""
    (test_a, a), (test_b, b) = one, other
    if test_a != test_b:
        return False
    # Python prints a set in a different order each time.
    if sorted(words(a)) == sorted(words(b)) and (a and b or a == b):
        return True
    a, b = (without_numbers(re.sub(r"\.\.\.$", "", message)) for message in (a, b))
    return bool(test_a) and (a.startswith(b) or b.startswith(a))


def same_type(one, other):
    return one[0] == other[0] and None is not error_type(one[1]) == error_type(other[1])


def same_test(one, other):
    return bool(one[0]) and one[0] == other[0]


def same_exit_code(one, other):
    return True  # alike() compares the codes


def similar(one, other):
    """Could this be the same failure with, say, another greeting in its message?"""
    (test_a, a), (test_b, b) = one, other
    return test_a == test_b and error_type(a) == error_type(b) and (
        difflib.SequenceMatcher(None, words(a), words(b)).ratio() > 0.5)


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
    # Keep its date, or make would take it for newer than what was built from it. But if
    # the command builds things itself, those must be built again.
    date = None if good.get("written") or bad.get("written") else old.get("mtime")
    return {old.get("real", change.name): [
        "file", old.get("mode", 0o644), store.object_path(change.old_hash),
        change.old_hash, date]}, {}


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
        # Without these, the command could fail in another way than it did for real.
        self.services = [] if network else bad.get("services", [])
        self.unknown = [name for name in self.services if name not in good.get("services", [])]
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
        self.seen, self.count, self.usual = {}, 0, set()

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
                    data = store.get(entry["hash"])
                    if data is None and entry.get("personal"):
                        data = (snapshot.read_file(path) or (b"",))[0]
                    text = (data or b"").decode("utf-8", "replace")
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
            outcome = Outcome(code == 0, code, result.output, self.usual)
        self.notify(f"test {self.count}: {len(kept)} of {len(self.changes)} changes kept: "
                    + ("passes" if outcome.passed else "fails"))
        self.seen[key] = outcome
        return outcome

    def fixed_by(self, undone, repeat=False):
        """Does the command pass when we undo only these changes?"""
        undone = set(map(id, undone))
        return self.run([c for c in self.changes if id(c) not in undone], repeat).passed


def prove(lab):
    def verdict(status, outcome=None, **more):
        return Verdict(status, skipped=lab.skipped, outcome=outcome,
                       experiments=lab.count, **more)

    # First check that the experiment itself can be trusted. Undoing nothing
    # must fail, undoing everything must pass, and both must do so twice.
    failing = [lab.run(lab.changes, repeat=True) for _ in range(2)]
    if all(o.passed for o in failing):
        return verdict("passes")
    if any(o.passed for o in failing):
        return verdict("flaky")
    # And the failure must be the one that was recorded, not one of the sandbox's own.
    if lab.bad["exit_code"] not in [o.exit_code for o in failing] and unanswered(lab, failing):
        return verdict("input")
    if lab.bad["exit_code"] not in [o.exit_code for o in failing]:
        return verdict("different", failing[-1])
    if lab.unknown:
        return verdict("services", services=lab.unknown)
    passing = [lab.run([], repeat=True) for _ in range(2)]
    if not any(o.passed for o in passing):
        if unanswered(lab, passing):
            return verdict("input")
        return verdict("unrestorable", passing[-1])
    if not all(o.passed for o in passing):
        return verdict("flaky")
    lab.usual.update(without_numbers(line.rstrip()) for o in passing
                     for line in o.output.splitlines())
    if unanswered(lab, failing):
        return verdict("input")
    # The last success used the other services too, and passes without them.
    if lab.services and any(map(NO_CONNECTION.search, unusual(lab, failing[0]))):
        return verdict("services", services=lab.services)

    # How can we recognise a failure? Use the strictest way in which identical runs agree.
    for same in (same_message, same_type, same_test, same_exit_code):
        try:
            causes = find_causes(lab, same, failing)
            causes, all_needed = drop_innocent(lab, causes)
            confirm(lab, causes)
            if unanswered(lab, lab.seen.values()):
                return verdict("input")
            return verdict("proven", causes=causes, all_needed=all_needed,
                           services=lab.services)
        except Unclear:
            continue
        except GiveUp as reason:
            return verdict(*reason.args)
    return verdict("flaky")


def unanswered(lab, outcomes):
    """Did an experiment fail only because nobody typed an answer? The user did."""
    return not lab.bad.get("empty_input") and any(
        NO_ANSWER in line for o in outcomes if not o.passed for line in unusual(lab, o))


def unusual(lab, outcome):
    """The lines that are not printed on success."""
    return [line for line in outcome.output.splitlines()
            if without_numbers(line.rstrip()) not in lab.usual]


def find_causes(lab, same, failing):
    """Chase one failure at a time, until the command passes."""
    def matching(result, failure, code):
        """The failure in this result that is the same as the given one."""
        if result.exit_code != code and (same is same_exit_code or not failure[1]):
            return None  # without a message, the exit code is all we have
        return next((f for f in result.failures if same(failure, f)), None)

    causes, remaining = [], by_evidence(lab.changes, failing[0].output)
    repeated = failing[0]
    while not (target := lab.run(remaining)).passed:
        if any(map(SANDBOX_LIMIT.search, unusual(lab, target))):
            raise GiveUp("limited", target)
        # Several tests may fail for different reasons. Chase one failure; the
        # others get their turn when this one is fixed. Skip those that come and go.
        repeated = repeated or lab.run(remaining, repeat=True)
        if repeated.passed:
            raise GiveUp("flaky")
        code = target.exit_code
        chosen = next((f for f in target.failures if matching(repeated, f, code)), None)
        if chosen is None:
            raise Unclear
        repeated = None

        # A combination can fail in a new way, such as a half-finished upgrade.
        # That says nothing about our failure, so it does not count.
        def fails(kept):
            return matching(lab.run(kept), chosen, code) is not None

        # Try the top-ranked suspect alone first. Usually it is the cause.
        guess = remaining[:1]
        cause = guess if fails(guess) else ddmin(remaining, fails)
        # Numbers may differ between equal failures, so show those of this cause.
        causes.append(Cause(cause, matching(lab.run(cause), chosen, code) or chosen))
        # Undo this cause for good. If it still fails, there is another one.
        remaining = [c for c in remaining if c not in cause]
    return causes


def drop_innocent(lab, causes):
    """Leave out changes that did not need to be undone.

    While other changes are undone, an innocent one can fail: a new template with
    the old expected output, for example. So look at everything we blame, and find
    the smallest part of it that repairs the command.
    """
    blamed = [change for cause in causes for change in cause.changes]
    repairs = smallest_repairs(lab, blamed)
    needed = {id(change) for repair in repairs for change in repair}
    kept = []
    for cause in causes:
        changes = cause.changes
        if not any(id(c) in needed for c in changes):
            continue
        # Several changes may be needed for a failure while undoing one is enough to fix
        # it: a new pydantic needs a new pydantic-core, but putting the old pydantic back
        # is a complete repair. Then the other is not a cause. Mention it, unless it
        # clearly changed only the wording of the message.
        for change in cause.changes:
            rest = [c for c in changes if c is not change]
            if id(change) not in needed and any(
                    similar(cause.failure, f) for f in lab.run(rest).failures):
                changes = rest
        kept.append(Cause([c for c in changes if id(c) in needed], cause.failure,
                          [c for c in changes if id(c) not in needed]))
    if not lab.fixed_by([c for cause in kept for c in cause.changes]):
        kept = [Cause(repairs[0], causes[0].failure)]
    for cause in kept:
        # Several changes may each be enough by themselves.
        mine = [[c for c in repair if c in cause.changes] for repair in repairs]
        cause.fixes = [c for c in cause.changes if [c] in mine]
    return kept, len(repairs[0]) == sum(len(cause.changes) for cause in kept)


def smallest_repairs(lab, blamed):
    """The smallest groups of changes that are enough to undo."""
    if len(blamed) > MAX_COMBINED:  # too many combinations to try them all
        return [ddmin(blamed, lab.fixed_by)]
    for size in range(1, len(blamed)):
        found = [list(group) for group in combinations(blamed, size)
                 if lab.fixed_by(group)]
        if found:
            return found
    return [blamed]


def confirm(lab, causes):
    """A flaky command can get this far by luck, so repeat the decisive tests."""
    if not causes or not lab.fixed_by(
            [c for cause in causes for c in cause.changes], repeat=True):
        raise GiveUp("flaky")
    for cause in causes:
        kept = cause.changes + cause.others
        if not lab.run(kept).passed and lab.run(kept, repeat=True).passed:
            raise GiveUp("flaky")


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
