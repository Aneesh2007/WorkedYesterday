"""Without --network, a rerun must not reach anything outside the sandbox."""
import os
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from harness import ROOT, ProjectTest
from wy.tracer import find_strace

ASK = """\
import socket, sys
s = socket.socket(socket.AF_UNIX)
try:
    s.connect(sys.argv[1])
except OSError as error:
    print(error)
"""


class IsolationTest(ProjectTest):
    def outside_folders(self):
        """Folders we may write to, without root, that are not the project's.

        The tests pretend that the home folder is elsewhere, so the real one
        stands for any other place on the disk, such as /var/lib/mysql.
        """
        self.env.update(HOME=self.dir, WY_STRACE=find_strace())
        places = [pwd.getpwuid(os.getuid()).pw_dir, f"/run/user/{os.getuid()}", "/run/lock",
                  "/var/tmp", "/tmp"]
        for place in places:
            if os.access(place, os.W_OK):
                folder = tempfile.mkdtemp(prefix="wy-test-", dir=place)
                self.addCleanup(shutil.rmtree, folder)
                yield folder

    def listen(self, path):
        """A real server. Returns the list it adds to whenever it is reached."""
        server, visits = socket.socket(socket.AF_UNIX), []
        server.bind(path)
        server.listen(100)

        def serve():
            while True:
                try:
                    server.accept()[0].close()
                except OSError:
                    return
                visits.append(path)
        threading.Thread(target=serve, daemon=True).start()
        self.addCleanup(server.close)
        self.addCleanup(server.shutdown, socket.SHUT_RDWR)
        return visits

    def break_config(self, script):
        self.write("ask.py", ASK)
        self.write("conf", "good\n")
        self.write("run.sh", script + "\ngrep -q good conf\n")
        self.passes("sh", "run.sh")
        self.write("conf", "evil\n")
        self.fails("sh", "run.sh")

    def test_local_services_are_never_reached(self):
        paths = [os.path.join(folder, "s") for folder in self.outside_folders()]
        self.assertGreater(len(paths), 2)
        servers = [self.listen(path) for path in paths]
        self.break_config("\n".join(f"python3 ask.py {path}" for path in paths))
        self.assertTrue(all(servers), "a normal run must reach every server")
        for visits in servers:
            visits.clear()
        self.assertProven(self.prove(), "file conf: modified")
        self.assertEqual(sum(servers, []), [])

    def test_named_pipes_do_not_reach_a_real_reader(self):
        pipes = []
        for folder in self.outside_folders():
            pipes.append(os.path.join(folder, "pipe"))
            os.mkfifo(pipes[-1])
        readers = [os.open(pipe, os.O_RDWR | os.O_NONBLOCK) for pipe in pipes]
        for reader in readers:
            self.addCleanup(os.close, reader)
        self.break_config("\n".join(f"timeout 0.2 sh -c 'echo hello > {p}'" for p in pipes))
        for reader in readers:
            self.assertEqual(os.read(reader, 100), b"hello\n" * 2)  # two normal runs
        self.assertProven(self.prove(), "file conf: modified")
        for reader in readers:
            self.assertRaises(BlockingIOError, os.read, reader, 100)

    def test_real_processes_cannot_be_killed(self):
        self.write("kill.sh", "")
        self.break_config(". ./kill.sh")
        with subprocess.Popen(["sleep", "60"]) as victim:
            self.addCleanup(victim.kill)
            self.write("kill.sh", f"kill -9 {victim.pid}\n")
            self.prove()
            alive = victim.poll() is None
            victim.kill()
        self.assertTrue(alive)

    def test_nothing_is_left_running(self):
        self.write("start.sh", "")
        self.break_config(". ./start.sh")
        name = f"sleep 43{os.getpid()}"
        self.write("start.sh", f"setsid {name} >/dev/null 2>&1 &\n")
        self.assertProven(self.prove(), "file conf: modified")
        left = subprocess.run(["pgrep", "-f", name], capture_output=True, text=True).stdout
        for pid in left.split():
            os.kill(int(pid), signal.SIGKILL)
        self.assertEqual(left, "")

    def test_command_stops_when_wy_is_killed(self):
        self.write("wait.sh", "")
        self.break_config(". ./wait.sh")
        name = f"sleep 44{os.getpid()}"
        self.write("wait.sh", f"exec {name}\n")

        def running():
            return subprocess.run(["pgrep", "-f", f"^{name}"], capture_output=True).stdout
        process = subprocess.Popen([sys.executable, os.path.join(ROOT, "bin/wy"), "prove"],
                                   cwd=self.dir, env=self.env, stderr=subprocess.DEVNULL)
        while not running() and process.poll() is None:
            time.sleep(.05)
        process.kill()
        process.wait()
        for _ in range(40):
            if not running():
                break
            time.sleep(.05)
        left = running()
        for pid in left.split():
            os.kill(int(pid), signal.SIGKILL)
        self.assertEqual(left, b"")

    def test_sockets_the_command_makes_itself_still_work(self):
        self.write("own.py", """\
import os, socket, sys, threading
for path in (os.path.join(sys.argv[1], "own.sock"), "/tmp/wy-own.sock", "\\0wy-own"):
    if os.path.exists(path):
        os.unlink(path)
    server = socket.socket(socket.AF_UNIX)
    server.bind(path)
    server.listen()
    threading.Thread(target=lambda: server.accept()[0].sendall(b"hi")).start()
    client = socket.socket(socket.AF_UNIX)
    client.connect(path)
    assert client.recv(2) == b"hi"
    if path[0] == "/":
        os.unlink(path)
""")
        self.break_config(f"python3 own.py {self.dir} || exit 9")
        self.assertProven(self.prove(), "file conf: modified")

    def test_folders_of_other_users_stay_closed(self):
        # Not /opt: on GitHub's machines everyone may write there.
        if os.access("/etc", os.W_OK):
            self.skipTest("root may write everywhere")
        self.addCleanup(lambda: os.path.exists("/var/tmp/wy-test") and os.unlink("/var/tmp/wy-test"))
        self.break_config("touch /etc/wy-test /var/tmp/wy-test 2>errors; "
                          "[ -e /var/tmp/wy-test ] || exit 8; grep -q /etc errors || exit 9")
        self.assertProven(self.prove(), "file conf: modified")

    def test_endless_output_does_not_fill_the_disk(self):
        self.break_config("")
        self.write("run.sh", "grep -q good conf || { head -c 300000000 /dev/zero; exit 1; }\n")
        self.write("conf", "good\n")
        self.passes("sh", "run.sh")
        self.write("conf", "evil\n")
        subprocess.run([sys.executable, os.path.join(ROOT, "bin/wy"), "run", "sh", "run.sh"],
                       cwd=self.dir, env=self.env, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        free = lowest = shutil.disk_usage("/tmp").free
        process = subprocess.Popen([sys.executable, os.path.join(ROOT, "bin/wy"), "prove"],
                                   cwd=self.dir, env=self.env, stderr=subprocess.PIPE, text=True)
        while process.poll() is None:
            lowest = min(lowest, shutil.disk_usage("/tmp").free)
            time.sleep(.01)
        with process.stderr:
            self.assertProven(process.stderr.read(), "file conf: modified")
        self.assertLess(free - lowest, 100_000_000)

    def test_other_terminals_and_the_login_keyring_are_out_of_reach(self):
        import pty
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        self.break_config(f"echo hello > {os.ttyname(slave)}; "
                          "python3 -c 'import pty; pty.openpty()' || exit 9")
        os.set_blocking(master, False)
        while True:
            try:
                os.read(master, 1000)
            except BlockingIOError:
                break
        self.assertProven(self.prove(), "file conf: modified")
        with self.assertRaises(BlockingIOError):
            os.read(master, 1000)

    def test_killed_command_reports_the_same_code_as_a_normal_run(self):
        self.write("conf", "good\n")
        self.write("run.sh", "grep -q good conf || kill -9 $$\n")
        self.passes("sh", "run.sh")
        self.write("conf", "evil\n")
        self.assertIn("exit code 137", self.fails("sh", "run.sh"))
        self.assertProven(self.prove(), "file conf: modified")

    def test_network_option_warns_about_real_services(self):
        self.break_config("")
        self.assertNotIn("WARNING", self.prove())
        report = self.prove("--network")
        self.assertIn("WARNING", report)
        self.assertIn("real database", report)


if __name__ == "__main__":
    unittest.main()
