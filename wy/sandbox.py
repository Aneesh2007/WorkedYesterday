"""Run a command against an altered copy of the disk, without altering the disk.

Linux gives each process a view of the file system, called a mount namespace.
We start a process with a private view and change only that:

  1. Make everything read-only.
  2. Put an overlay on the folders a command may write to. Reads fall through to
     the real files. Writes, edits and deletions go to a layer held in memory.
  3. Undo the chosen changes inside the overlay and run the command.

When the process ends its view disappears, and the memory layer goes with it.
Paths stay the same as outside, so virtual environments keep working.

This file is used twice: imported by wy, and run as a script inside the namespace.
"""

import ctypes
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import zlib
from dataclasses import dataclass

OUTPUT_TAIL = 64 * 1024
UNSHARE = "/usr/bin/unshare"  # util-linux, present on every normal distribution


class SandboxError(Exception):
    pass


@dataclass
class Result:
    exit_code: int   # None if it ran out of time
    output: str      # the end of stdout and stderr combined


def run(argv, cwd, env, edits, writable, network, timeout):
    """Run argv in a sandbox after applying edits.

    edits maps a path to None (delete it) or to [object file, executable].
    """
    ready_read, ready_write = os.pipe()
    with tempfile.TemporaryDirectory(prefix="wy-") as tmp:
        spec = os.path.join(tmp, "spec.json")
        with open(spec, "w") as f:
            json.dump({"argv": argv, "cwd": cwd, "env": env, "edits": edits,
                       "writable": writable, "ready": ready_write,
                       "uid": os.getuid(), "gid": os.getgid(),
                       "network": network}, f)
        command = [UNSHARE, "--map-root-user", "--mount"]
        command += [] if network else ["--net"]
        command += [sys.executable, "-I", "-S", os.path.abspath(__file__), spec]
        with open(os.path.join(tmp, "output"), "w+b") as output:
            try:
                process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=output,
                    stderr=subprocess.STDOUT, pass_fds=[ready_write],
                    start_new_session=True)
            finally:
                os.close(ready_write)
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
            output.seek(max(0, output.seek(0, os.SEEK_END) - OUTPUT_TAIL))
            text = output.read().decode("utf-8", "replace")
    if not started:
        hint = ("\n\nThis system does not let ordinary users create namespaces. On Ubuntu, "
                "allow it\nwith: sudo sysctl kernel.apparmor_restrict_unprivileged_userns=0"
                if "Operation not permitted" in text or "Permission denied" in text else "")
        raise SandboxError("could not set up the sandbox:\n" + text.strip() + hint)
    return Result(code, text)


# ---- Everything below runs inside the new namespace. ----

MS_BIND, MS_REC = 0x1000, 0x4000
LIBC = ctypes.CDLL(None, use_errno=True)


def mount(*args):
    subprocess.run(["mount", *args], check=True)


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


def isolate(writable):
    roots = overlay_roots(writable)
    # Hold each real folder open: an outer overlay may hide an inner one.
    handles = [os.open(root, os.O_PATH) for root in roots]
    points = mount_points()

    def has_mount_inside(path):
        return any(point.startswith(path.rstrip("/") + "/") for point in points)

    mount("--make-rprivate", "/")
    mount("-o", "remount,bind,ro=recursive", "/")
    mount("-o", "remount,bind,rw", "/proc")
    mount("-t", "tmpfs", "tmpfs", "/dev/shm")
    layers = tempfile.mkdtemp(dir="/dev/shm")

    for root, handle in zip(roots, handles):
        real = f"/proc/self/fd/{handle}"
        if not has_mount_inside(root):
            overlay(real, root, layers)
            continue
        # The kernel refuses to overlay a folder with another mount inside it.
        # Start from an empty folder and bring each entry in separately.
        entries = list(os.scandir(real))
        mode = os.stat(real).st_mode & 0o7777
        syscall_mount("tmpfs", root, "tmpfs", 0, f"mode={mode:o}")
        for entry in entries:
            source, target = f"{real}/{entry.name}", os.path.join(root, entry.name)
            try:
                bring_in(entry, source, target, layers, has_mount_inside(target))
            except FileNotFoundError:
                # Shared folders are busy: another program just deleted this one.
                if os.path.isdir(target):
                    os.rmdir(target)
                elif os.path.lexists(target):
                    os.unlink(target)
    for handle in handles:
        os.close(handle)
    return roots


def bring_in(entry, source, target, layers, mount_inside):
    if entry.is_symlink():
        os.symlink(os.readlink(source), target)
    elif entry.is_dir():
        os.mkdir(target)
        try:
            if mount_inside:
                raise OSError
            overlay(source, target, layers)
        except OSError:  # a nested mount, or no permission: read-only view
            syscall_mount(source, target, None, MS_BIND | MS_REC)
    else:
        open(target, "w").close()
        syscall_mount(source, target, None, MS_BIND)


def overlay(lower, target, layers):
    layer = tempfile.mkdtemp(dir=layers)
    upper, work = os.path.join(layer, "upper"), os.path.join(layer, "work")
    os.mkdir(upper)
    os.mkdir(work)
    os.chmod(upper, os.stat(lower).st_mode & 0o7777)
    syscall_mount("overlay", target, "overlay", 0,
                  f"lowerdir={lower},upperdir={upper},workdir={work},userxattr")


def syscall_mount(source, target, kind, flags, options=None):
    """Call the kernel directly; starting /bin/mount for each folder is slow."""
    def text(value):
        return None if value is None else os.fsencode(value)
    if LIBC.mount(text(source), text(target), text(kind),
                  ctypes.c_ulong(flags), text(options)) != 0:
        error = ctypes.get_errno()
        raise OSError(error, f"mount: {os.strerror(error)}", target)


def apply(edits, roots):
    # Deletions first, in case a folder is being replaced by a file.
    for path, target in sorted(edits.items(), key=lambda e: e[1] is not None):
        folder = os.path.realpath(os.path.dirname(path))
        if not any((folder + "/").startswith(root + "/") for root in roots):
            raise RuntimeError(f"refusing to change {path}: it is outside the sandbox")
        # Remove rather than overwrite, so we never write through a symlink.
        if os.path.lexists(path):
            os.unlink(path)
        if path.endswith(".py"):
            remove_compiled(path)
        if target is None:
            # An empty folder left behind would still count as a Python package.
            while folder not in roots and os.path.isdir(folder) and not os.listdir(folder):
                os.rmdir(folder)
                folder = os.path.dirname(folder)
            continue
        source, executable = target
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(source, "rb") as f:
            data = zlib.decompress(f.read())
        with open(path, "wb") as f:
            f.write(data)
        os.chmod(path, 0o755 if executable else 0o644)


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
    import struct
    SIOCSIFFLAGS, IFF_UP = 0x8914, 1
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        fcntl.ioctl(s, SIOCSIFFLAGS, struct.pack("16sH14x", b"lo", IFF_UP))


def main():
    with open(sys.argv[1]) as f:
        spec = json.load(f)
    ready = spec["ready"]
    roots = isolate(spec["writable"])
    apply(spec["edits"], roots)
    if not spec["network"]:
        enable_loopback()
    os.chdir(spec["cwd"])  # step into the overlay; we were still beneath it
    os.write(ready, b"ok")
    os.close(ready)
    # Setting up needed us to look like root. Now become the real user again.
    os.execve(UNSHARE, ["unshare", "--user", f"--map-user={spec['uid']}",
                        f"--map-group={spec['gid']}", "--", *spec["argv"]],
              spec["env"])


if __name__ == "__main__":
    main()
