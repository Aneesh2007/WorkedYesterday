# WorkedYesterday (`wy`)

Your command passed yesterday, fails today, and `git diff` is empty. `wy`
remembers what the command used when it last passed, then finds which change broke
it by undoing changes in a sandbox and rerunning the command.

```
$ wy run venv/bin/python shop.py
TypeError: add_tax() takes 1 positional argument but 2 were given

[wy] FAILED (exit code 1). Last success: 2026-12-23 17:37:52
[wy] 3 change(s) since then. Suspects, most likely first (not yet proven):

  1. package pricelib: 1.4.0 -> 2.0.0
     why: this command loads it

  Probably unrelated: EDITOR_THEME, colorlib
```

```
$ wy prove
[wy] PROVEN CAUSE
       package pricelib: 1.4.0 -> 2.0.0
     leads to: TypeError: add_tax() takes 1 positional argument but 2 were given

     Proof: undoing only this makes the command pass.

[wy] 8 test runs in 0.8s, 2 change(s) tested.
```

This is a prototype. It needs:

- **Linux with kernel 6.6 or newer** for `wy prove`. Check yours with `uname -r`. Ubuntu
  24.04, Debian 13 and an up-to-date WSL 2 have one. Ubuntu 22.04 works with its newer
  6.8 kernel, but not with the 5.15 kernel it first shipped with.
- Python 3.9 or newer, `strace` and OpenSSL 3.
- Permission to create user namespaces. Ubuntu blocks this by default, and `wy`
  shows the command that allows it.

## Install

In Linux or WSL. Keep it on the Linux disk; `/mnt/c` is slow.

```
sudo apt install git python3 strace
git clone https://github.com/Aneesh2007/WorkedYesterday.git ~/wy
mkdir -p ~/.local/bin && ln -s ~/wy/bin/wy ~/.local/bin/wy
```

Open a new terminal, so that `~/.local/bin` is on your `PATH`, and check it:

```
mkdir ~/wy-try && cd ~/wy-try && echo good > conf
wy run grep good conf
echo evil > conf
wy run grep good conf
wy prove
```

The last command should name `file conf: modified` as the proven cause. If it can't
create namespaces, it prints the command that allows them.

To install `wy` into a virtual environment instead of making the link, run
`pip install .` in `~/wy`.

## Does it work?

| Test | Cause proven | First guess right |
|---|---|---|
| 5 real upgrades that broke Flask, Starlette, Typer, Pydantic 1 and urllib3 1 code | 5 of 5 | 4 of 5 |
| 50 small generated projects, each with 3 to 40 harmless changes | 50 of 50 | 3 of 50 |

The tool was improved while looking at the five real cases, so treat them as
examples, not as an independent test.

### 15 upgrades it had never seen

These were picked from changelogs and public issues. The expected answers were checked by
undoing packages by hand, and committed before `wy` ran on any case. Each case ran once. **14 of 15 answers were right**, and
the first guess was right in 11. The median proof took 8 test runs and 7.4 seconds.

| What broke | Cause | Source | First guess right | Proven exactly |
|---|---|---|---|---|
| passlib | bcrypt 4.3 -> 5.0 | [source](https://github.com/pypiserver/pypiserver/issues/668) | right | yes |
| docker client | requests 2.31 -> 2.32 | [source](https://github.com/docker/docker-py/issues/3256) | wrong | yes |
| fs | setuptools 81 -> 82 | [source](https://github.com/openedx/openedx-platform/issues/38068) | wrong | yes |
| expected text | Babel 2.11 -> 2.12 | [source](https://github.com/python-babel/babel/pull/951) | right | yes |
| S3 upload headers | botocore 1.35 -> 1.36 | [source](https://github.com/boto/boto3/issues/4392) | wrong | **no**, see below |
| time spans | marshmallow 3.26 -> 4.0 | [source](https://marshmallow.readthedocs.io/en/latest/changelog.html) | right | yes |
| Django dates | Django 4.2 -> 5.0 | [source](https://docs.djangoproject.com/en/5.0/releases/5.0/) | right | yes |
| login tokens | PyJWT 1.7 -> 2.8 | [source](https://pyjwt.readthedocs.io/en/stable/changelog.html) | right | yes |
| fake S3 in tests | moto 4.2 -> 5.0 | [source](https://github.com/getmoto/moto/blob/master/CHANGELOG.md) | right | yes |
| pytest-lazy-fixture | pytest 7.4 -> 8.4 | [source](https://github.com/TvoroG/pytest-lazy-fixture/issues/65) | right | yes |
| async tests | pytest-asyncio 0.26 -> 1.0 | [source](https://pytest-asyncio.readthedocs.io/en/latest/reference/changelog.html) | wrong | yes |
| code style check | flake8 6.0 -> 6.1 **and** pycodestyle 2.10 -> 2.11 | [source](https://pycodestyle.pycqa.org/en/latest/developer.html) | right | yes |
| own Pylint rule | pylint 2.17 -> 3.0 **and** astroid 2.15 -> 3.0 | [source](https://github.com/pylint-dev/astroid/blob/main/ChangeLog) | right | yes |
| test certificates | cryptography 37 -> 43 **and** pyOpenSSL 22 -> 24.2 | [source](https://github.com/pyca/cryptography/blob/main/CHANGELOG.rst) | right | yes |
| page templates | starlette 0.50 -> 1.0 **and** fastapi 0.128 -> 0.135 | [source](https://github.com/Kludex/starlette/blob/1.0.0/docs/release-notes.md) | right | yes |

**The miss.** botocore 1.36 sends an extra header, and `wy` proved that. It then named
s3transfer 0.11 as a second cause. That package is innocent: it only has to go back too,
because it can't run with the old botocore. Following the advice repairs the test, but
"cause" is the wrong word for it.

**What this doesn't show.** Each case is a small test with 7 to 13 changes, and every one
is a Python package upgrade tested by pytest on one machine. `wy` has not been tried on
large projects. The cases are in `bench/unseen.json`, and the complete first output is in
`bench/unseen-first-run.txt`.

## Use

```
wy run <command...>   run a command, remember its inputs, explain a failure
wy prove [--network]  rerun the last failure in a sandbox to prove its cause
wy log                list recorded runs and proven causes
wy show               summarise what the latest run depended on
wy clean              forget old runs and free the space they used
```

Run a command through `wy` while it works, so there is a success to compare with.

## Develop

```
bash demo/demo.sh     break a sample project and diagnose it (offline)
bash tests/run.sh     run all tests
python3 bench/bench.py          break 50 projects and measure (about a minute)
python3 bench/real.py --download, then without it: five real broken upgrades
python3 bench/unseen.py --download, then without it: the 15 unseen ones
python3 demo/ddmin_steps.py BG  watch the search algorithm step by step
```

New here? Start with [LEARN.md](LEARN.md).

## What is stored

`wy` saves the files your command reads, the packages it loads and your environment
variables, including `.env` and passwords, because proving a cause means putting old
values back. All of it stays in `.wy/` in your project, **encrypted** with
AES-256-GCM. The key is in `~/.local/share/wy/key`, outside the project.

- A `.wy` folder that is copied or published by accident can't be read. Someone who
  can already read your home folder can read both.
- If you lose the key, delete `.wy` and record again.
- Personal keys are never copied: files outside the project that look like keys, and
  everything in folders such as `~/.ssh`, `~/.aws`, `~/.kube` and `~/.docker`.
- The list of files a command uses is kept in a nameless temporary file while it runs,
  so nothing readable is left behind.

When `wy` shows what changed, it hides the values in any file that looks as if it
holds secrets. It also hides passwords in command lines and in error messages. This is
a guess and can miss some, such as `connect("bob", "x")` or an unusual option like
`app -pSECRET`, so look before you share output. Your own command's output is shown
unchanged.

## How safe is `wy prove`?

It reruns your command several times, with empty input. If your program asks a question
with Python's `input()`, `wy` can't answer it, so put the answer inside the command:
`wy run sh -c 'echo 10 | python3 app.py'`. Other programs that wait for typing may fail
without a clear reason. The same advice works for them.

It protects against accidents, not
against malicious programs.

Without `--network`:

- File changes go to memory and are thrown away.
- The network is off, and local services such as PostgreSQL, Docker and D-Bus can't be
  reached through their socket files. The command also can't see or stop your other
  processes, open terminals and login keyring. Sockets and processes that the command
  creates itself work normally.
- **Not blocked:** hardware in `/dev` that your user may open, such as a serial port or
  a GPU, and connections between a virtual machine and its host (`AF_VSOCK`).
- A disk that doesn't allow overlays looks empty to the command.
- A proof can be wrong if the sandbox itself makes the command fail, with the same exit
  code and without saying why. An example is a command that looks for another running
  program. Check that the "leads to" line shows the error that you saw.

Under WSL, reruns never start Windows programs, because no Linux sandbox can hold them.

With `--network`, reruns can reach the internet and most local services, so they
**can change a real database**. Use it only if running the command several times is
harmless. Sockets in your home folder, the project and `/tmp` stay blocked.

## Future work

None of this is built.

- **macOS.** It has no `strace`, overlays or namespaces, so recording and the sandbox
  would both need a different design.
- **Other package managers**, such as npm, Cargo and apt. `wy` understands only Python
  packages. For the rest it sees separate files.
- **An editor extension** that shows the proven cause beside the failing line.
