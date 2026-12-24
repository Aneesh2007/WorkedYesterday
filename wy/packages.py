"""Find installed Python packages, and which package each file belongs to.

pip leaves a <name>-<version>.dist-info folder beside every package:
    METADATA  has the name and version
    RECORD    lists every file that was installed
Reading those means we never have to start the project's own Python.
"""

import csv
import os
import re

SITE_DIR = re.compile(r"^(.*?/(?:site|dist)-packages)(?:/|$)")


def site_dirs(paths):
    """The site-packages folders that a set of traced paths passed through."""
    return sorted({m.group(1) for m in map(SITE_DIR.match, paths) if m})


def scan(dirs, used=()):
    """Return ({package: version}, {file path: package}, {package: its .dist-info}).

    Two folders can hold the same package. The one with a `used` file counts.
    """
    versions, owners, places, loaded = {}, {}, {}, set()
    for site in dirs:
        try:
            entries = sorted(os.listdir(site))
        except OSError:
            continue
        for entry in entries:
            if not entry.endswith(".dist-info"):
                continue
            info = os.path.join(site, entry)
            name, version = _metadata(info)
            if not name:
                continue
            files = [os.path.normpath(os.path.join(site, path)) for path in _record(info)]
            owners.update(dict.fromkeys(files, name))
            in_use = name not in loaded and any(path in used for path in files)
            if name not in versions or in_use:
                versions[name], places[name] = version, info
            if in_use:
                loaded.add(name)
    return versions, owners, places


def _metadata(info):
    name = version = None
    try:
        with open(os.path.join(info, "METADATA"), encoding="utf-8",
                  errors="replace") as lines:
            for line in lines:
                if not line.strip():
                    break  # headers end at the first blank line
                if line.startswith("Name:"):
                    # PEP 503: My_Package and my-package are the same project
                    name = re.sub(r"[-_.]+", "-", line[5:].strip()).lower()
                elif line.startswith("Version:"):
                    version = line[8:].strip()
    except OSError:
        pass
    return name, version


def _record(info):
    try:
        with open(os.path.join(info, "RECORD"), encoding="utf-8", newline="") as f:
            return [row[0] for row in csv.reader(f) if row]
    except OSError:
        return []
