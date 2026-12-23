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

## Status

| Plan | State |
|---|---|
| Week 1: record files, packages and environment | done |
| Week 2: compare runs and rank causes | done; ranking is weak |
| Weeks 3 and 4: sandbox and automatic narrowing | done |
| Week 5: 50 deliberately broken projects | done with small generated projects: 50 of 50 proven |
| Weeks 6 and 7: speed, README, recorded demo | README done |
| Try it on 10 real failures | **not started, and the most important** |

## Use

```
bin/wy run <command...>   run a command, remember its inputs, explain a failure
bin/wy prove [--network]  rerun the last failure in a sandbox to prove its cause
bin/wy log                list recorded runs
bin/wy show               summarise what the latest run depended on
```

Run a command through `wy` while it works, so there is a success to compare with.

## Develop

```
bash demo/demo.sh     break a sample project and diagnose it (offline)
bash tests/run.sh     run all tests
python3 bench/bench.py          break 50 projects and measure (about a minute)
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
