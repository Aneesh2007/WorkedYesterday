"""The command line: wy run, wy prove, wy log, wy show, wy clean."""

import os
import shlex
import sys
import time

from . import __version__, compare, crypto, prove, redact, sandbox, snapshot, tracer

USAGE = """\
usage:
  wy run <command...>   run a command, remember its inputs, explain a failure
  wy prove [--network]  rerun the last failure in a sandbox to prove its cause
  wy log                list recorded runs
  wy show               summarise what the latest run depended on
  wy clean              forget old runs and free the space they used
  wy --version          show the version
"""


def say(text=""):
    # stderr, so that `wy run cmd > out.txt` captures only the command's output
    print(text, file=sys.stderr)


def when(timestamp):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(timestamp))


def shorten(path, root):
    return os.path.relpath(path, root) if path.startswith(root + os.sep) else path


def describe(change, root):
    """One line about a change. Names and link targets can hold secrets too."""
    return (f"{change.kind} {redact.text(shorten(change.name, root))}: "
            f"{redact.text(change.what)}")


def run(argv):
    store = snapshot.Store.locate(os.getcwd())
    good = store.last_success(argv, os.getcwd())
    started = time.monotonic()
    try:
        trace = tracer.run_traced(argv)
    except tracer.CannotStart as error:
        if good is None:
            raise
        say(f"[wy] {error}")  # it used to start, so this is a failure to explain
        trace = tracer.Trace(exit_code=127)
    try:
        current = snapshot.take(store, argv, trace, time.monotonic() - started, good)
    except OSError as error:  # the command itself did run, so pass on its result
        say(f"\n[wy] Could not remember this run: {error}")
        return trace.exit_code

    if trace.exit_code == 0:
        say(f"\n[wy] OK. Remembered {len(current['files'])} files, "
            f"{len(current['packages'])} packages and "
            f"{len(current['env'])} environment variables.")
        for path in current["unsure"][:3]:
            say(f"[wy] WARNING: {redact.text(shorten(path, store.root))} changed while the "
                "command ran,\n     so this success may belong to its older contents. Run it again.")
    elif good is None:
        say(f"\n[wy] FAILED (exit code {trace.exit_code}). This command has no recorded "
            "success yet, so there is nothing to compare with.")
    else:
        report(store, good, current)
    return trace.exit_code


def report(store, good, bad):
    say(f"\n[wy] FAILED (exit code {bad['exit_code']}). "
        f"Last success: {when(good['finished'])}")
    changes = compare.compare(store, good, bad)
    if not changes:
        say("[wy] No recorded input changed. The cause is probably something wy cannot")
        say("     see: a remote API, a database, the clock, or a flaky command.")
        return
    likely = [c for c in changes if c.score >= 50]
    unlikely = [c for c in changes if c.score < 50]
    say(f"[wy] {len(changes)} change(s) since then. Suspects, most likely first "
        "(not yet proven):\n")
    for number, change in enumerate(likely[:10], 1):
        say(f"  {number}. {describe(change, store.root)}")
        say(f"     why: {change.why}")
        for line in compare.text_diff(store, change):
            say(f"       {line}")
    if len(likely) > 10:
        say(f"  ... and {len(likely) - 10} more")
    if unlikely:
        names = ", ".join(shorten(c.name, store.root) for c in unlikely[:6])
        more = f" and {len(unlikely) - 6} more" if len(unlikely) > 6 else ""
        say(f"\n  Probably unrelated: {redact.text(names)}{more}")
    say("\n[wy] To find out for certain, run: wy prove")


def prove_cause(network):
    store = snapshot.Store.locate(os.getcwd())
    bad = next(store.runs(), None)
    if bad is None or bad["exit_code"] == 0:
        say("[wy] The latest recorded run did not fail, so there is nothing to prove.")
        return 2
    good = store.last_success(bad["argv"], bad["cwd"])
    if good is None:
        say("[wy] This command has no recorded success to compare with.")
        return 2

    live = sys.stderr.isatty()

    def notify(text):
        if live:
            print(f"\r\033[K[wy] {text}", end="", file=sys.stderr, flush=True)

    say(f"[wy] Finding out why this fails: {redact.command(bad['argv'])}")
    say("[wy] Experiments run in a sandbox. Your files are not changed.")
    if network:
        say("[wy] WARNING: with --network, each rerun can reach the internet and local")
        say("     services. If this command changes a real database, every rerun does too.")
    started = time.monotonic()
    lab = prove.Lab(store, good, prove.current_state(store, good, bad), network, notify)
    verdict = prove.prove(lab)
    if live:
        print("\r\033[K", end="", file=sys.stderr)
    explain(store, verdict, network, lab.secrets, bad["argv"])
    bad["verdict"] = [describe(c, store.root)
                      for cause in verdict.causes for c in cause.fixes or cause.changes]
    store.save_run(bad)
    say(f"\n[wy] {verdict.experiments} test runs in {time.monotonic() - started:.1f}s, "
        f"{len(lab.changes)} change(s) tested.")
    return 0 if verdict.status == "proven" else 1


def explain(store, verdict, network, secrets, argv):
    offline = "" if network else (" or needs the network\n     or a local service (try: wy prove --network)")
    if verdict.status == "passes":
        say("\n[wy] NOT PROVEN. With nothing undone, the command passes in the sandbox.")
        say(f"     The problem is already fixed, comes and goes,{offline or ' or depends on'}")
        say("     something outside your files.")
    elif verdict.status == "flaky":
        say("\n[wy] FLAKY. Identical runs give different results, so no change can be")
        say("     blamed reliably.")
    elif verdict.status == "different":
        say("\n[wy] NOT PROVEN. The command fails in another way than when you ran it:")
        say(f"       {redact.text(verdict.outcome.error, secrets) or 'no message'} "
            f"(exit code {verdict.outcome.exit_code})")
        say(f"     Something changed since then, or it cannot run in a sandbox{offline}.")
    elif verdict.status == "services":
        say("\n[wy] NOT PROVEN. The failed run used services that the sandbox cuts off, so an")
        say("     experiment could fail for that reason alone:")
        for name in verdict.services[:5]:
            say(f"       {redact.text(name)}")
        say("     Try: wy prove --network")
    elif verdict.status == "input":
        piped = shlex.quote(f"echo YOUR-ANSWER | {redact.command(argv)}")
        say("\n[wy] NOT PROVEN. The command waits for typed input, and nobody types during an")
        say("     experiment. Make the answer part of the command:")
        say(f"       wy run sh -c {piped}")
        say("     Run that once with the code that worked and once with the code that fails.")
        say("     Then try wy prove again.")
    elif verdict.status == "limited":
        say("\n[wy] NOT PROVEN. The sandbox cannot do something that the command needs:")
        say(f"       {redact.text(verdict.outcome.error, secrets)}")
        say("     This says nothing about your real files, so no change can be blamed.")
    elif verdict.status == "unrestorable":
        say("\n[wy] NOT PROVEN. It still fails after undoing everything wy can undo:")
        say(f"       {redact.text(verdict.outcome.error, secrets)}")
        say(f"     The cause is something wy did not undo{offline}.")
        for change, reason in verdict.skipped:
            say(f"     - could not undo {describe(change, store.root)}: {reason}")
    for number, cause in enumerate(verdict.causes, 1):
        many = f" {number} of {len(verdict.causes)}" if len(verdict.causes) > 1 else ""
        together = " (these cause it together)" if len(cause.changes) > 1 else ""
        say(f"\n[wy] PROVEN CAUSE{many}{together}")
        for change in cause.changes + cause.others:
            if cause.others and change is cause.others[0]:
                say("     Found along with it, but need not be undone:")
            enough = "" if not cause.others + cause.changes[1:] or change not in cause.fixes else (
                "   <- undoing only this fixes it" if len(verdict.causes) == 1 else
                "   <- undoing only this is enough for this cause")
            say(f"       {describe(change, store.root)}{enough}")
            for line in compare.text_diff(store, change):
                say(f"         {line}")
        error = redact.text(cause.error, secrets)
        say(f"     leads to: {error or 'a failure with no message'}")
    if verdict.causes:
        count = sum(len(c.changes) for c in verdict.causes)
        say(f"\n     Proof: undoing only {'this' if count == 1 else 'these'} makes the "
            "command pass.")
        if verdict.all_needed and count > 1:
            say("     Every one of them is needed: all of these must be undone.")
        if verdict.services:
            say(f"\n     Check that you saw this error too. The sandbox cut the command off from\n"
                f"     {redact.text(', '.join(verdict.services[:3]))}, which it used when it failed."
                "\n     If you saw another error, try: wy prove --network")


def log():
    store = snapshot.Store.locate(os.getcwd())
    for entry in store.runs():
        result = "ok    " if entry["exit_code"] == 0 else "FAILED"
        print(f"{when(entry['finished'])}  {result}  {entry['duration']:6.2f}s  "
              f"{redact.command(entry['argv'])}")
        for cause in entry.get("verdict", []):
            print(f"{'':21}proven cause: {cause}")
    return 0


def clean():
    runs, objects, size = snapshot.Store.locate(os.getcwd()).clean()
    print(f"Deleted {runs} old run(s) and {objects} stored object(s), "
          f"freeing {size / 1e6:.1f} MB.")
    return 0


def show():
    store = snapshot.Store.locate(os.getcwd())
    latest = next(store.runs(), None)
    if latest is None:
        print("No runs recorded here yet.")
        return 1
    files = latest["files"]
    project = [p for p, f in files.items() if f.get("project")]
    programs = [p for p, f in files.items() if f.get("program")]
    used = {f["package"] for f in files.values() if "package" in f}
    print(f"command   {redact.command(latest['argv'])}  (exit code {latest['exit_code']})")
    print(f"files     {len(files)} read, {len(latest['missing'])} looked for but missing")
    print("programs  " + ", ".join(sorted(programs)))
    print("project   " + ", ".join(sorted(shorten(p, store.root) for p in project)))
    print("packages  " + ", ".join(
        f"{name} {version}{'' if name in used else ' (not used)'}"
        for name, version in sorted(latest["packages"].items())))
    return 0


def main(args=None):
    args = sys.argv[1:] if args is None else args
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")  # file names can be any bytes
    try:
        if args[:1] == ["run"] and len(args) > 1:
            return run(args[2:] if args[1] == "--" and len(args) > 2 else args[1:])
        if args in (["prove"], ["prove", "--network"]):
            return prove_cause(network=len(args) == 2)
        if args == ["log"]:
            return log()
        if args == ["show"]:
            return show()
        if args == ["clean"]:
            return clean()
        if args in (["--help"], ["-h"], ["help"]):
            print(USAGE, end="")
            return 0
        if args == ["--version"]:
            print("wy", __version__)
            return 0
    except KeyboardInterrupt:
        say("\n[wy] Stopped.")
        return 130
    except tracer.TraceError as error:
        say(f"[wy] {error}")
        return 127
    except (prove.ProveError, sandbox.SandboxError, snapshot.StoreError,
            crypto.CryptoError) as error:
        say(f"\n[wy] {error}")
        return 2
    say(USAGE)
    return 2
