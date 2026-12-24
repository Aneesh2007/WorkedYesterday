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
examples, not as an independent test. It has not been tried on large projects.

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

It reruns your command several times. It protects against accidents, not against
malicious programs.

Without `--network`:

- File changes go to memory and are thrown away.
- The network is off, and local services such as PostgreSQL, Docker and D-Bus can't be
  reached through their socket files. The command also can't see or stop your other
  processes, open terminals and login keyring. Sockets and processes that the command
  creates itself work normally.
- **Not blocked:** hardware in `/dev` that your user may open, such as a serial port or
  a GPU, and connections between a virtual machine and its host (`AF_VSOCK`).
- A disk that doesn't allow overlays looks empty to the command.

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
