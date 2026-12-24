"""The trace parser, tested on small hand-written strace logs."""
import unittest

from wy.tracer import parse


def trace(text):
    return parse(text.strip().splitlines(), "/start")


class ParserTest(unittest.TestCase):
    def test_read_and_missing(self):
        t = trace('''
1   openat(AT_FDCWD</work>, "a.txt", O_RDONLY|O_CLOEXEC) = 3</work/a.txt>
1   openat(AT_FDCWD</work>, "/etc/b", O_RDONLY) = -1 ENOENT (No such file or directory)
1   newfstatat(AT_FDCWD</work>, "c", 0x7ffe, 0) = -1 ENOENT (No such file or directory)
''')
        self.assertEqual(t.reads, {"/work/a.txt"})
        self.assertEqual(t.missing, {"/etc/b", "/work/c"})

    def test_own_output_is_not_an_input(self):
        t = trace('''
1   openat(AT_FDCWD</w>, "out", O_WRONLY|O_CREAT|O_TRUNC, 0666) = 3</w/out>
1   openat(AT_FDCWD</w>, "out", O_RDONLY) = 3</w/out>
''')
        self.assertEqual(t.reads, set())
        self.assertEqual(t.writes, {"/w/out"})

    def test_read_then_written_is_flagged(self):
        t = trace('''
1   openat(AT_FDCWD</w>, "cache", O_RDONLY) = 3</w/cache>
1   openat(AT_FDCWD</w>, "cache", O_WRONLY|O_TRUNC) = 3</w/cache>
''')
        self.assertEqual(t.modified_inputs, {"/w/cache"})

    def test_database_opened_read_write_is_an_input(self):
        t = trace('''
1   openat(AT_FDCWD</w>, "app.db", O_RDWR|O_CREAT, 0644) = 3</w/app.db>
1   openat(AT_FDCWD</w>, "tmp1", O_RDWR|O_CREAT|O_EXCL, 0600) = 4</w/tmp1>
''')
        self.assertEqual(t.reads, {"/w/app.db"})

    def test_atomic_rename_counts_as_a_write(self):
        t = trace('''
1   openat(AT_FDCWD</w>, "f.tmp", O_WRONLY|O_CREAT|O_EXCL, 0666) = 3</w/f.tmp>
1   rename("/w/f.tmp", "/w/f") = 0
1   openat(AT_FDCWD</w>, "f", O_RDONLY) = 3</w/f>
''')
        self.assertEqual(t.reads, set())
        self.assertIn("/w/f", t.writes)

    def test_interleaved_processes_are_rejoined(self):
        t = trace('''
7   openat(AT_FDCWD</w>, "slow", O_RDONLY <unfinished ...>
8   openat(AT_FDCWD</w>, "fast", O_RDONLY) = 3</w/fast>
7   <... openat resumed>) = 4</w/slow>
''')
        self.assertEqual(t.reads, {"/w/slow", "/w/fast"})

    def test_child_inherits_directory_then_changes_it(self):
        t = trace('''
1   chdir("/proj") = 0
1   vfork( <unfinished ...>
2   chdir("sub") = 0
2   execve("./tool", ["./tool"], 0x7ff /* 9 vars */) = 0
1   <... vfork resumed>) = 2
1   execve("./main", ["./main"], 0x7ff /* 9 vars */) = 0
''')
        self.assertEqual(t.programs, {"/proj/sub/tool", "/proj/main"})

    def test_odd_file_names(self):
        t = trace(r'''
1   openat(AT_FDCWD</w>, "caf\303\251 \"x\", y) = 3", O_RDONLY) = 3</w/z>
''')
        self.assertEqual(t.reads, {'/w/café "x", y) = 3'})

    def test_names_and_existence_are_noticed(self):
        t = trace('''
1   openat(AT_FDCWD</w>, "d", O_RDONLY|O_DIRECTORY) = 3</w/d>
1   getdents64(3</w/d>, 0x5d93 /* 4 entries */, 32768) = 96
1   newfstatat(AT_FDCWD</w>, "marker", {st_mode=S_IFREG|0644, ...}, 0) = 0
1   mkdir("own", 0777) = 0
1   openat(AT_FDCWD</w>, "own", O_RDONLY|O_DIRECTORY) = 3</w/own>
1   getdents64(3</w/own>, 0x5d93 /* 2 entries */, 32768) = 48
''')
        self.assertEqual(t.listed, {"/w/d"})
        self.assertEqual(t.found, {"/w/marker"})
        self.assertEqual(t.writes, {"/w/own"})

    def test_services_outside_the_command(self):
        t = trace('''
1   openat(AT_FDCWD</w>, "x", O_RDONLY) = 3</w/x>
1   socket(AF_INET, SOCK_DGRAM|SOCK_CLOEXEC, IPPROTO_IP) = 3<socket:[7]>
1   connect(3<socket:[7]>, {sa_family=AF_INET, sin_port=htons(80), sin_addr=inet_addr("8.8.8.8")}, 16) = 0
1   connect(3<socket:[7]>, {sa_family=AF_INET, sin_port=htons(53), sin_addr=inet_addr("10.0.0.1")}, 16) = 0
1   connect(4<socket:[8]>, {sa_family=AF_INET, sin_port=htons(5432), sin_addr=inet_addr("127.0.0.1")}, 16) = -1 EINPROGRESS (Operation now in progress)
1   connect(4<socket:[8]>, {sa_family=AF_INET, sin_port=htons(81), sin_addr=inet_addr("127.0.0.1")}, 16) = -1 ECONNREFUSED (Connection refused)
1   connect(5<socket:[9]>, {sa_family=AF_UNIX, sun_path="/run/db.sock"}, 110) = 0
1   connect(5<socket:[9]>, {sa_family=AF_UNIX, sun_path="/run/nscd/socket"}, 110) = 0
1   bind(6<socket:[10]>, {sa_family=AF_UNIX, sun_path="own.sock"}, 110) = 0
1   connect(5<socket:[9]>, {sa_family=AF_UNIX, sun_path="/w/own.sock"}, 110) = 0
1   bind(6<socket:[11]>, {sa_family=AF_INET6, sin6_port=htons(8000), sin6_flowinfo=htonl(0), inet_pton(AF_INET6, "::", &sin6_addr), sin6_scope_id=0}, 28) = 0
1   connect(5<socket:[12]>, {sa_family=AF_INET6, sin6_port=htons(8000), sin6_flowinfo=htonl(0), inet_pton(AF_INET6, "::1", &sin6_addr), sin6_scope_id=0}, 28) = 0
''')
        self.assertEqual(t.services, {"10.0.0.1:53", "127.0.0.1:5432", "/run/db.sock"})

    def test_kernel_views_are_ignored(self):
        t = trace('1   openat(AT_FDCWD</w>, "/proc/self/maps", O_RDONLY) = 3</proc/1/maps>')
        self.assertEqual(t.reads, set())


if __name__ == "__main__":
    unittest.main()
