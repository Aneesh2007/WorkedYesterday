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

This is a prototype. It needs Linux 5.12 or newer (or WSL 2), Python 3.8 or newer,
`strace`, and permission to create user namespaces.

## Install

In Linux or WSL. Keep it on the Linux disk; `/mnt/c` is slow.

```
sudo apt install strace
git clone https://github.com/Aneesh2007/WorkedYesterday.git ~/wy
mkdir -p ~/.local/bin && ln -s ~/wy/bin/wy ~/.local/bin/wy
```

If `wy` isn't found, open a new terminal so `~/.local/bin` is added to your `PATH`.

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

Everything stays in `.wy/` in your project, which ignores itself in Git. **Treat it
as private.** It holds copies of the files your command reads, the packages it
loads, and ordinary environment variables.

Variables and files that look secret (names such as `API_TOKEN` or `.env`) are
fingerprinted but not copied. This goes by name, so it can miss some.

## How safe is `wy prove`?

It reruns your command several times. File changes go to memory and are thrown
away, and the network is off unless you pass `--network`. It protects against
accidents, not against malicious programs.
