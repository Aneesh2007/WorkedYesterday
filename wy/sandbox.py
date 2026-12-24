"""Run a command against an altered copy of the disk, without altering the disk.

Linux gives each process a view of the file system, called a mount namespace.
We start a process with a private view and change only that:

  1. Make everything read-only.
  2. Put an overlay on every folder. Reads fall through to the real files.
     Writes, edits and deletions go to a layer held in memory.
  3. Undo the chosen changes inside the overlay and run the command.

When the process ends its view disappears, and the memory layer goes with it.
Paths stay the same as outside, so virtual environments keep working.

The overlay also cuts off local services. A database listens on a socket file, but
the kernel ties that socket to the real file, and the command sees only the
overlay's copy of it. Separate namespaces hide the network, other processes and
shared memory in the same way.

All of this uses kernel calls directly. The `mount` and `unshare` programs differ
between distributions: Ubuntu 22.04's `mount` has no recursive read-only option.

This file is used twice: imported by wy, and run as a script inside the namespace.
"""

import ctypes
import errno
import json
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import zlib
from dataclasses import dataclass

OUTPUT_TAIL = 64 * 1024


class SandboxError(Exception):
    pass


@dataclass
class Result:
    exit_code: int   # None if it ran out of time
    output: str      # the end of stdout and stderr combined


def run(argv, cwd, env, edits, keep, writable, network, timeout, key):
    """Run argv in a sandbox after applying edits.

    edits maps a path to what should be there instead:
        None                                    nothing
        ["file", mode, object file, label, date]  this file; key opens the object
        ["file", mode], ["folder", mode]        something empty
        ["link", target]                        a symbolic link
        ["mode", mode]                          the same, with other permissions
    keep lists the folders that must stay even if an edit empties them.
    """
    ready_read, ready_write = os.pipe()
    # The instructions hold the key and the environment, so they are passed in a
    # file that exists only in memory and never reaches the disk.
    spec = os.memfd_create("wy-spec")
    with os.fdopen(spec, "r+b") as f:
        f.write(json.dumps({
            "argv": argv, "cwd": cwd, "env": env, "edits": edits, "key": key.hex(),
            "keep": keep, "writable": writable, "ready": ready_write,
            "network": network}).encode())
        f.seek(0)
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-B", os.path.abspath(__file__), str(spec)],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                pass_fds=[ready_write, spec], start_new_session=True)
        finally:
            os.close(ready_write)
        # Keep only the end of the output. Some commands never stop printing.
        tail = bytearray()

        def collect():
            while chunk := process.stdout.read1(OUTPUT_TAIL):
                tail.extend(chunk)
                del tail[:-OUTPUT_TAIL]
        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        try:
            code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            try:  # also stops anything the command left running
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        with os.fdopen(ready_read) as ready:
            started = ready.read() == "ok"
        reader.join()
        process.stdout.close()
        text = tail.decode("utf-8", "replace")
    if not started:
        hint = ("\n\nThis system does not let ordinary users create namespaces. On Ubuntu, "
                "allow it\nwith: sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0"
                if "could not undo" not in text and re.search(
                    "Operation not permitted|Permission denied", text) else "")
        raise SandboxError("could not set up the sandbox:\n" + text.strip() + hint)
    return Result(code, text)


# ---- Everything below runs inside the new namespace. ----

LIBC = ctypes.CDLL(None, use_errno=True)
CLONE_NEWNS, CLONE_NEWUSER, CLONE_NEWNET = 0x20000, 0x10000000, 0x40000000
CLONE_NEWIPC, CLONE_NEWPID = 0x8000000, 0x20000000
PR_SET_PDEATHSIG = 1
JOIN_SESSION_KEYRING = 1
ENDPOINTS = (stat.S_IFSOCK, stat.S_IFIFO)  # files with another program behind them
COPY_LIMIT = 5 * 1024 * 1024
MS_BIND, MS_REC, MS_PRIVATE = 0x1000, 0x4000, 0x40000
SYS_MOUNT_SETATTR = 442  # the same number on every common processor type
AT_FDCWD, AT_RECURSIVE, ATTR_RDONLY = -100, 0x8000, 1


def checked(result, what):
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, f"{what}: {os.strerror(error)}")


def new_user_namespace(uid, gid, extra=0):
    """Enter a user namespace in which we appear as uid and gid."""
    outer_uid, outer_gid = os.geteuid(), os.getegid()
    checked(LIBC.unshare(CLONE_NEWUSER | extra), "unshare")
    for name, text in (("setgroups", "deny"),  # required before writing gid_map
                       ("uid_map", f"{uid} {outer_uid} 1"),
                       ("gid_map", f"{gid} {outer_gid} 1")):
        with open(f"/proc/self/{name}", "w") as f:
            f.write(text)


def set_read_only(path, read_only, recursive=False):
    """struct mount_attr is: flags to set, flags to clear, propagation, user namespace."""
    attributes = struct.pack("4Q", ATTR_RDONLY if read_only else 0,
                             0 if read_only else ATTR_RDONLY, 0, 0)
    checked(LIBC.syscall(ctypes.c_long(SYS_MOUNT_SETATTR), AT_FDCWD, os.fsencode(path),
                         ctypes.c_uint(AT_RECURSIVE if recursive else 0),
                         attributes, ctypes.c_size_t(len(attributes))),
            f"mount_setattr {path}")


def overlay_roots(paths):
    """Drop folders already covered by an outer folder on the same disk."""
    roots = []
    for path in sorted({os.path.realpath(p) for p in paths}):
        if not os.path.isdir(path):
            continue
        covered = any((path + "/").startswith(root.rstrip("/") + "/")
                      and os.stat(path).st_dev == os.stat(root).st_dev
                      for root in roots)
        if not covered:
            roots.append(path)
    return roots


def mount_points():
    with open("/proc/self/mountinfo") as f:
        # Spaces in paths are written as \040, and so on.
        return [re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)),
                       line.split()[4]) for line in f]


def isolate(writable, private):
    """Give this process its own view of the disk. Returns the folders it covers.

    Private means that no local service can be reached. Otherwise only the
    `writable` folders are covered, and the rest is real but read-only.
    """
    syscall_mount("none", "/", None, MS_REC | MS_PRIVATE)
    try:
        syscall_mount("proc", "/proc", "proc", 0)  # shows only our own processes
    except OSError as error:
        raise RuntimeError(f"could not hide other processes ({error.strerror}). "
                           "wy prove does not work inside most containers.")
    needed = [os.path.realpath(path) for path in writable]
    # The project gets an overlay of its own, inside the one of its top folder. An overlay
    # cannot change files below a folder of another user, except at its own root.
    roots = overlay_roots(writable)
    if private:
        top = [entry.path for entry in os.scandir("/") if entry.is_dir(follow_symlinks=False)
               and entry.name not in ("dev", "proc", "sys")]
        roots = top + [root for root in roots if root not in top]
    # Hold each real folder open: an outer overlay may hide an inner one.
    handles = [os.open(root, os.O_PATH) for root in roots]
    points = mount_points()

    set_read_only("/", True, recursive=True)
    set_read_only("/proc", False)
    syscall_mount("tmpfs", "/dev/shm", "tmpfs", 0)
    if os.path.isdir("/dev/mqueue"):
        syscall_mount("mqueue", "/dev/mqueue", "mqueue", 0)
    # New terminals work, and the user's open ones are out of reach.
    syscall_mount("devpts", "/dev/pts", "devpts", 0, "newinstance,ptmxmode=0666,mode=620")
    layers = tempfile.mkdtemp(dir="/dev/shm")
    try:
        os.setxattr(layers, "user.wy", b"1")
    except OSError:
        # The overlay would still mount, but replacing a deleted folder would
        # fail inside it, and that could be mistaken for the command failing.
        raise RuntimeError("this kernel is too old: wy prove needs Linux 6.6 or newer "
                           f"(this is {os.uname().release})")

    if private:
        # The two folders that get no overlay may hold sockets as well.
        for entry in [*os.scandir("/"), *os.scandir("/dev")]:
            if stat.S_IFMT(entry.stat(follow_symlinks=False).st_mode) in ENDPOINTS:
                syscall_mount("/dev/null", entry.path, None, MS_BIND)
    for root, handle in zip(roots, handles):
        try:
            cover(f"/proc/self/fd/{handle}", root, layers, points, private)
        except OSError as error:
            if any((path + "/").startswith(root + "/") for path in needed):
                raise RuntimeError(f"could not make a private copy of {root}: "
                                   f"{error.strerror}")
            syscall_mount("tmpfs", root, "tmpfs", 0)  # such as /root: leave it empty
    for handle in handles:
        os.close(handle)
    if os.path.isdir("/run/WSL"):  # the way to start Windows programs, which no sandbox holds
        syscall_mount("tmpfs", "/run/WSL", "tmpfs", 0)
    return roots


def cover(source, target, layers, points, private):
    """Show the folder `source` at `target`, with every write kept in memory."""
    if not any(point.startswith(target + "/") for point in points):
        return overlay(source, target, layers)
    # The kernel refuses to overlay a folder with another mount inside it.
    # Start from an empty folder and bring each entry in separately.
    entries = list(os.scandir(source))
    mode = folder_mode(source)
    syscall_mount("tmpfs", target, "tmpfs", 0, f"mode={mode:o}")
    for entry in entries:
        inside = os.path.join(target, entry.name)
        try:
            bring_in(entry, f"{source}/{entry.name}", inside, layers, points, private)
        except FileNotFoundError:
            # Shared folders are busy: another program just deleted this one.
            if os.path.isdir(inside):
                os.rmdir(inside)
            elif os.path.lexists(inside):
                os.unlink(inside)


def bring_in(entry, source, target, layers, points, private):
    info = entry.stat(follow_symlinks=False)
    kind = stat.S_IFMT(info.st_mode)
    if kind == stat.S_IFLNK:
        os.symlink(os.readlink(source), target)
    elif kind == stat.S_IFDIR:
        os.mkdir(target)
        try:
            cover(source, target, layers, points, private)
        except FileNotFoundError:
            raise
        except OSError:  # no permission, or a disk that does not allow overlays
            if not private:
                syscall_mount(source, target, None, MS_BIND | MS_REC)
            # else it stays empty: a real folder could hold a socket
    elif kind == stat.S_IFIFO:
        os.mkfifo(target, stat.S_IMODE(info.st_mode))
    else:
        open(target, "w").close()
        if kind == stat.S_IFREG and info.st_size <= COPY_LIMIT and os.access(source, os.R_OK):
            shutil.copy2(source, target)  # a real copy can be edited and deleted
        elif kind != stat.S_IFSOCK:
            syscall_mount(source, target, None, MS_BIND)


def folder_mode(folder):
    """The permissions for our copy. The copy belongs to the user, so if the real folder
    does not, the user must not gain the right to write there."""
    # Everything is read-only by now, but the kernel checks the permissions first.
    denied = LIBC.access(os.fsencode(folder), os.W_OK) and ctypes.get_errno() == errno.EACCES
    return stat.S_IMODE(os.stat(folder).st_mode) & (~0o222 if denied else 0o7777)


def overlay(lower, target, layers):
    layer = tempfile.mkdtemp(dir=layers)
    upper, work = os.path.join(layer, "upper"), os.path.join(layer, "work")
    os.mkdir(upper)
    os.mkdir(work)
    os.chmod(upper, folder_mode(lower))
    syscall_mount("overlay", target, "overlay", 0,
                  f"lowerdir={lower},upperdir={upper},workdir={work},userxattr")


def syscall_mount(source, target, kind, flags, options=None):
    """Call the kernel directly; starting /bin/mount for each folder is slow."""
    def text(value):
        return None if value is None else os.fsencode(value)
    checked(LIBC.mount(text(source), text(target), text(kind),
                       ctypes.c_ulong(flags), text(options)), f"mount {target}")


def apply(edits, keep, roots, box):
    # Deletions first, in case a folder is being replaced by a file.
    for path, target in sorted(edits.items(), key=lambda e: (e[1] is not None, e[0])):
        folder = os.path.realpath(os.path.dirname(path))
        if not os.path.isdir(folder) and target is None:
            continue
        if not any((folder + "/").startswith(root + "/") for root in roots):
            raise RuntimeError(f"refusing to change {path}: it is outside the sandbox")
        if target and target[0] == "mode":
            os.chmod(path, target[1])
            continue
        # Remove rather than overwrite, so we never write through a symlink.
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        elif os.path.lexists(path):
            os.unlink(path)
        if path.endswith(".py"):
            remove_compiled(path)
        if target is None:
            # An empty folder left behind would still count as a Python package.
            while folder not in keep and os.path.isdir(folder) and not os.listdir(folder):
                os.rmdir(folder)
                folder = os.path.dirname(folder)
            continue
        kind, detail, *saved = target
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        except (FileExistsError, NotADirectoryError):
            continue  # its folder became a file, and this experiment keeps that change
        if kind == "link":
            os.symlink(detail, path)
            continue
        if kind == "folder":
            os.mkdir(path)
        else:
            data = b""
            if saved:
                with open(saved[0], "rb") as f:
                    data = zlib.decompress(box.open(f.read(), saved[1]))
            with open(path, "wb") as f:
                f.write(data)
            if len(saved) > 2 and saved[2]:
                # With a new date, make would take it for newer than what is built from it.
                os.utime(path, ns=(saved[2], saved[2]))
        os.chmod(path, detail)


def remove_compiled(path):
    """Python trusts a .pyc by date and size, so an old one could win."""
    cache = os.path.join(os.path.dirname(path), "__pycache__")
    stem = os.path.basename(path)[:-3] + "."
    if os.path.isdir(cache):
        for name in os.listdir(cache):
            if name.startswith(stem):
                os.unlink(os.path.join(cache, name))
        if not os.listdir(cache):
            os.rmdir(cache)  # or the package folder would never become empty


def enable_loopback():
    """A new network namespace has localhost, but switched off."""
    import fcntl
    import socket
    SIOCSIFFLAGS, IFF_UP = 0x8914, 1
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        fcntl.ioctl(s, SIOCSIFFLAGS, struct.pack("16sH14x", b"lo", IFF_UP))


def main():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from wy import crypto
    with os.fdopen(int(sys.argv[1])) as f:  # closed here, so the command never sees it
        spec = json.load(f)
    uid, gid = os.geteuid(), os.getegid()
    # Changing mounts needs root, so look like root inside private namespaces.
    new_user_namespace(0, 0, CLONE_NEWNS | CLONE_NEWPID | CLONE_NEWIPC
                       | (0 if spec["network"] else CLONE_NEWNET))
    die_with_parent()
    keyctl = {"x86_64": 250, "aarch64": 219}.get(os.uname().machine)
    if keyctl:  # leave the keyring of the login session, which holds real keys
        LIBC.syscall(ctypes.c_long(keyctl), JOIN_SESSION_KEYRING, None)
    # Only children enter the new process namespace. The first one is its "init":
    # when it ends, the kernel stops everything the command left running.
    init = os.fork()
    if init:
        os._exit(exit_code_of(init))
    die_with_parent()
    roots = isolate(spec["writable"], private=not spec["network"])
    try:
        apply(spec["edits"], {*spec["keep"], *roots}, roots,
              crypto.Box(bytes.fromhex(spec["key"])))
    except OSError as error:
        raise RuntimeError(f"could not undo a change to {error.filename}: {error.strerror}")
    if not spec["network"]:
        enable_loopback()
    os.chdir(spec["cwd"])  # step into the overlay; we were still beneath it
    # Init cannot be killed from inside, so the command must not be init itself.
    command = os.fork()
    if command:
        os._exit(exit_code_of(command))
    new_user_namespace(uid, gid)  # become the real user again
    # Python ignores these signals, and a program we start would inherit that.
    for name in (signal.SIGPIPE, signal.SIGXFSZ):
        signal.signal(name, signal.SIG_DFL)
    os.write(spec["ready"], b"ok")
    os.close(spec["ready"])
    try:
        os.execvpe(spec["argv"][0], spec["argv"], spec["env"])
    except OSError as error:
        print(f"{spec['argv'][0]}: {error.strerror}", flush=True)
        os._exit(127)


def die_with_parent():
    """Without this, a rerun would go on for ever when wy itself is killed."""
    LIBC.prctl(PR_SET_PDEATHSIG, signal.SIGKILL)


def exit_code_of(child):
    """Wait for child, and return its exit code as a shell would report it."""
    while True:
        pid, status = os.wait()  # also collects orphans, which init inherits
        if pid == child:
            code = os.waitstatus_to_exitcode(status)
            return code if code >= 0 else 128 - code


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:  # our own explanations need no traceback
        sys.exit(str(error))
