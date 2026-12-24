"""Situations in which wy once gave an answer that was not true."""
import os
import shutil
import socket
import subprocess
import threading
import time
import unittest

from harness import ProjectTest


class HonestProofTest(ProjectTest):
    def path(self, name):
        return os.path.join(self.dir, name)

    def link(self, target, name):
        if os.path.lexists(self.path(name)):
            os.unlink(self.path(name))
        os.symlink(target, self.path(name))

    def case(self, script, change, *expected, good=None, bad=None):
        """script passes with the variables `good`, then change() and `bad` break it."""
        self.write("run.sh", script)
        self.passes("sh", "run.sh", **(good or {}))
        change()
        self.fails("sh", "run.sh", **(bad or {}))
        report = self.prove()
        self.assertProven(report, *expected)
        return report

    # Undoing something halfway made the innocent look guilty.

    def test_folder_moved_behind_a_link(self):
        self.write("data/x", "1\n")
        self.write("conf", "good\n")

        def change():
            shutil.move(self.path("data"), self.path("store"))
            self.link("store", "data")
            self.write("conf", "evil\n")
        self.case("ls data >/dev/null; [ -e data ] && cat data/x && grep -q good conf || exit 1\n",
                  change, "file conf: modified")

    def test_release_link_with_the_old_release_removed(self):
        self.write("rel1/conf", "good\n")
        self.write("rel1/unread", "1\n")
        self.link("rel1", "live")

        def change():
            self.write("rel2/conf", "evil\n")
            self.link("rel2", "live")
            shutil.rmtree(self.path("rel1"))
        report = self.case("ls live/ >/dev/null; grep -q good live/conf\n", change,
                           "file live: was a link to rel1, now a link to rel2",
                           "file rel1/conf: deleted")
        self.assertIn("all of these must be undone", report)

    def test_file_reached_through_a_link(self):
        self.write("src/helper", "ok\n")
        self.write("src/tool", "echo good\n")
        os.mkdir(self.path("bin"))
        self.link("../src/tool", "bin/tool")
        self.case('cat "$(dirname "$(readlink -f bin/tool)")/helper" >/dev/null || exit 3\n'
                  'sh bin/tool | grep -q good\n',
                  lambda: self.write("src/tool", "echo evil\n"), "file bin/tool: modified")
        self.link("../src/new", "bin/tool")
        self.write("src/tool", "echo good\n")
        self.write("src/new", "echo evil\n")
        self.fails("sh", "run.sh")
        self.assertProven(self.prove(), "file bin/tool: was a link to ../src/tool")

    def test_folder_that_became_a_file(self):
        self.write("d/x", "1\n")
        self.write("conf", "good\n")

        def change():
            shutil.rmtree(self.path("d"))
            self.write("d", "")
            self.write("conf", "evil\n")
        self.case("cat d/x 2>/dev/null; grep -q good conf\n", change, "file conf: modified")

    def test_restored_files_keep_their_dates(self):
        # make compares dates, so a restored file must not look newer than it was.
        self.write("source", "1\n")
        self.write("made", "good\n")
        os.utime(self.path("source"), (1000, 1000))

        def change():
            self.write("source", "1 comment\n")
            os.utime(self.path("source"), (1000, 1000))
            self.write("made", "evil\n")
        self.case("cat source >/dev/null; [ source -nt made ] && echo good > made\n"
                  "grep -q good made\n", change, "file made: modified")

    def test_result_that_the_failing_run_built_itself(self):
        # The normal cycle with make: the restored source must be newer than the program.
        self.write("source", "good\n")
        self.case("[ made -nt source ] || cp source made; grep -q good made\n",
                  lambda: self.write("source", "evil\n"), "file source: modified")
        self.fails("sh", "run.sh")  # this time there is nothing to build
        self.assertProven(self.prove(), "file source: modified")

    def test_innocent_question_to_the_network(self):
        # Asking for our own address sends nothing, but fails without a network.
        self.write("conf", "good\n")
        self.write("app.py", "import sys\nsys.exit('good' not in open('conf').read())\n")
        self.passes("python3", "app.py")
        self.write("conf", "evil\n")
        self.write("app.py", "import socket, sys\ns = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
                             "s.connect(('127.0.0.2', 80))\n"
                             "sys.exit('good' not in open('conf').read())\n")
        self.fails("python3", "app.py")
        self.assertNotIn("PROVEN CAUSE", self.prove())
        self.assertProven(self.prove("--network"), "file conf: modified")

    # A file was called new although it had been there all along.

    def test_old_file_read_only_by_the_failing_run(self):
        self.write("handler", "echo sorry\n")

        def change():
            self.write("handler", "echo sorry # comment\n")
        self.case('[ "$MODE" = good ] && exit 0\n. ./handler\nexit 1\n', change,
                  "env MODE: value changed", good={"MODE": "good"}, bad={"MODE": "evil"})

    def test_cause_out_of_sight_is_not_replaced_by_an_old_file(self):
        self.write("handler", "exit 1\n")
        self.write("run.sh", '[ "$(date +%s)" -lt "$1" ] && exit 0\n. ./handler\n')
        deadline = str(int(time.time()) + 2)
        self.passes("sh", "run.sh", deadline)
        self.write("handler", "exit 1 # comment\n")
        time.sleep(2.1)
        report = self.fails("sh", "run.sh", deadline)
        self.assertIn("file handler: changed or added", report)
        self.assertNotIn("PROVEN CAUSE", self.prove())

    # Different failures looked alike, or the same failure looked different.

    def test_innocent_pair_changed_in_step(self):
        for name in ("setting", "render", "golden"):
            self.write(name, "1\n")

        def change():
            for name in ("setting", "render", "golden"):
                self.write(name, "2\n")
        self.case("ok=0; grep -q 1 setting || ok=1; cmp render golden >/dev/null || ok=1\n"
                  "[ $ok = 0 ] || { echo Build failed; exit 1; }\n", change, "file setting: modified")

    def test_two_causes_and_a_pair_that_must_match(self):
        for name in ("color", "core", "plugin"):
            self.write(name, "1\n")

        def change():
            for name in ("color", "core", "plugin"):
                self.write(name, "2\n")
        report = self.case(
            "e=0; cmp core plugin >/dev/null || { echo Error: out of step; e=1; }\n"
            "grep -q 1 core || { echo Error: core; e=1; }\n"
            "grep -q 1 color || { echo Error: color; e=1; }; exit $e\n", change,
            "file color: modified", "file core: modified", "file plugin: modified")
        self.assertNotIn("undoing only this fixes it", report)

    def test_exit_code_that_counts_the_failures(self):
        self.write("a", "1\n")
        self.write("b", "1\n")

        def change():
            self.write("a", "2\n")
            self.write("b", "2\n")
        report = self.case("n=0; grep -q 1 a || n=$((n+1)); grep -q 1 b || n=$((n+1))\n"
                           "[ $n = 0 ] || echo $n bad; exit $n\n", change,
                           "file a: modified", "file b: modified")
        self.assertNotIn("together", report)

    def test_message_that_also_depends_on_a_harmless_change(self):
        self.write("conf", "good\n")
        self.write("banner", "hello\n")

        def change():
            self.write("conf", "evil\n")
            self.write("banner", "welcome\n")
        self.case('grep -q good conf || { echo "Error in $(cat banner)"; exit 1; }; cat banner\n',
                  change, "file conf: modified")

    def test_change_that_only_words_the_message_is_not_a_cause(self):
        self.write("version", "one two\n")
        self.write("conf", "good\n")

        def change():
            self.write("version", "six four\n")
            self.write("conf", "evil\n")
        report = self.case("cat version; grep -q good conf\n", change,
                           "file conf: modified", "file version: modified")
        self.assertNotIn("together", report)
        causes, others = report.split("need not be undone:")
        self.assertIn("file conf: modified", causes)
        self.assertNotIn("file version", causes)
        self.assertIn("Proof: undoing only this makes", others)

    def test_message_in_random_order(self):
        self.write("conf", "good\n")
        for name in "abcd":
            self.write(name, "1\n")

        def change():
            self.write("conf", "evil\n")
            for name in "abcd":
                self.write(name, "2\n")
        self.case("cat a b c d; grep -q good conf || {\n"
                  "echo Error: $(printf 'red\\nblue\\ngreen\\n' | shuf); exit 1; }\n",
                  change, "file conf: modified")

    def test_line_that_is_printed_on_success_too(self):
        self.write("conf", "good\n")
        report = self.case("grep -q good conf; e=$?; [ $e = 0 ] || echo Fail: conf is evil\n"
                           "echo 'ValueError: row 3 skipped'; exit $e\n",
                           lambda: self.write("conf", "evil\n"), "file conf: modified")
        self.assertIn("leads to: Fail: conf is evil", report)

    # The sandbox itself failed, not the command.

    def test_another_exit_code_than_the_recorded_one(self):
        self.write("cache", "off\n")
        self.write("run.sh", "[ $(cat cache) = off ] && exit 0\n[ -e /proc/$1 ] || exit 7\nexit 1\n")
        with subprocess.Popen(["sleep", "50"]) as real:  # cannot be seen in the sandbox
            self.addCleanup(real.kill)
            self.passes("sh", "run.sh", str(real.pid))
            self.write("cache", "on\n")
            self.fails("sh", "run.sh", str(real.pid))
            report = self.prove()
            real.kill()
        self.assertIn("NOT PROVEN", report)
        self.assertIn("exit code 7", report)

    def test_failure_that_comes_from_the_missing_network(self):
        self.write("conf", "off\n")
        self.write("app.py", "import socket, sys\nif 'on' in open('conf').read():\n"
                             "    socket.create_connection(('127.0.0.1', int(sys.argv[1])))\n"
                             "    sys.exit('the row is missing')\n")
        with socket.socket() as service:
            service.bind(("127.0.0.1", 0))
            service.listen(9)
            port = str(service.getsockname()[1])
            self.passes("python3", "app.py", port)
            self.write("conf", "on\n")
            self.fails("python3", "app.py", port)
            report = self.prove()
            self.assertIn("NOT PROVEN", report)
            self.assertIn(f"127.0.0.1:{port}", report)
            self.assertIn("leads to: the row is missing", self.prove("--network"))

    def test_service_that_both_runs_used(self):
        self.write("app.py", "import socket, sys\ntry:\n"
                             "    s = socket.create_connection(('127.0.0.1', int(sys.argv[1])))\n"
                             "except OSError:\n    sys.exit(0)\n"
                             "sys.exit(s.recv(9) != b'good')\n")
        answer = [b"good"]
        with socket.create_server(("127.0.0.1", 0)) as service:
            def serve():
                while True:
                    try:
                        client, _ = service.accept()
                    except OSError:
                        return
                    client.sendall(answer[0])
                    client.close()
            threading.Thread(target=serve, daemon=True).start()
            port = str(service.getsockname()[1])
            self.passes("python3", "app.py", port)
            with open(self.path("app.py")) as f:
                text = f.read()
            self.write("app.py", text.replace("    sys.exit(0)", "    raise"))
            answer[0] = b"evil"  # the true cause
            self.fails("python3", "app.py", port)
            report = self.prove()
            self.write("app.py", text.replace("    sys.exit(0)", "    sys.exit('try later')"))
            self.fails("python3", "app.py", port)
            self.assertIn("Check that you saw this error too", self.prove())
            service.shutdown(socket.SHUT_RDWR)
        self.assertNotIn("PROVEN CAUSE", report)
        self.assertIn(f"127.0.0.1:{port}", report)

    def test_own_server_needs_no_network(self):
        self.write("conf", "off\n")
        self.write("app.py", "import socket\nif 'on' in open('conf').read():\n"
                             "    s = socket.create_server(('127.0.0.1', 0))\n"
                             "    socket.create_connection(s.getsockname())\n    1 / 0\n")
        self.passes("python3", "app.py")
        self.write("conf", "on\n")
        self.fails("python3", "app.py")
        self.assertProven(self.prove(), "file conf: modified")

    def test_limit_of_the_sandbox_is_not_blamed_on_a_change(self):
        # os.rename() of a folder that was there before does not work on an overlay.
        self.write("dist/x", "1\n")
        self.write("conf", "good\n")
        self.write("extra", "off\n")
        self.write("app.py", "import os, sys\nif 'on' in open('extra').read():\n"
                             "    os.rename('dist', 'old'); os.rename('old', 'dist')\n"
                             "sys.exit('good' not in open('conf').read())\n")
        self.passes("python3", "app.py")
        self.write("conf", "evil\n")
        self.write("extra", "on\n")
        self.fails("python3", "app.py")
        report = self.prove()
        self.assertNotIn("PROVEN CAUSE", report)
        self.assertIn("The sandbox cannot do something", report)

    def test_slow_success_and_quick_failure(self):
        from wy import prove, snapshot
        self.write("conf", "good\n")
        self.write("run.sh", "grep -q good conf || exit 1; sleep 3\n")
        self.passes("sh", "run.sh")
        self.write("conf", "evil\n")
        self.fails("sh", "run.sh")
        store = snapshot.Store(self.dir)
        bad, good = store.runs()
        lab = prove.Lab(store, good, prove.current_state(store, good, bad))
        self.assertGreater(lab.timeout, 25)

    # Packages.

    def test_same_package_in_another_folder(self):
        self.make_venv()
        for folder, version in (("a", "2.0"), ("z", "1.0")):
            self.install("lib", version, f"V = '{version}'\n")
            shutil.copytree(self.site, self.path(f"{folder}/site-packages"))
        for entry in os.listdir(self.site):
            shutil.rmtree(os.path.join(self.site, entry))
        self.write("app.py", "import lib\nassert lib.V == '1.0'\n")
        self.passes(self.python, "app.py", PYTHONPATH=self.path("z/site-packages"))
        self.fails(self.python, "app.py", PYTHONPATH=self.path("a/site-packages"))
        self.assertProven(self.prove(), "env PYTHONPATH: value changed")

    def test_package_replaced_by_one_with_the_same_files(self):
        self.make_venv()
        self.install("foo", "1.0", "MODE = 'old'\n")
        self.write("app.py", "import foo\nassert foo.MODE == 'old'\n")
        self.passes(self.python, "app.py")
        self.install("foo", "2.0", "MODE = 'new'\n")
        old = os.path.join(self.site, "foo-2.0.dist-info")
        new = os.path.join(self.site, "foo_binary-2.0.dist-info")
        os.rename(old, new)
        for name in ("METADATA", "RECORD"):
            with open(os.path.join(new, name)) as f:
                text = f.read()
            with open(os.path.join(new, name), "w") as f:
                f.write(text.replace("Name: foo", "Name: foo-binary").replace("foo-2.0", "foo_binary-2.0"))
        self.fails(self.python, "app.py")
        report = self.prove()
        self.assertIn("Proof: undoing only", report)
        self.assertIn("package foo: removed (was 1.0)", report)


if __name__ == "__main__":
    unittest.main()
