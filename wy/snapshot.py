"""Step 2, SNAPSHOT: save the inputs of a run, addressed by content hash like Git.

.wy/
  format           store version, and which key it was made with
  objects/ab/cd..  file contents, named by a keyed hash of those contents
  runs/<id>        one run: its result, and the hash of every input
  index            hashes of files that have not changed since we last looked

Everything except `format` is encrypted, with a key kept outside the project.
"""

import hashlib
import json
import os
import re
import stat
import time
import zlib

from . import crypto, packages, redact

MAX_STORED_SIZE = 5 * 1024 * 1024
MAX_PACKAGE_FILE = 64 * 1024 * 1024  # compiled libraries can be large
MAX_RUNS = 100      # clean up by itself once there are more runs than this
GRACE = 60 * 60     # never delete an object used this recently (seconds)

# Hashed, but not copied: only the operating system's package manager edits these.
SYSTEM_ROOTS = ("/usr/", "/lib", "/bin/", "/sbin/", "/opt/", "/snap/", "/nix/")

# Folders and names that change all the time, whatever the command does.
SHARED_ROOTS = ("/tmp/", "/var/tmp/", "/run/")
NOISY_NAME = re.compile(r"\.git|\.hg|\.svn|\.wy|__pycache__|\..*cache")

# These change on their own in every terminal, so they are never the cause.
NOISY_ENV = {"_", "SHLVL", "PWD", "OLDPWD", "COLUMNS", "LINES", "TERM",
             "WINDOWID", "WT_SESSION", "WT_PROFILE_ID", "WSL_INTEROP",
             "PS1", "PROMPT", "VIRTUAL_ENV_PROMPT"}


def source_of(path):
    """Map app/__pycache__/util.cpython-313.pyc back to app/util.py.

    On a cached import Python opens only the .pyc, and just checks the date on
    the .py. Without this mapping we would miss the file a person edits.
    """
    folder, name = os.path.split(path)
    if name.endswith(".pyc") and os.path.basename(folder) == "__pycache__":
        source = os.path.join(os.path.dirname(folder), name.split(".")[0] + ".py")
        return source if os.path.exists(source) else None
    return path


def kind_of(path):
    """"file", "folder" or "-> target" for a symbolic link. None if it is not there."""
    try:
        mode = os.lstat(path).st_mode
        return (f"-> {os.readlink(path)}" if stat.S_ISLNK(mode) else
                "folder" if stat.S_ISDIR(mode) else "file")
    except OSError:
        return None


def access_to(path):
    """What this user may do with a path, such as "rx"."""
    return "".join(letter for letter, flag in
                   (("r", os.R_OK), ("w", os.W_OK), ("x", os.X_OK)) if os.access(path, flag))


def place(path):
    """[kind, permission bits, access] of something the command did not read."""
    try:
        return [kind_of(path), stat.S_IMODE(os.lstat(path).st_mode), access_to(path)]
    except OSError:
        return None


def names_in(folder):
    """{name: kind} of what is in a folder, without caches. None if we cannot look."""
    try:
        names = os.listdir(folder)
    except OSError:
        return None
    return {name: kind_of(os.path.join(folder, name)) for name in names
            if not NOISY_NAME.fullmatch(name)}


def parents(path):
    while path != "/":
        path = os.path.dirname(path)
        yield path


def read_file(path):
    """Return (bytes, stat) for a regular file, or None."""
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode):
            return None
        with open(path, "rb") as f:
            return f.read(), info
    except OSError:
        return None


def hash_file(path):
    digest = hashlib.sha256()
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return None
        with open(path, "rb") as f:
            while chunk := f.read(1 << 20):  # never load a huge file whole
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


class StoreError(Exception):
    pass


class Store:
    def __init__(self, root):
        self.root = root
        self.dir = os.path.join(root, ".wy")
        self._index = None
        self._box = None

    @classmethod
    def locate(cls, start):
        """Use the nearest .wy folder above us, as Git does with .git."""
        folder = start
        while True:
            if os.path.isdir(os.path.join(folder, ".wy")):
                return cls(folder)
            parent = os.path.dirname(folder)
            if parent == folder:
                return cls(start)
            folder = parent

    def prepare(self):
        self.box  # refuse to add to a store that we cannot read
        os.makedirs(os.path.join(self.dir, "objects"), mode=0o700, exist_ok=True)
        os.makedirs(os.path.join(self.dir, "runs"), exist_ok=True)
        if os.path.islink(self.dir):
            raise StoreError(f"{self.dir} is a symbolic link. wy needs a folder of its own.")
        os.chmod(self.dir, 0o700)
        ignore = os.path.join(self.dir, ".gitignore")
        if not os.path.exists(ignore):
            with open(ignore, "w") as f:
                f.write("*\n")

    @property
    def box(self):
        """The encryption key, once we know that it fits this store."""
        if self._box is None:
            box = crypto.load_box()
            marker = os.path.join(self.dir, "format")
            expected = {"version": 2, "key": box.hash("check", b"")[:16]}
            try:
                with open(marker) as f:
                    found = json.load(f)
            except FileNotFoundError:
                if os.path.exists(os.path.join(self.dir, "objects")):
                    raise StoreError(
                        f"{self.dir} was made by an older wy, which did not encrypt "
                        "what it saved.\n     It may hold passwords in plain text. "
                        "Delete that folder and start again.")
                os.makedirs(self.dir, mode=0o700, exist_ok=True)
                self._write(marker, json.dumps(expected).encode())
                found = expected
            if found != expected:
                raise StoreError(f"{self.dir} was made with a different key or version of "
                                 f"wy (the key is {crypto.key_path()}).\n     If that key is "
                                 "gone, delete the .wy folder and start again.")
            self._box = box
        return self._box

    @staticmethod
    def _write(path, data):
        """Atomic: a reader sees the old file or the new one, never half of one."""
        draft = f"{path}.{os.getpid()}.tmp"
        with open(draft, "wb") as f:
            f.write(data)
        os.replace(draft, path)

    def _write_json(self, path, label, value):
        data = zlib.compress(json.dumps(value).encode(), 1)
        self._write(path, self.box.seal(data, label))

    def _read_json(self, path, label):
        with open(path, "rb") as f:
            return json.loads(zlib.decompress(self.box.open(f.read(), label)))

    def fingerprint(self, value):
        """A keyed hash. Plain SHA-256 of a short password can be guessed
        offline; without the key, guesses cannot even be checked."""
        return self.box.hash("value", os.fsencode(value))

    def object_path(self, digest):
        # Name the object by a keyed hash. A plain one would let anyone holding
        # the folder check whether a guessed password matches a file.
        name = self.box.hash("name", digest.encode())
        return os.path.join(self.dir, "objects", name[:2], name[2:])

    def put(self, data, digest):
        path = self.object_path(digest)
        if not self.freshen(digest):  # same content is only ever stored once
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self._write(path, self.box.seal(zlib.compress(data, 1), digest))

    def get(self, digest):
        try:
            with open(self.object_path(digest), "rb") as f:
                return zlib.decompress(self.box.open(f.read(), digest))
        except FileNotFoundError:
            return None

    def has(self, digest):
        return digest is not None and os.path.exists(self.object_path(digest))

    def freshen(self, digest):
        """Mark an object as in use. False if we do not have it."""
        try:
            os.utime(self.object_path(digest))
            return True
        except OSError:
            return False

    def add(self, path, keep_up_to=0):
        """Hash a file, storing its contents if it is at most keep_up_to bytes.

        Returns (hash, stat) or None. Like Git's index, this skips reading a
        file whose size, timestamps and inode are the same as last time.
        """
        try:
            info = os.stat(path)
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        keep = info.st_size <= keep_up_to
        state = [info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino]
        cached = self.index.get(path)
        if cached and cached[:4] == state and (not keep or self.freshen(cached[4])):
            return cached[4], info
        if keep:
            found = read_file(path)
            if found is None:
                return None
            digest = hashlib.sha256(found[0]).hexdigest()
            self.put(found[0], digest)
        else:
            digest = hash_file(path)
            if digest is None:
                return None
        # A file edited twice within one clock tick could look unchanged, so
        # only trust the timestamps of files that have been left alone a while.
        if info.st_ctime < time.time() - 2:
            self.index[path] = state + [digest]
        return digest, info

    @property
    def index(self):
        if self._index is None:
            try:
                self._index = self._read_json(os.path.join(self.dir, "index"), "index")
            except (OSError, ValueError, zlib.error, crypto.CryptoError):
                # Only a cache: without it we just read every file again.
                self._index = {}
        return self._index

    def save_index(self):
        self._write_json(os.path.join(self.dir, "index"), "index", self.index)

    def put_tree(self, paths):
        """Store a list of files as one object, like a Git tree."""
        tree = {}
        for path in sorted(paths):
            added = self.add(path, MAX_PACKAGE_FILE)
            if added:
                tree[path] = [added[0], bool(added[1].st_mode & 0o100)]
        data = json.dumps(tree, sort_keys=True).encode()
        digest = hashlib.sha256(data).hexdigest()
        self.put(data, digest)
        return digest

    def get_tree(self, digest):
        data = self.get(digest) if digest else None
        return json.loads(data) if data else None

    def save_run(self, run):
        self._write_json(os.path.join(self.dir, "runs", run["id"]), run["id"], run)

    def runs(self):
        """Every saved run, newest first."""
        folder = os.path.join(self.dir, "runs")
        names = sorted(os.listdir(folder), reverse=True) if os.path.isdir(folder) else []
        for name in names:
            if not name.endswith(".tmp"):
                yield self._read_json(os.path.join(folder, name), name)

    def clean(self, keep=5, grace=GRACE):
        """Forget old runs, then delete the objects that no run needs any more.

        Returns (runs deleted, objects deleted, bytes freed).
        """
        kept, counts, succeeded, dropped = [], {}, set(), 0
        for run in self.runs():  # newest first
            command = (tuple(run["argv"]), run["cwd"])
            counts[command] = counts.get(command, 0) + 1
            # Always keep the last success: it is what failures compare with.
            last_success = run["exit_code"] == 0 and command not in succeeded
            if last_success:
                succeeded.add(command)
            if last_success or counts[command] <= keep:
                kept.append(run)
            else:
                os.unlink(os.path.join(self.dir, "runs", run["id"]))
                dropped += 1

        # Mark: collect everything the remaining runs refer to.
        needed = set()
        for run in kept:
            needed.update(run["env"].values())
            needed.update(entry["hash"] for entry in run["files"].values())
            for tree in run.get("trees", {}).values():
                if tree not in needed:
                    needed.add(tree)
                    needed.update(digest for digest, _ in (self.get_tree(tree) or {}).values())

        # Sweep: delete the rest, unless another wy may be using it right now.
        needed_paths = {self.object_path(digest) for digest in needed}
        deleted = freed = 0
        for folder, _, names in os.walk(os.path.join(self.dir, "objects")):
            for name in names:
                path = os.path.join(folder, name)
                info = os.stat(path)
                if (path not in needed_paths
                        and info.st_mtime <= time.time() - grace):
                    os.unlink(path)
                    deleted, freed = deleted + 1, freed + info.st_size
        return dropped, deleted, freed

    def last_success(self, argv, cwd):
        return next((r for r in self.runs() if r["exit_code"] == 0
                     and r["argv"] == argv and r["cwd"] == cwd), None)


def empty_input():
    """Did the command get nothing to read, just like in an experiment?"""
    try:
        return os.path.samestat(os.fstat(0), os.stat(os.devnull))
    except OSError:  # no standard input at all
        return False


def take(store, argv, trace, duration, previous=None):
    """Turn a Trace into a saved run."""
    store.prepare()
    finished = time.time()
    run = {
        "id": time.strftime("%Y%m%d-%H%M%S", time.localtime(finished))
              + f"-{time.time_ns() % 10**9:09d}",
        "argv": argv,
        "cwd": os.getcwd(),
        "exit_code": trace.exit_code,
        "empty_input": empty_input(),
        "services": sorted(trace.services),
        "wrote_in": sorted(trace.wrote_in),
        "written": sorted(p for p in trace.writes if os.path.lexists(p)),
        "finished": finished,
        "duration": duration,
        "env": save_env(store),
        **describe(store, trace, previous),
    }
    # We hash each file after the run. One that someone edited meanwhile may differ from
    # what the command read.
    run["unsure"] = sorted(
        path for path, entry in run["files"].items() if entry.get("project")
        and entry["mtime"] > (finished - duration) * 1e9 and path not in trace.writes)
    store.save_index()
    store.save_run(run)
    if len(os.listdir(os.path.join(store.dir, "runs"))) > MAX_RUNS:
        store.clean()
    return run


def save_env(store):
    saved = {}
    for name, value in os.environ.items():
        if name in NOISY_ENV:
            continue
        # Filed under its fingerprint, so that a run can find the value again.
        saved[name] = store.fingerprint(value)
        store.put(os.fsencode(value), saved[name])
    return saved


def describe(store, trace, previous=None):
    """The state on disk, right now, of everything a trace touched."""
    dirs = set(packages.site_dirs(trace.reads | trace.missing))
    dirs.update(previous["site_dirs"] if previous else [])
    versions, owners, homes = packages.scan(sorted(dirs), trace.reads)

    files = {}
    for traced_path in sorted(trace.reads):
        path = source_of(traced_path)
        if path is None or path in files:
            continue
        in_project = path.startswith(store.root + os.sep)
        project_file = in_project and not packages.SITE_DIR.match(path)
        # Leave personal keys such as ~/.ssh/id_rsa alone. If the home folder itself
        # is the project, a file such as ~/.netrc is still personal.
        real = os.path.realpath(path)
        personal = redact.is_personal(path) or redact.is_personal(real) or (
            redact.is_secret_file(path) and not (
                project_file and store.root != os.path.expanduser("~")))
        copy = path not in owners and not personal and (
            project_file or not path.startswith(SYSTEM_ROOTS))
        added = store.add(path, MAX_STORED_SIZE if copy else 0)
        if added is None:
            continue  # a folder, a socket, or already deleted
        digest, info = added
        entry = {"hash": digest, "ctime": info.st_ctime,
                 "mode": stat.S_IMODE(info.st_mode), "access": access_to(path),
                 "mtime": info.st_mtime_ns}
        if real != path:
            entry["real"] = real
        if personal:
            entry["personal"] = True
        if path in owners:
            entry["package"] = owners[path]
        if path in trace.programs:
            entry["program"] = True
        # Test the mapped path: Python rewriting a stale .pyc does not mean the
        # command edited the .py source.
        if path in trace.modified_inputs:
            entry["self_modified"] = True
        if project_file:
            entry["project"] = True
        files[path] = entry

    # What the command noticed without reading it: names in the folders it listed,
    # and whether paths exist and may be used.
    def noticeable(path):
        inside = path.startswith(store.root + os.sep) or path == store.root
        return not (path.startswith(SYSTEM_ROOTS) or packages.SITE_DIR.match(path)
                    or (path.startswith(SHARED_ROOTS) and not inside)
                    or any(map(NOISY_NAME.fullmatch, path.split(os.sep))))

    listed = set(filter(noticeable, trace.listed))
    places = {*listed, *filter(noticeable, trace.found | trace.writes),
              *(path for path in files if os.path.islink(path) and noticeable(path))}
    # What else is in the project's folders? The command did not ask, so a change here
    # is no suspect, but it tells us later whether a file is really new.
    beside = {folder for path in files if path.startswith(store.root + os.sep)
              and noticeable(path) for folder in parents(path)
              if (folder + os.sep).startswith(store.root + os.sep)}
    for path in [*filter(noticeable, files), *places]:
        places.update(parents(path))

    # Save every file of each package in use, not only the ones that were
    # opened: undoing an upgrade means putting the whole old package back.
    in_use = {f["package"] for f in files.values() if "package" in f}
    in_use.update(previous.get("trees", {}) if previous else [])
    contents = {}
    for path, name in owners.items():
        if name in in_use and not path.endswith(".pyc"):
            contents.setdefault(name, []).append(path)

    return {
        "files": files,
        # Leave out paths the command went on to create for itself.
        "missing": sorted(p for p in trace.missing if not os.path.lexists(p)),
        "listed": {path: names for path in listed
                   if (names := names_in(path)) is not None},
        "beside": {path: sorted(names_in(path) or ()) for path in beside - listed},
        "places": {path: found for path in places if (found := place(path))},
        "packages": versions,
        "package_homes": homes,
        "trees": {name: store.put_tree(paths) for name, paths in contents.items()},
        "site_dirs": sorted(dirs),
    }
