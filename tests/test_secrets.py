"""Secrets must never be printed, and never stored in a readable form."""
import hashlib
import os
import re
import signal
import stat
import subprocess
import sys
import time
import unittest

from harness import ROOT, ProjectTest
from wy import crypto, redact, snapshot
from wy.tracer import find_strace


class CryptoTest(unittest.TestCase):
    def test_matches_a_published_example(self):
        # Test case 14 from the GCM specification (McGrew and Viega).
        sealed, tag = crypto.aes_gcm("Encrypt", bytes(32), bytes(12), bytes(16), b"")
        self.assertEqual(sealed.hex(), "cea7403d4d606b6e074ec5d3baf39d18")
        self.assertEqual(tag.hex(), "d0d1c8a799996bf0265b98b5d48ab919")

    def test_round_trip_and_fresh_nonces(self):
        box = crypto.Box(b"k" * 32)
        for data in (b"", b"x", os.urandom(100_000)):
            self.assertEqual(box.open(box.seal(data, "a"), "a"), data)
        self.assertNotEqual(box.seal(b"same", "a"), box.seal(b"same", "a"))

    def test_tampering_wrong_label_and_wrong_key_are_refused(self):
        box = crypto.Box(b"k" * 32)
        blob = box.seal(b"secret", "a")
        changed = blob[:-1] + bytes([blob[-1] ^ 1])
        for attempt in (lambda: box.open(changed, "a"), lambda: box.open(blob, "b"),
                        lambda: crypto.Box(b"x" * 32).open(blob, "a"),
                        lambda: box.open(b"plain", "a")):
            self.assertRaises(crypto.CryptoError, attempt)


class RedactTest(unittest.TestCase):
    def test_secrets_are_hidden_in_every_format(self):
        cases = {
            "settings.ini": "[db]\nport=1\npassword={}\n",
            "app.toml": "[db]\npass = '{}'\n",
            "conf.json": '{{"db": {{"apiKey": "{}"}}}}\n',
            "list.yaml": "passwords:\n  - admin\n  - {}\n",
            "block.yml": "client_secret: |\n  {}\n",
            "users.csv": "name,password\nbob,{}\n",
            "web.xml": '<add key="DbPassword" value="{}"/>\n',
            "netrc.txt": "machine x login y password {}\n",
            "start.sh": "export AUTH_TOKEN={}\n",
            "noextension": "requirepass {}\n",
            "url.conf": "db = postgres://bob:{}@host/db\n",
            "settings.py": "import os\nDB_PASSWORD = '{}'\n",
            "split.py": "PASSWORD = (\n    '{}')\n",
            "client.ts": 'const token: string = "{}";\n',
            ".env": "PLAIN_NAME={}\n",
            "password.txt": "{}\n",
            ".vault_pass": "{}\n",
            "secrets/db_main": "{}\n",
            "nginx.conf": "proxy_set_header Authorization 'Basic {}';\n",
            "headers.json": '{{"Authorization": "Basic {}"}}\n',
            "backup.sh": "mysqldump -u root -p{} shop\n",
            "fetch.sh": "curl -s -u admin:{} https://host/x\n",
            "keys.yaml": "api_keys:\n  - {}\n",
            "short.ini": "pw={}\n",
            "slash.conf": "db = postgres://bob:a/{}@host/db\n",
        }
        for name, template in cases.items():
            old, new = template.format("hunter2old"), template.format("hunter2new")
            shown = "\n".join(redact.diff(name, old, new))
            self.assertNotIn("hunter2", shown, name)
            self.assertIn("changed", shown, name)

    def test_values_that_look_like_keys_are_hidden_without_a_telling_name(self):
        for value in ("ghp_" + "a1B2" * 9, "AKIA" + "ABCD1234" * 2, "sk-" + "a1b2" * 6,
                      "9f86d081884c7d659a2feaa0c55ad015"):
            shown = "\n".join(redact.diff("a.txt", "x = 1\n", f"x = {value}\n"))
            self.assertNotIn(value, shown)

    def test_a_key_is_not_mistaken_for_a_name(self):
        # The == at the end of base64 looks like an assignment.
        for name, line in (("key.pem", "{}==\n"), ("redis.conf", "requirepass {}=\n"),
                           ("password.txt", "{}: x\n")):
            shown = "\n".join(redact.diff(name, "x\n", line.format("TWludENvbmRvclN0b3JtOQ")))
            self.assertNotIn("TWlu", shown)

    def test_ordinary_words_and_long_names_are_not_secrets(self):
        self.assertEqual(redact.diff("requirements.txt", "passlib==1.7\ntokenizers==0.1\nx==1\n",
                                     "passlib==1.7\ntokenizers==0.1\nx==2\n"), ["-x==1", "+x==2"])
        for same in ("No such file or directory: '/home/bob/project4/src/shop/total_prices2.py'",
                     "test_convert_utf8_to_latin1 failed", "author: bob",
                     "/tmp/wy-test-24avgtfy/venv/lib/python3.13/site-packages/x.py"):
            self.assertEqual(redact.text(same), same)
        self.assertEqual(redact.secret_values(".env", "MODE=test\nPORT=8000\nLANG=python\n"), set())
        self.assertEqual(redact.text("latest user", {"test", "user"}), "latest ***")
        self.assertEqual(redact.text("in test_app.py::test_x", {"test"}), "in test_app.py::test_x")

    def test_known_secrets_are_found_in_every_notation(self):
        for name, text in (("a.ini", "password = hunter2 # old\n"), ("a.yaml", "passwords:\n  - hunter2\n"),
                           ("a.conf", "requirepass hunter2\n"), ("a.json", '{"db": {"apiKey": "hunter2"}}\n'),
                           ("a.py", "PASSWORD = 'hunter2'\nprint('no password given')\n"),
                           ("a.xml", '<add key="DbPassword" value="hunter2"/>\n')):
            self.assertEqual(redact.secret_values(name, text), {"hunter2"}, name)
        self.assertIn("correct horse staple",
                      redact.secret_values("a.ini", "password = correct horse staple\n"))

    def test_password_in_a_pgpass_file(self):
        self.assertEqual(redact.secret_values("/h/.pgpass", "db:5432:shop:bob:correcthorse\n"),
                         {"correcthorse"})

    def test_ordinary_changes_are_still_shown(self):
        self.assertEqual(redact.diff("c.json", '{"tax": 0.18}\n', '{"tax": 0.28}\n'),
                         ['-{"tax": 0.18}', '+{"tax": 0.28}'])
        self.assertEqual(redact.diff("a.py", "def f(token):\n    return 1\n",
                                     "def f(token):\n    return 2\n"),
                         ["-    return 1", "+    return 2"])

    def test_names_are_kept_so_the_report_is_still_useful(self):
        shown = redact.diff("s.ini", "password=aaaa\nold_key=1\n", "password=bbbb\n")
        self.assertEqual(shown[:2], ["line 1: password changed", "old line 2: old_key removed"])

    def test_long_input_does_not_take_long(self):
        lock = "".join(f'"p{i}": "1.{i % 9}.0",\n' for i in range(20000))
        words = " ".join(["mysql curl conn login"] * 12000)
        one_line = "{" + ", ".join(f'"login": "u{i}", "password": "secret{i}"' for i in range(9000)) + "}"
        started = time.monotonic()
        shown = redact.diff("lock.json", lock, lock.replace(".3.0", ".3.1"))
        redact.diff("x.json", one_line, one_line.replace("u7", "v7"))
        for text in (words, one_line, "conn" * 50000, "." * 200000, "http://a:" * 30000):
            redact.holds_secrets("x.txt", text)
            redact.secret_values("x.txt", text)
            redact.text(text)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(shown[:2], ['-"p3": "1.3.0",', '+"p3": "1.3.1",'])
        rows = [f"row {i}" for i in range(3000)]
        for new, expected in ((["new", *rows], ["+new"]), (rows[1:], ["-row 0"]),
                              ([*rows, "new"], ["+new"]), (rows[:-1], ["-row 2999"]),
                              (["new", *rows[:-1]], ["+new"]), (rows, [])):
            self.assertEqual(redact.diff("x.txt", "\n".join(rows), "\n".join(new)), expected)

    def test_messages_and_commands(self):
        self.assertEqual(redact.text("login failed for hunter2", {"hunter2"}),
                         "login failed for ***")
        self.assertNotIn("abcd", redact.text("bad password='abcd' at postgres://u:abcd@h/x"))
        same = "TokenError: unexpected end of input"
        self.assertEqual(redact.text(same), same)
        self.assertEqual(redact.command(["app", "--password", "abcd", "--token=abcd", "-v", "a b"]),
                         "app --password *** --token=*** -v 'a b'")
        for argv in (["API_TOKEN=abcd", "x"], ["app", "--password=ef,abcd"],
                     ["curl", "-u", "bob:abcd", "http://h"], ["mysql", "-pabcd"],
                     ["curl", "-H", "Authorization: Bearer abcd", "http://h"],
                     ["sh", "-c", "app --password abcd"], ["psql", "postgres://u:x@abcd@h/d"]):
            self.assertNotIn("abcd", redact.command(argv))
        self.assertEqual(redact.command(["docker", "run", "-p", "80:80", "x"]),
                         "docker run -p 80:80 x")


class StoreSecretsTest(ProjectTest):
    def everything_stored(self):
        for folder, _, names in os.walk(os.path.join(self.dir, ".wy")):
            for name in names:
                path = os.path.join(folder, name)
                with open(path, "rb") as f:
                    yield path, f.read()

    def test_nothing_readable_is_stored(self):
        contents = "[db]\npassword=hunter2\n"
        self.write("settings.ini", contents)
        self.write(".env", "TOKEN=hunter2\n")
        self.passes("sh", "-c", "cat settings.ini .env", "--password=hunter2", API_KEY="hunter2")
        # A hash of a short secret can be reversed by guessing, so none may appear.
        digests = [hashlib.sha256(text.encode()).hexdigest()
                   for text in ("hunter2", contents, "TOKEN=hunter2\n")]
        for path, data in self.everything_stored():
            self.assertNotIn(b"hunter2", data, path)
            self.assertNotIn(b"settings.ini", data, path)
            if not path.endswith((".gitignore", "format")):
                self.assertTrue(data.startswith(crypto.MAGIC), path)
            for digest in digests:
                self.assertNotIn(digest.encode(), data)
                self.assertNotIn(digest[2:], path)
        self.assertNotIn("hunter2", self.wy("log").stdout + self.wy("show").stdout)

    def test_the_key_is_private_and_outside_the_project(self):
        self.passes("true")
        path = crypto.key_path()
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertFalse(path.startswith(self.dir))

    def test_password_in_an_ordinary_config_file(self):
        self.write("settings.ini", "[db]\npassword=oldpass1\n")
        self.write("app.py", "t = open('settings.ini').read().split('password=')[1].strip()\n"
                             "if t != 'old' + 'pass1': raise ValueError('refused ' + t)\n")
        self.passes("python3", "app.py")
        self.write("settings.ini", "[db]\npassword=newpass2\n")
        # wy repeats the command's own output, so look only at what wy adds.
        report = self.fails("python3", "app.py").split("[wy]", 1)[1]
        proof = self.prove()
        self.assertIn("line 2: password changed", report)
        self.assertProven(proof, "file settings.ini: modified")
        self.assertIn("ValueError: refused ***", proof)
        for text in (report, proof):
            self.assertNotIn("oldpass1", text)
            self.assertNotIn("newpass2", text)

    def test_error_that_repeats_a_secret_from_an_unchanged_file_or_an_argument(self):
        self.write(".env", "API_TOKEN=hunter2file\n")
        self.write("conf", "good\n")
        self.write("app.py", "import sys\nsecret = open('.env').read().split('=')[1].strip()\n"
                             "if 'good' not in open('conf').read():\n"
                             "    raise ValueError(f'refused {secret} {sys.argv[2]}')\n")
        command = ("python3", "app.py", "--password", "hunter2arg")
        self.passes(*command)
        self.write("conf", "evil\n")
        self.fails(*command)
        report = self.prove()
        self.assertProven(report, "file conf: modified")
        self.assertIn("ValueError: refused *** ***", report)

    def test_old_value_of_a_variable_is_not_shown(self):
        self.write("home/.netrc", "one\n")
        self.write("run.sh", 'grep -q one home/.netrc || echo "Error: refused $API_TOKEN"\n'
                             'grep -q one home/.netrc\n')
        self.passes("sh", "run.sh", API_TOKEN="hunter2old")
        self.write("home/.netrc", "two\n")
        self.fails("sh", "run.sh", API_TOKEN="other")
        self.assertNotIn("hunter2old", self.prove())

    def test_passwords_of_database_programs(self):
        self.write("run.sh", "[ $MODE = good ] || { echo Error: no entry with $MYSQL_PWD; exit 1; }\n")
        self.passes("sh", "run.sh", MODE="good", MYSQL_PWD="correcthorse")
        self.fails("sh", "run.sh", MODE="evil", MYSQL_PWD="correcthorse")
        self.assertIn("Error: no entry with ***", self.prove())
        for command in ("curl --user bob:hunter22 x", "curl -su bob:hunter22 x"):
            self.assertNotIn("hunter22", redact.command(command.split()))

    def test_link_target_and_unknown_command(self):
        os.symlink("https://bob:hunter2a@h/x", os.path.join(self.dir, "link"))
        self.write("run.sh", '[ "$(readlink link)" = https://bob:hunter2a@h/x ]\n')
        self.passes("sh", "run.sh")
        os.unlink(os.path.join(self.dir, "link"))
        os.symlink("https://bob:hunter2b@h/x", os.path.join(self.dir, "link"))
        shown = self.fails("sh", "run.sh") + self.prove() + self.wy("log").stdout
        self.assertIn("link", shown)
        self.assertNotIn("hunter2", shown)
        self.assertNotIn("hunter2", self.wy("run", "API_TOKEN=hunter2", "x").stderr)

    def test_personal_keys_are_never_copied(self):
        names = [".ssh/work_key", ".ssh/id_rsa", ".kube/config", ".docker/config.json", ".netrc",
                 ".my.cnf", ".s3cfg", ".boto", ".config/rclone/rclone.conf",
                 ".kaggle/kaggle.json", ".composer/auth.json", ".config/sops/age/keys.txt",
                 ".local/share/keyrings/login.keyring"]
        for name in names:
            self.write("home/" + name, f"hunter2 {name}\n")
        self.write("home/work/x", "")
        home = os.path.join(self.dir, "home")
        os.symlink(f"{home}/.ssh/work_key", f"{home}/work/deploy")
        names.append("work/deploy")
        script = " ".join(f"{home}/{name}" for name in names)
        for folder in ("home/work", "home"):  # as a project beside them, and around them
            env = {**self.env, "HOME": home, "WY_STRACE": find_strace()}
            subprocess.run([sys.executable, os.path.join(ROOT, "bin/wy"), "run", "cat",
                            *script.split()], cwd=os.path.join(self.dir, folder), env=env,
                           check=True, capture_output=True)
            store = snapshot.Store(os.path.join(self.dir, folder))
            files = next(store.runs())["files"]
            for name in names:
                entry = files[os.path.join(home, name)]
                self.assertFalse(store.has(entry["hash"]), name)

    def test_nothing_is_left_behind_when_wy_is_stopped(self):
        # The trace holds the name of every file, and must not stay on the disk.
        tmp = os.path.join(self.dir, "tmp")
        os.mkdir(tmp)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            process = subprocess.Popen(
                [sys.executable, os.path.join(ROOT, "bin/wy"), "run", "sh", "-c",
                 f"echo > {tmp}/started; exec sleep 5"], cwd=self.dir,
                env={**self.env, "TMPDIR": tmp}, start_new_session=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            while not os.path.exists(f"{tmp}/started"):
                time.sleep(.02)
            process.send_signal(sig)
            process.wait()
            os.killpg(process.pid, signal.SIGKILL)
            os.unlink(f"{tmp}/started")
            self.assertEqual([f for _, _, files in os.walk(tmp) for f in files], [])

    def test_the_key_never_lands_in_the_project(self):
        self.passes("true", XDG_DATA_HOME="data", HOME=os.path.join(self.dir, "h"),
                    WY_STRACE=find_strace())
        self.assertFalse(os.path.exists(os.path.join(self.dir, "data")))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "h/.local/share/wy/key")))

    def test_dotenv_change_is_proven(self):
        self.write(".env", "MODE=a\nAPI_TOKEN=first11\n")
        self.write("run.sh", "grep -q first1 .env\n")
        self.passes("sh", "run.sh")
        self.write(".env", "MODE=a\nAPI_TOKEN=second2\n")
        self.fails("sh", "run.sh")
        report = self.prove()
        self.assertProven(report, "file .env: modified")
        self.assertIn("line 2: API_TOKEN changed", report)
        self.assertNotIn("second2", report)

    def test_store_from_an_older_version_is_refused(self):
        self.write(".wy/objects/ab/cd", "password=hunter2")
        result = self.wy("run", "true")
        self.assertEqual(result.returncode, 2)
        self.assertIn("did not encrypt", result.stderr)

    def test_store_made_with_another_key_is_refused(self):
        self.passes("true")
        result = self.wy("log", XDG_DATA_HOME=os.path.join(self.dir, "elsewhere"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("different key", result.stderr)

    def test_the_command_cannot_see_the_key_in_the_sandbox(self):
        self.write("conf", "good\n")
        self.write("run.sh", "ls -l /proc/$$/fd | grep -q wy-spec && exit 9\ngrep -q good conf\n")
        self.passes("sh", "run.sh")
        self.write("conf", "evil\n")
        self.fails("sh", "run.sh")
        self.assertProven(self.prove(), "file conf: modified")


class VersionTest(unittest.TestCase):
    def test_documents_agree_on_the_python_version(self):
        def find(name, pattern):
            with open(os.path.join(ROOT, name)) as f:
                return re.findall(pattern, f.read())
        declared = find("pyproject.toml", r'requires-python = ">=([\d.]+)"')
        self.assertEqual(find("README.md", r"Python (3\.\d+)"), declared)
        self.assertIn(declared[0], find(".github/workflows/test.yml", r'"(3\.\d+)"'))


if __name__ == "__main__":
    unittest.main()
