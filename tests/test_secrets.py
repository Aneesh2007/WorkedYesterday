"""Secrets must never be printed, and never stored in a readable form."""
import hashlib
import os
import re
import stat
import unittest

from harness import ROOT, ProjectTest
from wy import crypto, redact, snapshot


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

    def test_ordinary_changes_are_still_shown(self):
        self.assertEqual(redact.diff("c.json", '{"tax": 0.18}\n', '{"tax": 0.28}\n'),
                         ['-{"tax": 0.18}', '+{"tax": 0.28}'])
        self.assertEqual(redact.diff("a.py", "def f(token):\n    return 1\n",
                                     "def f(token):\n    return 2\n"),
                         ["-    return 1", "+    return 2"])

    def test_names_are_kept_so_the_report_is_still_useful(self):
        shown = redact.diff("s.ini", "password=aaaa\nold_key=1\n", "password=bbbb\n")
        self.assertEqual(shown[:2], ["line 1: password changed", "old line 2: old_key removed"])

    def test_messages_and_commands(self):
        self.assertEqual(redact.text("login failed for hunter2", {"hunter2"}),
                         "login failed for ***")
        self.assertNotIn("abcd", redact.text("bad password='abcd' at postgres://u:abcd@h/x"))
        same = "TokenError: unexpected end of input"
        self.assertEqual(redact.text(same), same)
        self.assertEqual(redact.command(["app", "--password", "abcd", "--token=abcd", "-v", "a b"]),
                         "app --password *** --token=*** -v 'a b'")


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
