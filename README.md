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

## Requirements

- Linux or WSL 2 with kernel 6.6 or newer (`uname -r`)
- Python 3.9 or newer
- `strace` and OpenSSL 3

## Install

```
sudo apt install git python3 strace
git clone https://github.com/Aneesh2007/WorkedYesterday.git ~/wy
mkdir -p ~/.local/bin && ln -s ~/wy/bin/wy ~/.local/bin/wy
```

Open a new terminal and try it:

```
mkdir ~/wy-try && cd ~/wy-try
echo good > conf
wy run grep good conf
echo evil > conf
wy run grep good conf
wy prove
```

It should name `file conf: modified`. On Ubuntu, `wy prove` may first ask you to allow
user namespaces, and prints the command for it.

## Usage

```
wy run <command...>   run a command and remember what it used
wy prove [--network]  find out which change broke the last failed run
wy log                list recorded runs
wy show               show what the latest run used
wy clean              delete old runs
```

Use `wy run` while the command still works, so there is a good run to compare with.

`wy prove` can't type answers for you. If a program asks for input, put the answer in the
command: `wy run sh -c 'echo 10 | python3 app.py'`.

## How it works

1. `strace` records every file and program the command uses.
2. After a failure, `wy` compares them with the last good run.
3. `wy prove` undoes groups of changes in a sandbox and reruns the command, until only
   the changes that matter are left. The search is delta debugging (`ddmin`).

[LEARN.md](LEARN.md) explains each part in detail.

## Results

| Test | Cause proven |
|---|---|
| 15 real package upgrades, not used during development | 14 of 15 |
| 5 real package upgrades, used during development | 5 of 5 |
| 50 generated projects | 50 of 50 |

Sources and the one miss are in [bench/README.md](bench/README.md).

## Safety

`wy prove` runs your command several times. Your files are not changed, and the network
and local services such as PostgreSQL and Docker are cut off.

**With `--network`, reruns can change a real database.**

The sandbox protects against accidents, not malicious programs. It doesn't block
devices in `/dev` that your user can open, or `AF_VSOCK` connections.

A proof can be wrong if the sandbox itself makes the command fail with the same exit code.
Check that the "leads to" line shows the error you saw.

## Stored data

`wy` saves the files, packages and environment variables a command uses in `.wy/`,
encrypted. That includes `.env` files and passwords. The key is in
`~/.local/share/wy/key`. Personal keys such as `~/.ssh` are never copied.

Secrets are hidden in what `wy` prints, but it can miss some, so check before you share
output.

## Limitations

- Only Python packages are recognised as packages. Everything else is compared file by file.
- It can't undo changes to system files, very large files or personal keys.
- It can't see changes outside your machine, such as a remote API.

## Future work

- macOS
- Other package managers (npm, Cargo, apt)
- An editor extension

## Development

```
bash demo/demo.sh    try it on a sample project
bash tests/run.sh    run the tests
```
