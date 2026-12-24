"""Decide what is safe to print. When in doubt, hide it.

Nothing here protects stored data: the store encrypts everything, whatever it
looks like. This module only stops secrets from reaching the screen, where they
could end up in a screenshot, a CI log or a bug report.
"""

import difflib
import fnmatch
import os
import re
import shlex

HIDDEN = "***"

SECRET_WORD = re.compile(
    r"pass|pwd|secret|token|cred|auth(?!or)|cookie|session|dsn|private|signature"
    r"|bearer|salt|webhook|conn\w*.?str|key\b|key_", re.I)

SECRET_FILES = [".env*", "*.env", "*.pem", "*.key", "id_*", "*credential*",
                "*secret*", ".netrc", ".pypirc", ".npmrc", ".pgpass", ".htpasswd"]

# Values that give themselves away, whatever they are called.
PASSWORD_IN_URL = re.compile(r"(://)[^/\s@]*@")
SECRET_VALUE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"            # AWS
    r"|\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}"  # GitHub
    r"|\bsk[-_]\w[\w-]{15,}|\bxox[abeprs]-[\w-]{10,}"  # Stripe and others, Slack
    r"|\beyJ[\w-]{10,}\.[\w.-]+"                  # JSON web tokens
    # Anything long that mixes letters and digits, such as a random key.
    r"|(?<![\w+/=-])(?=[\w+/=-]*\d)(?=[\w+/=-]*[A-Za-z])[\w+/=-]{24,}")

# In source code a secret has to be written as a quoted string. Everywhere else
# (ini, yaml, json, shell, csv, unknown types) it can be any bare word.
CODE = {".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".java", ".kt",
        ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".go", ".rs", ".swift", ".scala"}
STRING = re.compile(r"""(["'`])((?:(?!\1)[^\\]|\\.)+)\1""")

ASSIGNED = re.compile(r"""["']?([A-Za-z_][\w.\- ]*?)["']?\s*(?:=>|:=|[:=])\s*(.*)$""")


def is_secret_file(path):
    name = os.path.basename(path).lower()
    return any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_FILES)


def holds_secrets(path, text):
    """Could any part of this file be a secret?

    The answer covers the whole file, not one line, because a value can be on a
    different line from its name: a yaml list, or a csv column.
    """
    if is_secret_file(path) or PASSWORD_IN_URL.search(text) or SECRET_VALUE.search(text):
        return True
    if os.path.splitext(path)[1].lower() not in CODE:
        return bool(SECRET_WORD.search(text))
    lines = text.splitlines()
    return any(SECRET_WORD.search(line) and STRING.search(line + "\n" + following)
               for line, following in zip(lines, lines[1:] + [""]))


def diff(path, old, new, limit=8):
    """The lines that changed, or only their names if the file may hold secrets."""
    a, b = old.splitlines(), new.splitlines()
    hide = holds_secrets(path, old) or holds_secrets(path, new)
    shown = []
    for tag, a1, a2, b1, b2 in difflib.SequenceMatcher(None, a, b, False).get_opcodes():
        if tag == "equal":
            continue
        if not hide:
            shown += ["-" + line for line in a[a1:a2]] + ["+" + line for line in b[b1:b2]]
            continue
        removed, added = a[a1:a2], b[b1:b2]
        for offset, line in enumerate(added):
            verb = "changed" if offset < len(removed) else "added"
            shown.append(f"line {b1 + offset + 1}: {_name(line)}{verb}")
        for offset, line in enumerate(removed[len(added):]):
            shown.append(f"old line {a1 + len(added) + offset + 1}: {_name(line)}removed")
    extra = len(shown) - limit
    shown = shown[:limit] + ([f"... {extra} more changed lines"] if extra > 0 else [])
    if hide and shown:
        shown.append("(values hidden: this file may hold secrets)")
    return shown


def _name(line):
    match = ASSIGNED.match(line.strip().replace("export ", "", 1))
    if not match or SECRET_VALUE.search(match.group(1)):
        return ""
    return match.group(1) + " "


def secret_values(path, text):
    """The literal secrets in a file, so that they can be cut from other text."""
    values = set()
    for line in text.splitlines():
        if not (SECRET_WORD.search(line) or is_secret_file(path)):
            continue
        values.update(value for _, value in STRING.findall(line))
        match = ASSIGNED.match(line.strip())
        if match:
            values.add(match.group(2).strip().strip("\"',;"))
    return {v for v in values if len(v) >= 4 and v.lower() not in ("true", "false", "none", "null")}


def text(value, secrets=()):
    """Cut anything that looks like a secret out of a message."""
    for secret in sorted(secrets, key=len, reverse=True):
        value = value.replace(secret, HIDDEN)
    value = PASSWORD_IN_URL.sub(rf"\1{HIDDEN}@", value)
    value = SECRET_VALUE.sub(HIDDEN, value)

    def assignment(match):
        # "TokenError: message" names an exception, not a token.
        if re.search(r"(?:Error|Exception|Warning)$", match.group(1)):
            return match.group(0)
        return match.group(1) + match.group(2) + HIDDEN
    return re.sub(rf"([\w.-]*(?:{SECRET_WORD.pattern})[\w.-]*)([\"']?\s*[=:]\s*)"
                  r"""("[^"]*"|'[^']*'|[^\s,;)]+)""", assignment, value, flags=re.I)


def command(argv):
    """A command line that is safe to show: --password x becomes --password ***."""
    parts, hide_next = [], False
    for arg in argv:
        shown = HIDDEN if hide_next else text(arg)
        hide_next = (arg.startswith("-") and "=" not in arg
                     and bool(SECRET_WORD.search(arg)))
        parts.append(shown if HIDDEN in shown and " " not in shown else shlex.quote(shown))
    return " ".join(parts)
