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
MAX_MESSAGE = 2000
COMPARED = 1000  # lines of a changed file

SECRET_WORD = re.compile(  # but not passlib, tokenizers or author
    r"pass(?!lib|eng|iv|age|ed\b|es\b|ing\b|thr)|pwd|(?<![a-z])pw\b|secret|token(?!iz)|cred"
    r"|auth(?!or(?!iz))|jwt|cookie(?!cutter)|session|dsn|private|signature"
    r"|bearer|salt|webhook|conn(?:ect\w{0,9})?.?str|keys?\b|key_", re.I)
# Variables of the desktop that sound secret and hold ordinary words such as "user".
HARMLESS_VARIABLE = re.compile(r"XDG_\w+|DESKTOP_SESSION|SESSION_MANAGER|(?:OLD)?PWD|\w+_SOCK")

SECRET_FILES = [".env*", "*.env", "*.pem", "*.key", "id_*", "*credential*",
                "*secret*", ".netrc", ".pypirc", ".npmrc", ".pgpass", ".htpasswd",
                ".my.cnf", ".mylogin.cnf", ".s3cfg", ".boto", "rclone.conf"]
SECRET_FILE_WORD = re.compile(r"(?:^|[._-])(?:pass(?:word|wd)?s?|tokens?|pwd)(?:[._-]|$)", re.I)
# Folders in a home folder where programs keep their keys.
PERSONAL_FOLDER = re.compile(r"/\.(?:ssh|gnupg|aws|kube|docker|azure|password-store"
                             r"|kaggle|composer|local/share/keyrings"
                             r"|config/(?:gh|gcloud|hub|rclone|sops|composer))/")

# Values that give themselves away, whatever they are called.
PASSWORD_IN_URL = re.compile(r"(://)(?:[^/\s]{0,300}|[^/\s:@]{1,200}:(?!\d+/)[^\s\"']{0,300})@")
SECRET_VALUE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"            # AWS
    r"|\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}"  # GitHub
    r"|\bsk[-_]\w[\w-]{15,}|\bxox[abeprs]-[\w-]{10,}"  # Stripe and others, Slack
    r"|\beyJ[\w-]{10,}\.[\w.-]+")                 # JSON web tokens
LONG_VALUE = re.compile(r"[\w+/=-]{20,}")
# Options that hold a password although their name does not say so.
TOOL_PASSWORD = re.compile(
    r"(\bcurl\b.{0,200}?\s(?:-[uU]\s*|-\w{1,9}[uU]\s+|--(?:proxy-)?user[\s=]\s*)"
    r"|\b(?:mysql|mariadb)\w*\b.{0,200}?\s-p\s*|\bsshpass\b.{0,200}?\s-p\s*"
    r"|\bredis-cli\b.{0,200}?\s-a\s*|\blogin\b.{0,200}?\s-p\s*"
    r"|\bldap\w{1,20}\b.{0,200}?\s-w\s*)([^\s-]\S*)")
AUTHORIZATION = re.compile(r"(authorization[\"']?\s*[:=,]?\s*[\"']?(?:\w+\s+)?)([^\s\"']+)", re.I)

# In source code a secret has to be written as a quoted string. Everywhere else
# (ini, yaml, json, shell, csv, unknown types) it can be any bare word.
CODE = {".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".jsx", ".tsx", ".java", ".kt",
        ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".go", ".rs", ".swift", ".scala"}
STRING = re.compile(r"""(["'`])((?:(?!\1)[^\\]|\\.)+)\1""")

ASSIGNED = re.compile(r"""["']?([A-Za-z_][\w.\- ]*?)["']?\s*(?:=>|:=|[:=])\s*(.*)$""")


# The value beside a telling name: name = value, "name": "value", --name value.
SECRET_NAME = rf"(?<![\w.-])[\w.-]*(?:{SECRET_WORD.pattern})[\w.-]*"
QUOTED_OR_WORD = r"""("[^"]*"|'[^']*'|[^\s;)}\]]+)"""
NAMED_VALUE = re.compile(rf"({SECRET_NAME}[\"']?\s*(?:=>|:=|[:=])\s*){QUOTED_OR_WORD}", re.I)
NAMED_OPTION = re.compile(rf"(\s-[\w-]*(?:{SECRET_WORD.pattern})[\w-]*\s+){QUOTED_OR_WORD}", re.I)
NAME_THEN_VALUE = re.compile(rf"{SECRET_NAME}[\"']?\s+(?:value=)?{QUOTED_OR_WORD}", re.I)


def is_personal(path):
    return bool(PERSONAL_FOLDER.search(path))


def is_secret_file(path):
    folder, name = os.path.split(path.lower())
    if any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_FILES) or is_personal(path):
        return True
    return os.path.splitext(name)[1] not in CODE and bool(
        SECRET_FILE_WORD.search(name) or os.path.basename(folder) in ("secrets", ".secrets"))


def looks_random(value):
    """Is this a key, and not a long name or path? Names are made of whole words,
    while in random text letters, capitals and digits keep changing places."""
    if not (re.search(r"\d", value) and re.search(r"[A-Za-z]", value)):
        return False
    if "/" in value and any(len(part) >= 20 and looks_random(part)
                            for part in value.split("/")):
        return True
    if value.startswith("/") and value.count("/") > 2:
        return False  # a path; only a long name in it could be a key
    pieces = re.findall(r"[A-Z]?[a-z]+|[A-Z]+|\d+", value)
    return sum(map(len, pieces)) < 2.9 * len(pieces)


def holds_key(text):
    return bool(SECRET_VALUE.search(text)
                or any(map(looks_random, LONG_VALUE.findall(text))))


def holds_secrets(path, text):
    """Could any part of this file be a secret?

    The answer covers the whole file, not one line, because a value can be on a
    different line from its name: a yaml list, or a csv column.
    """
    if (is_secret_file(path) or PASSWORD_IN_URL.search(text) or TOOL_PASSWORD.search(text)
            or holds_key(text)):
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
    # Comparing takes longer and longer for long files, and we show only a few lines.
    start = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    same = next((i for i, (x, y) in enumerate(zip(a[:start - 1:-1], b[:start - 1:-1]))
                 if x != y), min(len(a), len(b)) - start) if start else 0
    old_part, new_part = a[start:len(a) - same], b[start:len(b) - same]
    cut = max(len(old_part), len(new_part)) > COMPARED
    steps = difflib.SequenceMatcher(
        None, old_part[:COMPARED], new_part[:COMPARED], False).get_opcodes()
    if cut and len(steps) > 1 and steps[-1][0] != "equal":
        steps.pop()  # only the place where we cut, not a real difference
    for tag, *ends in steps:
        a1, a2, b1, b2 = (start + end for end in ends)
        if tag == "equal":
            continue
        if not hide:
            shown += ["-" + line for line in a[a1:a2]] + ["+" + line for line in b[b1:b2]]
            continue
        removed, added = a[a1:a2], b[b1:b2]
        for offset, line in enumerate(added):
            verb = "changed" if offset < len(removed) else "added"
            shown.append(f"line {b1 + offset + 1}: {_name(path, line)}{verb}")
        for offset, line in enumerate(removed[len(added):]):
            shown.append(f"old line {a1 + len(added) + offset + 1}: {_name(path, line)}removed")
    extra = len(shown) - limit
    shown = shown[:limit] + ([f"... {'' if cut else f'{extra} '}more changed lines"]
                             if extra > 0 else [])
    if hide and shown:
        shown.append("(values hidden: this file may hold secrets)")
    return shown


def _name(path, line):
    """The name of a setting, if we can be sure that it is one."""
    match = ASSIGNED.match(line.strip().replace("export ", "", 1))
    if not match or holds_key(match.group(1)) or any(
            len(word) >= 12 and looks_random(word) for word in match.group(1).split()):
        return ""
    if SECRET_FILE_WORD.search(os.path.basename(path)) and not SECRET_WORD.search(match.group(1)):
        return ""  # password.txt holds no settings, so this may be half a password
    return match.group(1) + " "


def secret_values(path, text):
    """The literal secrets in a file, so that they can be cut from other text."""
    values, listed_under = set(), None
    code = os.path.splitext(path)[1].lower() in CODE
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip())
        line = line.strip()
        if listed_under is not None and line:  # yaml: the values follow on their own lines
            if indent > listed_under or line.startswith("- "):
                values.add(line[2:] if line.startswith("- ") else line)
                continue
            listed_under = None
        assigned = ASSIGNED.match(line)
        if not SECRET_WORD.search(line):
            # In a file full of secrets even a plain name may have one, but values
            # such as "test" or 8000 would only cut holes in ordinary messages.
            if os.path.basename(path) in (".pgpass", ".htpasswd"):
                values.add(line.rsplit(":", 1)[-1])
            elif is_secret_file(path):
                value = assigned.group(2) if assigned else line
                if len(value) >= 6 and re.search(r"\d", value) and re.search(r"[A-Za-z]", value):
                    values.add(value)
            continue
        if code:
            values.update(value for _, value in NAMED_VALUE.findall(line) if value[0] in "\"'")
            continue
        if re.search(r"^[^<]*:\s*[|>]?[+-]?$", line):
            listed_under = indent
            continue
        if "value=" in line:  # xml: <add key="Password" value="...">
            values.update(NAME_THEN_VALUE.findall(line))
            continue
        values.update(value for _, value in NAMED_VALUE.findall(line))
        values.update(m.group(2) for m in TOOL_PASSWORD.finditer(line))
        if assigned and SECRET_WORD.search(assigned.group(1)):
            values.add(re.sub(r"\s+[#;].*$", "", assigned.group(2)).rstrip(",;"))
        elif not assigned or len(line.split()) <= 3:
            values.update(NAME_THEN_VALUE.findall(line))
    values = {value.strip("\"'") for value in values}
    return {v for v in values if len(v) >= 4 and v.lower() not in ("true", "false", "none", "null")
            and not v.startswith(("{", "["))}


def text(value, secrets=()):
    """Cut anything that looks like a secret out of a message."""
    if len(value) > MAX_MESSAGE:
        value = value[:MAX_MESSAGE] + "..."
    for secret in sorted(secrets, key=len, reverse=True):
        # A short one such as "test" could be part of a harmless name, like test_app.
        edge = r"(?<![\w-])", r"(?![\w-])"
        before, after = edge if len(secret) < 8 else ("", "")
        value = re.sub(before + re.escape(secret) + after, HIDDEN, value)
    value = PASSWORD_IN_URL.sub(rf"\1{HIDDEN}@", value)
    value = SECRET_VALUE.sub(HIDDEN, value)
    value = LONG_VALUE.sub(lambda m: HIDDEN if looks_random(m.group()) else m.group(), value)
    value = AUTHORIZATION.sub(rf"\1{HIDDEN}", value)
    value = TOOL_PASSWORD.sub(rf"\1{HIDDEN}", value)
    value = NAMED_OPTION.sub(rf"\1{HIDDEN}", " " + value)[1:]

    def assignment(match):
        # "TokenError: message" names an exception, not a token.
        if re.search(r"(?:Error|Exception|Warning)\W*$", match.group(1)):
            return match.group(0)
        return match.group(1) + HIDDEN
    return NAMED_VALUE.sub(assignment, value)


def arguments(argv):
    """The secrets among the arguments of a command."""
    found, follows = set(), False
    for arg in argv:
        if follows:
            found.add(arg)
        named = re.match(rf"{SECRET_NAME}=(.+)$", arg, re.I | re.S)
        if named:
            found.add(named.group(1))
        follows = (arg.startswith("-") and "=" not in arg and bool(SECRET_WORD.search(arg)))
    found.update(m.group(2) for m in TOOL_PASSWORD.finditer(" ".join(argv)))
    return {value for value in found if len(value) >= 4}


def command(argv):
    """A command line that is safe to show: --password x becomes --password ***."""
    secrets = arguments(argv)
    parts = []
    for arg in argv:
        shown = text(arg, secrets)
        parts.append(shown if HIDDEN in shown and " " not in shown else shlex.quote(shown))
    return TOOL_PASSWORD.sub(rf"\1{HIDDEN}", " ".join(parts))
