# Learn WorkedYesterday by reading what we built

Work through the lessons in order, with the named file open beside you. Each one
ends with something to try. Lessons 1 to 5 find what changed. Lessons 6 to 8
prove which change is to blame. Lessons 9 and 10 cover what real packages taught us,
and how to keep the store small.

Before you start, run the demo from this folder in PowerShell:

```powershell
wsl bash demo/demo.sh
```

## The idea in one minute

A program's result depends on its **inputs**. If the same command passed
yesterday and fails today, then an input changed, or the command is flaky.

Git tracks only the inputs you commit. Your command also uses installed
packages, environment variables, untracked config files and Python itself. That
is why `git diff` can be empty while the program is broken.

So the tool does four things:

| Step | Question it answers | File | Built? |
|---|---|---|---|
| Record | What did the command use? | `wy/tracer.py` | yes |
| Snapshot | What did those things contain? | `wy/snapshot.py`, `wy/packages.py` | yes |
| Compare | What is different now? | `wy/compare.py` | yes, with simple ranking |
| Prove | Which difference causes the failure? | `wy/ddmin.py`, `wy/sandbox.py`, `wy/prove.py` | yes |

---

## Lesson 1: System calls, or how to watch a program

**File: `wy/tracer.py`, function `run_traced`**

A normal program cannot touch the disk directly. The operating system's core,
the **kernel**, controls the hardware. A program asks it for things by making a
**system call**. Python's `open("config.json")` ends up as this request:

```
openat(AT_FDCWD</home/you/shop>, "config.json", O_RDONLY) = 3</home/you/shop/config.json>
```

Reading it piece by piece:

- `openat` is the name of the system call.
- `AT_FDCWD</home/you/shop>` means "relative to the current folder".
- `O_RDONLY` means "I only want to read".
- `= 3` is the answer: a **file descriptor**, a small number the program uses
  to refer to the open file from now on.

A failed request looks like `= -1 ENOENT`, which means "no such file".

`strace` prints every one of these. It uses a kernel feature called **ptrace**,
which is also what debuggers use. The kernel pauses the program at each system
call and lets strace look. This works for any language, because every program
has to go through the kernel.

**The cost.** Pausing takes time. We pass strace a short list of calls and
`--seccomp-bpf`, which makes the kernel pause only for the calls on that list.

**Try it.** In a WSL terminal:

```bash
~/.local/wy-tools/strace -f -y -e trace=openat,execve cat /etc/hostname
```

Find the line where `cat` opens your file. The lines before it load the C library.

---

## Lesson 2: Turning a log into a list of inputs

**File: `wy/tracer.py`, functions `complete_calls` and `parse`**

The log is easy to read by eye. Four things make it harder for a program.

**1. Processes interrupt each other.** With two processes running, strace may
print half a call, then something else, then the rest:

```
7 openat(..., "slow" <unfinished ...>
8 openat(..., "fast") = 3
7 <... openat resumed>) = 4
```

`complete_calls` keeps the first half in a dictionary keyed by process ID, and
joins the halves when the second one arrives.

**2. Relative paths need a current folder.** `"config.json"` means nothing until
you know where the process was. Each process has its own current folder, and a
child process starts with its parent's. The `cwd` dictionary tracks this.

**3. Order matters.** If a command writes `out.txt` and then reads it, that file
is its own scratch work, not an input. If it reads first, the file is an input.
The parser handles calls in order, so it can tell which came first.

**4. Missing files are inputs too.** Suppose a program looks for `extra.conf`,
finds nothing and uses its defaults. If someone creates `extra.conf`, behaviour
changes, although no file that the good run read has changed. So we also save
the paths that were looked for and not found.

**5. Names are inputs too.** A script that runs `ls d | wc -l` never opens the files
in `d`. It reads only their names, with a call named `getdents64`. The first version
ignored that call, so when someone added a file to `d` and the script failed, `wy`
said "No recorded input changed". Now it saves the names in every folder the command
lists, and which paths it checked and found.

This gives us a neat shortcut. Say a listed file is deleted and was never read. We
have no copy of its contents, but we don't need one. The command only noticed the
name, so an empty file with that name is enough to test the idea.

Names can also be noise. We skip `.git`, `__pycache__` and other caches, and files
that the command creates itself. Python lists your project folder on every import,
so a new file there gets only a middling score.

**Try it.** Open `tests/test_parser.py`. Each test is a tiny fake log with the
expected answer. Add one where a process reads `a`, writes `b`, then reads `b`.
Predict `reads` and `writes` before you run it.

---

## Lesson 3: Content hashing, the idea inside Git

**File: `wy/snapshot.py`, class `Store`**

To notice a change, we need yesterday's version of every input. Copying
everything on each run would waste space, so we use **content addressing**.

A **hash function** such as SHA-256 turns any data into a 64-character
fingerprint. The same data always gives the same fingerprint. Change one byte
and you get a completely different one. We file each object under its fingerprint:

```
.wy/objects/3f/a91c...      the contents, compressed and encrypted
.wy/runs/2026...            "config.json had hash 3fa91c...", also encrypted
```

This gives us two things:

- **No duplicates.** An unchanged file has the same hash, so it's stored once,
  however many times you run the command.
- **Fast comparison.** Two files are the same if their hashes match.

We save contents for your own files and for every package the command loads,
because the prove step must be able to put them back. A package is saved as a
**tree**: one object that lists its files and their hashes, as Git does for a
folder. For system files we save just the hash.

**Skipping work.** Hashing a big package on every run would be slow. Like Git's
index, `Store.add` remembers each file's size and timestamps, and reads the file
again only if they changed.

**Atomic writes.** `put` writes to `name.tmp` and then renames it. A rename
either happens completely or not at all, so a crash can't leave half an object
that looks valid.

### Keeping secrets safe

**Files: `wy/crypto.py` and `wy/redact.py`**

The first version had a real leak. A password in `settings.ini` was printed on the
screen and saved in `.wy` in plain text, because only files with secret-looking
*names*, such as `.env`, were protected. And because `.env` was never saved, a
change to it could not be proven.

Both problems came from one mistake: trusting a guess about what is secret. There
are two places to protect, and they need different answers.

**Storage: encrypt everything, guess nothing.** Every object, run and index is
encrypted, so it doesn't matter whether we recognise a password. Nothing needs to
be left out, which is why `.env` changes can now be proven.

- The cipher is **AES-256-GCM** from OpenSSL. Never invent your own cipher. GCM
  also adds a tag that reveals tampering.
- The key is in `~/.local/share/wy/key`, **outside** the project. If it were in
  `.wy`, anyone who copied the folder would get the lock and the key together.
- Object names are an **HMAC**, a hash mixed with the key. With a plain hash,
  someone holding the folder could hash millions of guessed passwords and look
  for a matching file name.
- The sandbox gets the key through a **memfd**, a file that exists only in memory.

What this protects: a `.wy` folder that is copied, synced, zipped or published by
accident. What it does not: someone already logged in as you, who can read the key
and your real `.env` as well.

**The screen: guess, but fail closed.** A diff has to be readable, so here we must
guess. The rule is to hide too much rather than too little. If any part of a config
file looks secret, all of its values are hidden and only names are shown:

```
file settings.ini: modified
  line 2: password changed
  (values hidden: this file may hold secrets)
```

The whole file is judged, not each line, because a value can sit on a different
line from its name, as in a YAML list or a CSV column. Known secrets are also cut
out of the error messages that `wy prove` prints.

### Guessing goes wrong in both directions

We asked testers to attack this guess. A second tester repeated every result before
we believed it. They found leaks:

- A random key ending in `==` looked like a setting. `wy` printed the key as its *name*.
- `password.txt` was shown in full, because no line in it says "password".
- `wy log` showed `curl -u bob:hunter2`. The option `-u` doesn't sound secret.

They also found the opposite. On a Linux desktop the variable `DESKTOP_SESSION` holds
"ubuntu", and "session" sounds secret, so `wy` cut the word "ubuntu" out of every error.
Hiding too much is a bug as well: people stop trusting a tool that prints `***`
everywhere. A long value now counts as a key only if it looks random, meaning that
letters, capitals and digits keep changing places. In a long file name they form words.
See `looks_random` in `wy/redact.py`.

It is still a guess. In source code, `connect("bob", "hunter2")` has no telling
word, so a change to that line would be shown. And `wy run` never alters your own
program's output, so a program that prints its password still does.

**Try it.** Call `redact.looks_random` on a few of your own file names and on the
output of `openssl rand -base64 18`. Can you find a name that it takes for a key?

Then run the same passing command twice, and count the files in
`.wy/objects` after each run. Why does the number stay the same?

---

## Lesson 4: How Python finds packages, and a trap

**File: `wy/packages.py`, and `source_of` in `wy/snapshot.py`**

`pip install` unzips files into a `site-packages` folder. Beside each package it
leaves a `.dist-info` folder:

- `METADATA` holds the name and version.
- `RECORD` lists every file that was installed.

`RECORD` lets us go from a file to its package. That is how 300 changed files
become one line: `pydantic 2.9.1 -> 2.10.0`. It also tells us which packages the
command really loaded. A package that changed but was never opened is probably
not the cause.

### The trap: compiled files

Python saves a compiled copy of each module it imports in `__pycache__/*.pyc`.
On the next run it opens **only the `.pyc`**, and merely checks the date on the
`.py`. A simple tracer would record a file nobody edits and miss the one you do
edit. `source_of` maps the compiled file back to its source.

### The bug our tests caught

The first version still got this wrong. When you edit `helper.py`, Python
rewrites the old `.pyc`. We had a rule that said "if the command rewrites a file
itself, it is probably not the cause". The rule fired for the `.pyc`, but we
applied it to `helper.py`, so the real cause was listed as "probably unrelated".

The fix was one word: check `path` (the source) instead of `traced_path` (the
compiled file). The lesson is that when you translate one name into another, you
should ask which facts still belong to the original.
`test_edited_module_that_was_loaded_from_cache` now protects this.

**Try it.** In `describe` in `wy/snapshot.py`, change `path in trace.modified_inputs` back to
`traced_path in trace.modified_inputs`, then run
`wsl bash tests/run.sh` and watch that test fail. Undo it afterwards.

---

## Lesson 5: Comparing without fooling yourself

**File: `wy/compare.py`**

The obvious approach is to compare the good trace with the bad trace. That is
wrong. If the program crashes on line 2, it never opens the files used on line
50. They'd look like changes, but they are a **result** of the crash.

So we take each input of the good run and check it against **the disk now**:

- The hash differs: it was modified.
- The file is gone: it was deleted.
- It was missing and now exists: it appeared.

- The contents are the same, but you may no longer use it. After `chmod -x t.sh`,
  running `./t.sh` gives "Permission denied" although not one byte changed. The
  snapshot had saved the executable bit from the start, and `compare.py` never looked
  at it. Saving a fact is useless if nothing reads it.

For permissions we ask "may I still read, write or run this?" and don't compare the
permission numbers. Git, zip files and other people's settings turn 644 into 664 all
the time, and that breaks nothing. We also ask only about what the command needed: a
file that lost its "run" permission matters only if the command ran it.

The bad run may also open files that the good run never did. Python, for
example, may open source files to print an error message. We report such a file
only if it changed after the last success, which we learn from its **ctime**.
The kernel updates ctime on every change. Programs can set the better-known
modification time (mtime) to anything, so ctime is more trustworthy.

### "Changed" is not "new"

For a long time `wy` called every such file "new since the last success". That was the
worst bug our testers found. An error handler that had been there for years, and was
only saved again yesterday, was called new. `wy prove` then "undid" it by deleting it,
the command took another path and passed, and an innocent file was a PROVEN CAUSE.

A newer ctime says the file *changed*. It doesn't say the file wasn't there. So a
snapshot now also saves which names were in your project's folders. Only a file whose
name was absent is new. About the others `wy` says what it knows: "changed or added since
the last success, which did not read it", and that it can't undo this.

### Undoing must bring back the past, all of it

An experiment is only worth something if "undone" is what really was there before:

- A file reached through a symbolic link is put back where it really is. We once
  replaced the link by a file, which was a new change that nobody had made.
- A restored file gets its old date. `make` compares dates, so with a new one it
  would rebuild things that it left alone before. There is one exception. If the command
  itself builds something, such as a program from your source, the restored source must
  look *newer* than that, or `make` keeps the broken program. We first gave every file
  its old date, and that made the most ordinary `make` project impossible to prove.
- If a folder was replaced by something else, an empty folder is not the old one. When we
  don't have the contents, we say that we can't undo it.

### Ranking is a guess

Each change gets a score. A package the command loads scores 92 to 100. A variable
that no project file mentions scores 20.

Packages are ordered by how far the version jumped. Under **semantic versioning**,
going from 2.x to 3.x means "this may break you", and 8.1.7 to 8.1.8 means "only
fixes". Two exceptions are built in: versions starting with 0 may break at any
release, and date versions such as 2024.7 promise nothing.

These are sensible guesses, not proof,
which is why the output says "not yet proven". In our benchmark the top guess was
right in only 3 of 50 projects. Lessons 6 to 8 fix that.

strace can't see which environment variables a program reads, because they are
already in its memory and no system call is needed. Instead, we search your
project files for the variable's name. That misses variables read only by a
library.

**Try it.** Make a script `t.sh`, run it with `wy run ./t.sh`, then try `chmod -x t.sh`
and `chmod g+w t.sh` in turn. Predict what `wy` says each time.

Next, create `old.sh` with `exit 1` in it, and a `run.sh` that runs `. ./old.sh` only if
the variable `MODE` is `bad`. Record a success, add a comment to `old.sh`, and run it with
`MODE=bad wy run sh run.sh`. What does `wy` say about `old.sh`, and what does it prove?

Then look at `_file_change`, where a changed file outside the project scores 50.
Think of a real failure where that is too low, and one where it is too high.

---

## Lesson 6: Delta debugging (ddmin)

**File: `wy/ddmin.py`. It is under 60 lines, so read all of it.**

### The problem

Some changes happened and the command fails. Find the smallest set of changes
that still makes it fail.

We need only one tool, a question we can ask as often as we like:

> `fails(kept)`: if I keep only these changes and undo the rest, does it fail?

Each question means running the command, so we want to ask few of them. Undoing
one change at a time costs one run per change. We can do better.

### One guilty change: halving

Run this and follow along:

```powershell
wsl python3 demo/ddmin_steps.py C
```

```
test  1   A B C D . . . .   FAILS  <- keep only these
test  2   A B . . . . . .   passes
test  3   . . C D . . . .   FAILS  <- keep only these
test  4   . . C . . . . .   FAILS  <- keep only these
```

A dot is an undone change. Test 1 keeps the first half and still fails, so E to H
are innocent. Every failure lets us throw away half of what is left. That is why
214 changes need at most 16 tests: halving 214 reaches 1 in about 8 steps, with
up to 2 tests per step.

### Two guilty changes together: where halving breaks

Now suppose the command fails only when B **and** G are both present:

```powershell
wsl python3 demo/ddmin_steps.py BG
```

```
test  1   A B C D . . . .   passes
test  2   . . . . E F G H   passes
```

Both halves pass! Plain halving is stuck, because each half holds only one of
the two. ddmin has two more moves:

```
test  3   A B . . . . . .   passes      cut finer: 4 parts, try each alone
test  4   . . C D . . . .   passes
test  5   . . . . E F . .   passes
test  6   . . . . . . G H   passes
test  7   . . C D E F G H   passes      try removing one part at a time
test  8   A B . . E F G H   FAILS       C and D were not needed, drop them
```

Test 8 is the key idea. Keeping **one** part cannot work when the guilty changes
sit in different parts. Removing one innocent part always can.

### The whole algorithm

Split the list into `n` parts, starting with `n = 2`. Then repeat:

1. **Keep one part.** If a part fails alone, continue with only that part, and
   set `n` back to 2.
2. **Drop one part.** If it still fails without some part, throw that part away.
3. **Cut finer.** If neither worked, double `n`. When every part is already a
   single change, stop.

Match each step to its numbered comment in `ddmin()`.

### What the answer guarantees

The result is **1-minimal**: undo any single change in it and this failure goes
away. That is not always the smallest possible set. If A alone causes the
failure, and so do B and G together, ddmin may answer either one. Finding the
true smallest would mean trying every combination, which is 2^n runs.

**Cost.** One guilty change needs about 2 × log2(n) tests. In the worst case
ddmin needs a number of tests that grows with n², but real cases rarely do.

### How `wy` makes it cheaper

- **Remember answers.** Look at tests 17, 21 and 27 in the full trace: the same
  question three times. `Lab.run` saves each answer, so 28 tests become 16 runs.
- **Try the best guess first.** One run checks the top-ranked suspect alone.

**Try it.** Close the file and write `ddmin` yourself from the three steps. Then
swap yours into `wy/ddmin.py` and run `wsl bash tests/run.sh`. Before you run
`wsl python3 demo/ddmin_steps.py AB`, predict whether it needs more or fewer
tests than `BG`, and why.

---

## Lesson 7: A sandbox without a virtual machine

**File: `wy/sandbox.py`**

To test "undo only these changes", we must really change files and rerun your
command. We must also never touch your real files, even if the command deletes
things.

Copying the project elsewhere sounds easy, but paths would change. Virtual
environments have their full path written inside their scripts, so they break.

**Namespaces.** Linux can give a process its own private view of part of the
system. A **mount namespace** is a private view of which folders appear where.
Containers such as Docker are built from these. The kernel call `unshare` starts one.

Normally only root may do this. A **user namespace** lets an ordinary user look
like root inside the private view, with no extra power outside it. After setting
up, we switch back to your own user, so your command doesn't think it is root.

**Overlay file system.** An overlay stacks two layers:

```
your command sees    conf (old)   app.py   run.sh
                        |            |        |
top layer (memory)   conf (old)      |        |     every write goes here
real disk            conf (new)   app.py   run.sh   only ever read
```

A deletion is stored as a "whiteout" marker in the top layer. When the command
ends, the memory is freed and the experiment never happened.

The network is switched off too, so a rerun can't send a second payment. Use
`wy prove --network` if the command needs it, but then every rerun is real.

### The hole we missed: socket files

The first version put overlays only on your project, home and `/tmp`, and made the rest
read-only. That looked safe, but a test server in `/run` was reached 6 times by one
`wy prove`. PostgreSQL and Docker listen on such files, so a rerun could have
changed a real database.

Two facts explain it. A network namespace separates network *addresses*, but a
**Unix socket** is found by its *file path*. And read-only means you can't change
the file. It doesn't stop you from talking to the program behind it.

We tried three designs against real servers:

| Design | `/run` | Home folder | Command's own sockets |
|---|---|---|---|
| Refuse all Unix sockets (a seccomp filter) | blocked | blocked | **broken** |
| Hide `/run` behind an empty folder | blocked | **reached** | work |
| Put an overlay on every folder | blocked | blocked | work |

The third works because the kernel ties a listening socket to the real file (its
**inode**). In an overlay, the command sees a copy with a different inode, and
nobody is listening on that one, so it gets "Connection refused". Ordinary files
still read normally. Named pipes are cut off in the same way.

While testing this we found that a rerun could also `kill` your real programs. So
the command now gets a private **process namespace**, where it sees only its own
processes. When the first process in it ends, the kernel stops all the others, so
nothing is left running.

Testers later found four more ways out: another terminal's window (`/dev/pts`), the
**keyring** in which the kernel keeps login keys, Windows programs under WSL, and output
without end, which filled the real disk. Each one was a thing we had not thought of as
"outside". A private view hides only what you remember to put in it, so the honest
README names what is still open.

**Not a security wall.** The sandbox stops accidents. It isn't built to hold a
malicious program: a command can still read your files and use hardware in `/dev`.

### Bugs that only real runs revealed

- On Ubuntu 22.04 every sandbox test failed. We ran the `mount` program with
  `ro=recursive`, an option its older version lacks. Imitating that version made
  exactly 16 tests fail. Now `wy` calls the kernel directly, so it doesn't matter
  which `mount` is installed. A 22.04 with its first kernel (5.15) has a second
  problem: it can't mark a replaced folder in a memory overlay. That needs Linux 6.6,
  so `wy` checks first and says so, rather than giving a wrong answer.
- For a while the README said "Ubuntu 22.04 is not supported". That named the wrong
  thing. The tests pass on GitHub's 22.04 machine, because it runs kernel 6.8. A
  requirement should name what the program really needs. Here that is the kernel.
- WSL mounts `/tmp/.X11-unix` inside `/tmp`, and the kernel refuses to overlay a
  folder that contains another mount. We overlay each subfolder instead.
- `/tmp` is shared. Another program deleted a folder between our listing it and
  mounting it. Checking first and acting later is called a **race condition**.
  The benchmark hit it in 8 of 50 projects; the small tests never did.
- Our copy of a folder belongs to *you*, even if the real one belongs to root. So a
  command that is not allowed to write in `/opt` suddenly was, and its failure vanished.
  Now the copy loses its "write" permission if you could not write to the original.
- After undoing an added package, an empty `__pycache__` folder remained, and
  Python happily imported the empty package.

**Try it.** Run `test_destructive_command_cannot_touch_real_files` in
`tests/test_prove_limits.py`. Its script runs `rm -rf precious`. Explain why the
real folder survives.

Then open `isolate` in `wy/sandbox.py`, change `if private:` to `if False:` where the
folders in `/` are added, and run `python3 tests/test_prove_isolation.py` with
`PYTHONPATH=.:tests`. Which tests fail, and which folders does the first one list? Undo it
afterwards.

---

## Lesson 8: Being sure

**File: `wy/prove.py`, function `prove`**

ddmin trusts every answer it gets. A wrong answer gives a confident, wrong
result, so most of `prove` is about checking the experiment.

**1. Controls.** Before searching, undoing nothing must fail and undoing
everything must pass, twice each. Scientists call these controls. If the first
passes, the problem is fixed, flaky or needs the network. If the second fails,
the cause is something we did not undo, and we say so.

The failure must also be *yours*. A sandbox can break a command by itself. If the exit
code differs from the recorded one, or the failed run talked to a service that the
sandbox cuts off, `wy` stops and says so. The exception is a service that the last success
used as well, if the command also passes without it. Then `wy` goes on, unless the error
looks like a lost connection, and asks you to check that the error is the one you saw. It
also stops at errors that only an overlay gives, such as "Invalid cross-device link" when
a folder is renamed.

**2. The same failure, not just any failure.** Say `front 2.0` needs `core 2.0`.
Undo only `core` and the program breaks with a *new* error, "mismatch". If we
counted that as a failure, we would blame the wrong change. So we compare the exit
code and the error message, with the numbers removed. A different message doesn't count.

This check was once almost useless under pytest. A plain `assert 3 == 4` has no error
name, so `wy` fell back to the last line of the output, "1 failed in 0.51s". Without its
numbers, that line is the same for every failure of every project! Half an upgrade
then looked like the real failure. Now `read_failures` reads pytest's summary, and each
failure is a pair: the test's name and its message.

With several failing tests, `wy` follows **one** failure at a time. If `test_a` and
`test_b` broke for different reasons, it finds the cause of the first, undoes it, and
then looks at what still fails. A test that fails only sometimes is skipped, because
two identical runs must agree on a failure before we chase it.

**3. More than one cause.** After finding a cause, we undo it and look again. If
the command still fails, there is another cause, so we repeat.

**4. Drop the innocent.** Say you changed a template and its expected output together.
Both are fine, but while `wy` tests other things it undoes only one of them, and *that*
fails. If the message looks like the real one, such as "Build failed", an innocent file
is blamed. So at the end `drop_innocent` takes everything it was about to blame and
looks for the smallest part that repairs the command. It tries every combination of up
to 6 changes. What isn't needed for the repair is not called a cause. If the search found
it together with the cause, it is mentioned on its own line.

**5. Confirmation.** A flaky command can pass the checks by luck, so the deciding
tests run once more at the end. This makes a wrong answer less likely, not
impossible.

The first version of this fix had its own bug. An edit to `pytest.ini` made messages
print shorter, and `wy` took the shorter message for a different failure. So it blamed
the harmless edit together with the real cause. How a failure is *printed* is not what
the failure *is*, so a message now also matches a cut-off copy of itself. The unit tests
had passed. Rerunning the real packages showed the bug: 26 test runs instead of 8.

Messages can also change by themselves. Python prints a set in a different order each
time, so `wy` ignores the order of the words. If two identical runs still disagree, it
starts again with a looser rule: the same type of error, then the same test, and in the
end only the same exit code.

**Try it.** In `prove` in `wy/prove.py`, remove `same_message` from the `for` loop, so that
failures are compared by the type of error and the test only. Run `tests/test_failures.py`. Which test fails, and what
does `wy` blame now?

Then put it back, and make `prove` skip `drop_innocent` (use `all_needed = True`). Run
`tests/test_honest_proof.py`. Who is blamed in `test_innocent_pair_changed_in_step`?

### What we can't undo

`wy` never copies system files or personal keys such as `~/.ssh/id_rsa`, so it can't
put an old one back. If the command passes while the changed file stays in place,
that file is innocent. If it doesn't, `wy` names the file as the remaining suspect.
Elimination still tells us something.

### Does it work? The benchmark

`bench/bench.py` breaks 50 small projects on purpose. Each has a known cause
hidden among 3 to 40 harmless changes:

| Cause | Projects | Top guess right | Proven exactly | Test runs (median) |
|---|---|---|---|---|
| Package upgrade | 10 | 1 | 10 | 8 |
| Config edit | 10 | 0 | 10 | 13.5 |
| Environment variable | 8 | 0 | 8 | 8 |
| New file hides a module | 6 | 0 | 6 | 8 |
| Two packages out of step | 6 | 2 | 6 | 32 |
| Config and variable together | 5 | 0 | 5 | 35 |
| Two separate causes | 5 | 0 | 5 | 21 |
| **All** | **50** | **3** | **50** | **11.5** |

Median time to a proof was 2.5 seconds, with six projects at a time. With two or more changes the minimum is 8: four
controls, one search test, one check that nothing else is wrong and two
confirmations.

**Read this table with suspicion.** The tool and the test were written together,
the programs are tiny, and nothing in them is flaky. It shows the search works. It
doesn't show the tool handles your real projects. The ranking looks especially
bad because every harmless change is something the program really uses.

**Try it.** Add a new kind of breakage to `KINDS` and `build` in the benchmark,
and try to make `wy` miss it.

---

## Lesson 9: What real packages taught us

**File: `bench/real.py`**

Five upgrades that really did break people's projects, each tested under pytest
with everything upgraded at once:

| Project | What broke it | First guess | Proven | Test runs |
|---|---|---|---|---|
| Flask 2.2 | Werkzeug 2.2 -> 3.0 | right | yes | 8 |
| Starlette 0.27 | httpx 0.27 -> 0.28 | right | yes | 8 |
| Typer 0.12 | Click 8.1 -> 8.2 | wrong (rich) | yes | 8 |
| Pydantic 1 code | Pydantic 1.10 -> 2.10 | right | yes | 35 |
| urllib3 1 code | urllib3 1.26 -> 2.2 | right | yes | 8 |

On the first attempt only 1 first guess and 4 proofs were right. We then improved
the tool while looking at these same five, so the table is not a fair exam.

### A fair exam

If you study with the exam questions, your grade says little about what you know. So
for `bench/unseen.py` we chose 15 other upgrades, wrote down each expected answer, and
committed the list *before* running `wy` on any of them. Then every case ran once. The
result was 14 of 15, and `bench/README.md` has the table.

The miss teaches more than the 14. `botocore` changed a default, and `s3transfer` was
upgraded along with it. Undo only `botocore`, and `s3transfer` can't start, so `wy`
named it as a second cause. Both really must go back, but only one is guilty. For the
tool, "needed for the repair" and "caused the failure" look the same here. Nothing
was changed afterwards to make this case pass. If we did that, it would be a
practice question too.

### Causing a failure and fixing it are different questions

Pydantic 2 needs two helper packages that Pydantic 1 didn't. ddmin asks "what must
be present for this failure?" and correctly answers with all three. A person asks
"what do I undo?", and the answer is just `pydantic`.

In logic terms, the three together are **sufficient** to cause the failure, and
undoing `pydantic` is **sufficient** to fix it. So after ddmin finishes, `wy` tries
undoing each member alone. Only what needs undoing is called the cause:

```
PROVEN CAUSE
  package pydantic: 1.10.21 -> 2.10.0   <- undoing only this fixes it
Found along with it, but need not be undone:
  package pydantic-core: installed 2.27.0
  package annotated-types: installed 0.8.0
```

`wy` used to say "these cause it together" about all three. That was wrong in a way we only
saw later. If a command prints a version file and then fails for another reason, changing
that file changes the last line of the output, which is all `wy` has to recognise the
failure by. The innocent file then stood in the list of causes.

### A result can look like a cause

After a failure, pytest writes `.pytest_cache/v/cache/lastfailed`. The good run had
looked for that file and not found it, so it was listed as a suspect. But the
failing run created it. Now `wy` records what each run writes, and ranks such
files last.

### Reading the error message

The end of a traceback is where things went wrong. `by_evidence` tests changes
mentioned near the end first. It is only used to choose the **order** of tests.
A misleading message costs time but cannot produce a wrong answer. Look for this
pattern elsewhere: use guesses to go faster, and checks to be right.

**Try it.** Find an upgrade that once broke something for you or a friend, and add
it to `CASES`. Write down your prediction first.

Then read the `s3-default-checksum` case in `bench/unseen-first-run.txt`. How could `wy`
tell an innocent partner from a real second cause? Compare it with
`test_two_causes_and_a_pair_that_must_match` before you trust your idea.

---

## Lesson 10: Garbage collection

**File: `wy/snapshot.py`, function `Store.clean`**

Every run saves something, so `.wy` grows. Deleting an old run is easy. Deleting
the objects it used is not, because a newer run may share them.

The answer is **mark and sweep**, which Git and many programming languages use:

1. **Mark.** Start from the runs we keep, and note every object they refer to. A
   run points to a package's tree, and the tree points to its files.
2. **Sweep.** Delete every object that was not marked.

**The race.** Suppose a second `wy` has just stored an object but hasn't yet saved
the run that refers to it. To us it looks like garbage. So we never delete an
object used in the last hour. When `wy` reuses an old object, it also updates the
object's date (`freshen`), or that object would look old and be deleted. Git
protects itself the same way.

**What to keep.** The 5 newest runs of each command, and always its last success,
however old. Without the last success, nothing could be compared.

**Try it.** In `clean`, remove `last_success or` from the `if`, run the tests, and
explain the failure you get.

---

## What the tool cannot do yet

- **Undo system files, very large files or a new Python version.** It says so.
- **Undo a change to a file that only the failing run read**, unless the file is new. It
  never saw the old contents. It names the file, but can't prove anything about it.
- **Blame what an earlier run left behind.** If `mkdir out` fails because the last run made
  `out`, `wy` finds no change, since the command created that folder itself.
- **Undo personal keys**, such as `~/.ssh/id_rsa`. It never copies them.
- **See outside your machine.** Remote APIs and databases are invisible.
- **Know the message of the recorded failure.** `wy run` doesn't keep the output, so `wy
  prove` can compare only the exit code. If the sandbox breaks a command in its own way
  with the same exit code, and hides the reason, the proof can be wrong. A command that
  looks for another running program with `pgrep` is an example.
- **Repeat what you typed or piped into a command.** In an experiment the input is empty, so
  Python's `input()` stops with `EOFError: EOF when reading a line`. EOF means "end of file":
  there is nothing left to read. `wy` recognises this message and refuses to blame anything.
  Before that, it could call a harmless new `input()` a proven cause, because the experiment
  failed where a real person had answered. The way out is to make the answer part of the
  command.

  **Try it.** Write `a = int(input())` and `print(a)` in `ask.py`. Record
  `wy run python3 ask.py`, change `a` to `b` in the last line, run it again, and try
  `wy prove`. Then follow the advice that it prints.
- **Notice a different command.** `pytest` and `pytest -v` have separate histories.
- **Prove anything on an older kernel.** That needs Linux 6.6 or newer (`uname -r`).

## How much `wy run` slows a command down

Median of 11 runs in milliseconds, with `wy` on the Linux disk. The first run is
slower because it also saves the packages.

| Command | Normal | First time | Later | Added later |
|---|---|---|---|---|
| Python importing many modules | 67 | 279 | 257 | 190 |
| Starting 200 small processes | 76 | 319 | 314 | 238 |
| Pure computation | 255 | 385 | 367 | 112 |
| `pip list` (loads a large package) | 132 | 513 | 401 | 269 |

## Questions an interviewer may ask

Answer each one aloud, then check the lesson.

1. Why trace system calls instead of asking pip what is installed? (1, 4)
2. Why is a file that doesn't exist an input? (2)
3. Why not compare the two traces directly? (5)
4. Why name objects by HMAC and not plain SHA-256? Where is the key, and why? (3)
5. When does halving fail, and which ddmin step rescues it? (6)
6. What does 1-minimal mean, and why not find the true minimum? (6)
7. How can an ordinary user build a sandbox without root? (7)
8. An experiment fails with a different error. What should you conclude? (8)
9. Your benchmark says 50 out of 50. Why should I not be impressed? (8)
10. ddmin found three packages, but one was enough to fix it. Is ddmin wrong? (9)
11. Why may an unreferenced object still be unsafe to delete? (10)
