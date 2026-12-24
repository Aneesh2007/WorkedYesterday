"""Step 1, RECORD: run a command under strace and work out what it depended on.

A program cannot read a file by itself. It must ask the kernel, using a system
call such as openat(). strace prints every such request, so reading its log
tells us what the command really used, with no cooperation from the command.
"""

import codecs
import io
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

from . import redact

OPEN_CALLS = {"open", "openat", "openat2", "creat"}
EXEC_CALLS = {"execve", "execveat"}
FORK_CALLS = {"clone", "clone3", "fork", "vfork"}
RENAME_CALLS = {"rename", "renameat", "renameat2"}
# These ask "does this path exist, and may I use it?"
PROBE_CALLS = {"stat", "lstat", "newfstatat", "statx",
               "access", "faccessat", "faccessat2", "readlink", "readlinkat"}
LIST_CALLS = {"getdents", "getdents64"}
MAKE_CALLS = {"mkdir", "mkdirat", "symlink", "symlinkat", "link", "linkat"}
TRACED = sorted(OPEN_CALLS | EXEC_CALLS | FORK_CALLS | RENAME_CALLS | PROBE_CALLS
                | LIST_CALLS | MAKE_CALLS | {"chdir", "fchdir", "socket", "connect", "bind"})

# Services that programs contact by themselves: name lookups and the system log.
SYSTEM_SERVICES = re.compile(r"(/var)?/run/(nscd|systemd|dbus)/|/dev/log$")

# Kernel-generated views, not real files. Their contents change constantly.
IGNORED_ROOTS = ("/proc/", "/sys/", "/dev/")

LINE = re.compile(r"^(\d+)\s+(.*)$")
RESUMED = re.compile(r"^<\.\.\. \w+ resumed>(.*)$")
CALL = re.compile(r"^(\w+)\((.*)\)\s+= (-?\d+|\?)(?:<((?:[^>\\]|\\.)*)>)?\s*(E[A-Z]+)?")
QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
# strace -y prints AT_FDCWD</current/dir> or 5</some/dir> for directory handles.
DIRFD = re.compile(r"(AT_FDCWD|\d+)<((?:[^>\\]|\\.)*)>")


class TraceError(Exception):
    pass


class CannotStart(TraceError):
    """The command is not there, or may not be run."""


@dataclass
class Trace:
    exit_code: int = 0
    reads: set = field(default_factory=set)     # existed before, and was read
    programs: set = field(default_factory=set)  # was executed
    writes: set = field(default_factory=set)    # was created or changed
    missing: set = field(default_factory=set)   # looked for, not there
    found: set = field(default_factory=set)     # looked for, and there
    listed: set = field(default_factory=set)    # folders whose names were read
    services: set = field(default_factory=set)  # connected to, and not started by itself
    wrote_in: set = field(default_factory=set)  # folders in which something was made

    @property
    def modified_inputs(self):
        """Files the command read first and then changed itself."""
        return self.reads & self.writes


def find_strace():
    candidates = [os.environ.get("WY_STRACE"), shutil.which("strace"),
                  os.path.expanduser("~/.local/wy-tools/strace")]
    for path in candidates:
        if path and os.access(path, os.X_OK):
            return path
    raise TraceError("strace was not found. Install it with: sudo apt install strace")


def run_traced(argv):
    """Run argv normally (same terminal, same environment) and return its Trace."""
    strace = find_strace()
    if shutil.which(argv[0]) is None:
        raise CannotStart("command not found, or not allowed to run: "
                          + redact.command(argv[:1]))
    # The log names every file the command used. This file has no name of its own, so
    # nothing stays on the disk, even if wy is killed.
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen([
            strace,
            "-f",               # follow child processes
            "-y",               # print the path behind every file descriptor
            "-qq",              # no attach/exit chatter
            "-s", "0",          # leave out arguments, which may hold passwords
            "--seccomp-bpf",    # only stop the program on calls we listed
            "-e", "signal=none",
            "-e", "trace=" + ",".join("?" + name for name in TRACED),
            "-o", f"/proc/{os.getpid()}/fd/{log.fileno()}", "--", *argv])
        while True:
            try:
                code = process.wait()
                break
            except KeyboardInterrupt:
                continue  # Ctrl+C also reached the command; let it shut down
        log.seek(0)
        lines = io.TextIOWrapper(log, encoding="utf-8", errors="surrogateescape")
        trace = parse(lines, os.getcwd())
        if log.tell() == 0:
            raise TraceError("strace could not trace this command")
    trace.exit_code = code if code >= 0 else 128 - code
    return trace


def unescape(text):
    """strace writes a non-ASCII byte as \\303; turn that back into a real path."""
    if "\\" not in text:
        return text
    raw = codecs.escape_decode(text.encode("utf-8", "surrogateescape"))[0]
    return raw.decode("utf-8", "surrogateescape")


def complete_calls(lines):
    """Yield (pid, call, waiting_pids), rejoining calls split by a process switch.

    With several processes, strace may print half of a call, then lines from
    another process, and only then the rest:
        7 openat(..., "a" <unfinished ...>
        8 openat(..., "b") = 3
        7 <... openat resumed>) = 4
    """
    pending = {}
    for line in lines:
        match = LINE.match(line.rstrip("\n"))
        if not match:
            continue
        pid, text = match.groups()
        if text.endswith("<unfinished ...>"):
            pending[pid] = text[:-len("<unfinished ...>")].rstrip()
            continue
        resumed = RESUMED.match(text)
        if resumed:
            if pid not in pending:
                continue
            text = pending.pop(pid) + resumed.group(1)
        yield pid, text, pending


def address(args, cwd):
    """The address in a connect() or bind() call: a socket file, or host:port."""
    if path := re.search(r'sun_path=(@?)"((?:[^"\\]|\\.)*)"', args):
        name = unescape(path[2])
        return "@" + name if path[1] else os.path.normpath(os.path.join(cwd, name))
    port = re.search(r"sin6?_port=htons\((\d+)\)", args)
    host = re.search(r'inet_(?:addr\(|pton\(AF_INET6, )"([^"]*)"', args)
    return f"{host[1]}:{port[1]}" if port and host else None


def outside(contacted, opened):
    """Which of the contacted services were not opened by the command itself?"""
    ports = {name.rsplit(":", 1)[1] for name in opened if ":" in name}

    def own(name):
        if ":" not in name or name[0] in "/@":
            return name in opened
        host, port = name.rsplit(":", 1)
        # Port 0 asks the kernel for any free port, and those have high numbers.
        return port == "0" or (host.startswith(("127.", "::1", "::ffff:127.")) and (
            port in ports or ("0" in ports and int(port) >= 32768)))
    return {name for name in contacted if not own(name) and not SYSTEM_SERVICES.match(name)}


def parse(lines, start_dir):
    trace = Trace()
    cwd, contacted, opened_ports, datagram = {}, set(), set(), set()

    for pid, text, pending in complete_calls(lines):
        if pid not in cwd:
            # A child can appear before its parent's fork() call has returned.
            parent = next((p for p, call in pending.items()
                           if call.split("(")[0] in FORK_CALLS), None)
            cwd[pid] = cwd.get(parent, start_dir)

        match = CALL.match(text)
        if not match:
            continue
        name, args, result, opened, error = match.groups()
        ok = result != "?" and not result.startswith("-")

        if name == "socket":
            if "SOCK_DGRAM" in args:
                datagram.add(opened)
            continue
        if name in ("connect", "bind"):
            where = address(args, cwd[pid])
            handle = DIRFD.match(args)
            if name == "connect" and handle and handle[2] in datagram and (
                    where and where[0] not in "/@" and not where.endswith(":53")):
                continue  # sends nothing yet; often a trick to learn our own address
            # A connection that must not block is still "in progress" at this point.
            if where and (ok or error == "EINPROGRESS"):
                (contacted if name == "connect" else opened_ports).add(where)
            continue

        dirs = [(kind, unescape(path)) for kind, path in DIRFD.findall(args)]
        for kind, path in dirs:
            if kind == "AT_FDCWD":
                cwd[pid] = path

        if name in FORK_CALLS:
            if ok:
                cwd.setdefault(result, cwd[pid])
            continue
        if name == "fchdir":
            if ok and dirs:
                cwd[pid] = dirs[0][1]
            continue
        if name in LIST_CALLS:
            if ok and dirs and dirs[0][1] not in trace.writes:
                trace.listed.add(dirs[0][1])
            continue

        paths = [unescape(p) for p in QUOTED.findall(args)]
        if not paths or not paths[0]:
            continue

        def absolute(index):
            base = dirs[min(index, len(dirs) - 1)][1] if dirs else cwd[pid]
            return os.path.normpath(os.path.join(base, paths[index]))

        path = absolute(0)
        if opened and ok and "/../" in f"/{paths[0]}/":
            # a/../b is not b if a is a link. Trust the kernel, not the spelling.
            path = unescape(opened)
        if name == "chdir":
            if ok:
                cwd[pid] = path
                trace.found.add(path)
            continue
        if path.startswith(IGNORED_ROOTS):
            continue

        if not ok:
            if error in ("ENOENT", "ENOTDIR") and path not in trace.writes:
                trace.missing.add(path)
        elif name in RENAME_CALLS | MAKE_CALLS:
            # The new name comes last: rename(old, new), but mkdir(new).
            trace.writes.add(absolute(len(paths) - 1))
        elif name in PROBE_CALLS:
            if path not in trace.writes:
                trace.found.add(path)
        elif name in EXEC_CALLS:
            trace.programs.add(path)
            if path not in trace.writes:
                trace.reads.add(path)
        elif name in OPEN_CALLS:
            flags = args[QUOTED.search(args).end():]
            writing = name == "creat" or "O_WRONLY" in flags or "O_RDWR" in flags
            reading = not writing or ("O_RDWR" in flags and "O_TRUNC" not in flags)
            # Order matters: a file the command wrote before reading is its own
            # scratch output, not something it depended on.
            created = "O_EXCL" in flags  # this flag fails if the file exists
            if reading and not created and path not in trace.writes:
                trace.reads.add(path)
            if writing:
                trace.writes.add(path)
    trace.services = outside(contacted, opened_ports)
    trace.wrote_in = {os.path.dirname(path) for path in trace.writes}
    return trace
