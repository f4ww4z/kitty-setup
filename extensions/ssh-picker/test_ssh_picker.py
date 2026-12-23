"""Tests. The end-to-end ones run the picker in a pty with fake ssh and kitten,
so no connection is ever opened."""
import fcntl
import json
import os
import pty
import re
import select
import shutil
import signal
import struct
import sys
import tempfile
import termios
import time
import unittest
from unittest import mock

import ssh_picker

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ssh_picker.py")

# Logs its arguments and any input left over from the picker; exit statuses are
# taken one per run from the "codes" file.
FAKE = '''#!{python}
import json, os, select, sys
root = {root!r}
args = sys.argv[1:]
program = os.path.basename(sys.argv[0])
if program == "ssh" and args[:1] == ["-G"]:
    name = args[-1]
    print("hostname " + name + ".example.com")
    print("user tester")
    print("port 2222")
    print("proxyjump none")
    for i in range(3):
        print("identityfile ~/.ssh/default%d" % i)
    sys.exit(0)
left = b""
if select.select([0], [], [], 0.1)[0]:
    left = os.read(0, 4096)
with open(root + "/log", "a") as f:
    f.write(json.dumps([program, args, left.decode("latin-1")]) + "\\n")
try:
    with open(root + "/codes") as f:
        codes = f.read().split()
except OSError:
    codes = []
with open(root + "/codes", "w") as f:
    f.write(" ".join(codes[1:]))
sys.exit(int(codes[0]) if codes else 0)
'''


def screen(output, cols, rows):
    """The text grid of the last frame drawn."""
    frame = output.rsplit("\x1b[?2026h", 1)[-1].split("\x1b[?2026l")[0]
    grid = [[" "] * cols for _ in range(rows)]
    x = y = 0
    for match in re.finditer(r"\x1b\[([0-?]*)([@-~])|([^\x1b])", frame):
        params, final, char = match.groups()
        if char:
            width = ssh_picker.char_width(char)
            if width and x < cols and y < rows:
                grid[y][x] = char
                if width == 2 and x + 1 < cols:
                    grid[y][x + 1] = ""
            x += width
        elif final == "H":
            y, x = [int(p) - 1 for p in params.split(";")] if params else (0, 0)
    return ["".join(row) for row in grid]


class Temp(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)

    def write(self, name, text):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path


class ParserTest(Temp):
    def parse(self, text):
        with mock.patch.dict(os.environ, {"HOME": self.root}):
            return ssh_picker.parse_config(self.write("config", text))

    def test_syntax(self):
        hosts = self.parse(
            '# comment\n'
            'Host one two "three"  # trailing\n'
            '  HostName=192.0.2.1\n'
            '  User = "admin" # note\n'
            '  Port\t2200\n'
            '  ProxyCommand nc "%h" %p\n'
            'Host *.example.com ?x !no -bad web\n'
            '  HostName web#1.example.com\n')
        self.assertEqual(list(hosts), ["one", "two", "three", "web"])
        self.assertEqual(hosts["two"]["hostname"], "192.0.2.1")
        self.assertEqual(hosts["two"]["user"], "admin")
        self.assertEqual(hosts["two"]["port"], "2200")
        self.assertEqual(hosts["one"]["proxycommand"], 'nc "%h" %p')
        self.assertEqual(hosts["web"]["hostname"], "web#1.example.com")

    def test_first_value_wins_and_match_ignored(self):
        self.write("other", "Host hidden\n")
        hosts = self.parse(
            f"Host a\n User first\n User second\n"
            f"Match host a\n Port 1\n Include {self.root}/other\n"
            f"Host a\n User third\n Port 2\n")
        self.assertEqual(list(hosts), ["a"])
        self.assertEqual((hosts["a"]["user"], hosts["a"]["port"]), ("first", "2"))

    def test_include(self):
        self.write(".ssh/conf.d/b.conf", "Host b\n")
        self.write(".ssh/conf.d/a.conf", "User inc\nHost a\n")
        self.write(".ssh/home", "Host h\nInclude config\nInclude ../config\n")
        hosts = self.parse(
            "Host top\nInclude conf.d/*.conf ~/.ssh/home missing\n Port 9\n")
        self.assertEqual(list(hosts), ["top", "a", "b", "h"])
        self.assertEqual(hosts["top"]["user"], "inc")
        self.assertEqual(hosts["top"]["port"], "9")
        self.assertTrue(hosts["a"]["file"].endswith("a.conf"))

    def test_recursion_guard(self):
        path = self.write("loop", "")
        self.write("loop", f"Host x\nInclude {path}\n")
        self.assertEqual(list(ssh_picker.parse_config(path)), ["x"])

    def test_resolve_fallback_and_none(self):
        options = {"hostname": "%h.example.com", "proxyjump": "none",
                   "identityfile": ["~/.ssh/k"]}
        with mock.patch.object(ssh_picker.subprocess, "run", side_effect=OSError):
            detail = ssh_picker.resolve("a", options, [])
        self.assertEqual(detail["hostname"], "a.example.com")
        self.assertEqual((detail["port"], detail["proxyjump"]), ("22", ""))
        self.assertEqual(detail["identity"], "~/.ssh/k")


class RecentTest(Temp):
    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.root})
        patch.start()
        self.addCleanup(patch.stop)

    def test_migration_keeps_order(self):
        self.write("kitty-ssh-recent.json", '["b", "a", "c"]')
        self.assertEqual(list(ssh_picker.load_recent().items()),
                         [("b", 0), ("a", 0), ("c", 0)])
        ssh_picker.save_recent("c")
        recent = ssh_picker.load_recent()
        self.assertEqual(list(recent), ["c", "b", "a"])
        self.assertGreater(recent["c"], 0)
        self.assertEqual(os.listdir(self.root), ["kitty-ssh-recent.json"])

    def test_corrupt(self):
        for text in ("{", "3", "null", "[1, {}]", "[" * 100000):
            self.write("kitty-ssh-recent.json", text)
            self.assertEqual(ssh_picker.load_recent(), {})
        self.write("kitty-ssh-recent.json", '{"a": "x", "b": Infinity, "c": 5}')
        self.assertEqual(ssh_picker.load_recent(), {"c": 5, "a": 0, "b": 0})

    def test_order_and_age(self):
        hosts = {f"h{i}": {} for i in range(12)}
        stamps = {f"h{i}": 100 - i for i in range(11, 1, -1)}
        stamps = dict(sorted(stamps.items(), key=lambda item: -item[1]))
        picker = ssh_picker.Picker(hosts, stamps, None)
        self.assertEqual(picker.names[:10],
                         [f"h{i}" for i in range(2, 10)] + ["h0", "h1"])
        self.assertEqual(ssh_picker.ago(0, 3 * 3600 + 5), "3h ago")


class DecoderTest(unittest.TestCase):
    def decode(self, *chunks):
        decoder = ssh_picker.Decoder()
        events = [e for chunk in chunks for e in decoder.feed(chunk)]
        return events + decoder.timeout()

    def test_keys(self):
        data = (b"\x1b[A\x1bOB\x1b[H\x1bOF\x1b[1~\x1b[4~\x1b[5~\x1b[6~"
                b"\x10\x0e\x15\x7f\r\x03")
        self.assertEqual([e[1] for e in self.decode(data)], [
            "up", "down", "home", "end", "home", "end", "pgup", "pgdn",
            "up", "down", "clear", "backspace", "enter", "close"])

    def test_split_utf8_and_sequences(self):
        self.assertEqual(self.decode(b"\xc3", b"\xa9"), [("char", "é")])
        self.assertEqual(self.decode(b"\x1b", b"[", b"A"), [("key", "up")])
        self.assertEqual(self.decode(b"\x1b[<0;5", b";3m"),
                         [("mouse", 0, 4, 2, False)])

    def test_unknown_and_incomplete_are_never_typed(self):
        for data in (b"\x1b[1;5A", b"\x1b[200~", b"\x1b[?62;4c", b"\x1bx",
                     b"\x1b[M !!", b"\x1b]11;rgb:0/0/0\x1b\\", b"\x1bP1+r\x07",
                     b"\x1b[<0;1", b"\x1b[", b"\x1bO", b"\x01\x1a"):
            self.assertEqual(self.decode(data), [], data)

    def test_escape(self):
        self.assertEqual(self.decode(b"\x1b"), [("key", "close")])
        self.assertEqual(self.decode(b"\x1b[1\x1b"), [("key", "close")])


class PickerTest(unittest.TestCase):
    def test_every_size_draws_inside_the_screen(self):
        detail = {"hostname": "x\x1b" * 9, "user": "u", "port": "22",
                  "identity": "k", "proxyjump": "j", "proxycommand": "c " * 200}
        picker = ssh_picker.Picker(
            {"host-%d" % i: {} for i in range(50)}, {"host-3": 1},
            lambda *_: {k: ssh_picker.clean(v) for k, v in detail.items()})
        for cols in (1, 2, 5, 12, 23, 24, 40, 69, 70, 88, 200):
            for rows in (1, 2, 5, 6, 10, 28, 60):
                picker.resize(cols, rows)
                for event in (("key", "end"), ("char", "h"), ("char", "界"),
                              ("key", "clear"), ("mouse", 65, 1, 3, True)):
                    picker.handle(event)
                    for y, x in re.findall(r"\x1b\[(\d+);(\d+)H", picker.render()):
                        self.assertTrue(int(y) <= rows and int(x) <= cols)

    def test_release_must_match_press(self):
        picker = ssh_picker.Picker({"a": {}, "b": {}}, {}, None)
        x, y = picker.list_x + 3, picker.list_y
        self.assertIsNone(picker.handle(("mouse", 0, x, y, True)))
        self.assertIsNone(picker.handle(("mouse", 0, x, y + 1, False)))
        self.assertIsNone(picker.handle(("mouse", 0, x, y, False)))
        self.assertIsNone(picker.handle(("mouse", 2, x, y, False)))
        picker.handle(("mouse", 0, x, y + 1, True))
        self.assertEqual(picker.handle(("mouse", 0, x, y + 1, False)),
                         ("connect", "b"))


class Session:
    def __init__(self, argv, env, cols, rows):
        self.cols, self.rows, self.output, self.status = cols, rows, "", None
        ready_read, ready_write = os.pipe()
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.close(ready_write)
            os.read(ready_read, 1)  # wait until the window has its size
            os.execve(argv[0], argv, env)
        os.close(ready_read)
        self.size(cols, rows)
        os.write(ready_write, b".")
        os.close(ready_write)
        self.original = termios.tcgetattr(self.fd)

    def size(self, cols, rows):
        self.cols, self.rows = cols, rows
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0))

    def read(self, timeout):
        if not select.select([self.fd], [], [], timeout)[0]:
            return True
        try:
            data = os.read(self.fd, 65536)
        except OSError:
            return False
        self.output += data.decode("utf-8", "replace")
        return bool(data)

    def expect(self, condition, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if condition():
                return
            if not self.read(0.05) and not condition():
                break
        raise AssertionError("timed out; output: %r" % self.output[-2000:])

    def see(self, text):
        self.expect(lambda: text in "\n".join(self.screen()))

    def screen(self):
        return screen(self.output, self.cols, self.rows)

    def send(self, text):
        os.write(self.fd, text.encode())

    def find(self, text):
        """1-based mouse coordinates of the first occurrence, left pane first."""
        for y, row in enumerate(self.screen()):
            if text in row:
                return row.index(text) + 1, y + 1
        raise AssertionError(f"{text!r} is not on screen")

    def mouse(self, button, x, y, final="M"):
        self.send(f"\x1b[<{button};{x};{y}{final}")

    def wait(self):
        end = time.time() + 10
        while time.time() < end:
            self.read(0.05)
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                while self.read(0.05) and select.select([self.fd], [], [], 0)[0]:
                    pass
                self.status = os.waitstatus_to_exitcode(status)
                return self.status
        raise AssertionError("did not exit: %r" % self.output[-2000:])

    def close(self):
        if self.status is None:
            try:
                os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
        os.close(self.fd)


class EndToEndTest(Temp):
    NAMES = ["host-%02d" % i for i in range(40)]

    def setUp(self):
        super().setUp()
        for program in ("ssh", "kitten"):
            path = self.write("bin/" + program,
                              FAKE.format(python=sys.executable, root=self.root))
            os.chmod(path, 0o755)
        self.config = self.write(
            "config", "".join(f"Host {n}\n User u\n" for n in self.NAMES))
        # PATH holds only the fakes, so a real ssh cannot be reached.
        self.env = {"PATH": self.root + "/bin", "HOME": self.root,
                    "XDG_STATE_HOME": self.root + "/state", "TERM": "xterm-kitty",
                    "KITTY_WINDOW_ID": "1", "LANG": "C.UTF-8"}

    def start(self, *args, cols=120, rows=40):
        args = args or ("-F", self.config)
        session = Session([sys.executable, SCRIPT, *args], self.env, cols, rows)
        self.addCleanup(session.close)
        return session

    def log(self):
        try:
            with open(self.root + "/log") as f:
                return [json.loads(line) for line in f]
        except OSError:
            return []

    def assert_connected(self, session, name, program="kitten"):
        self.assertEqual(session.wait(), 0)
        prefix = ["ssh"] if program == "kitten" else []
        self.assertEqual(self.log(),
                         [[program, prefix + ["-F", self.config, name], ""]])
        with open(self.root + "/state/kitty-ssh-recent.json") as f:
            self.assertEqual(list(json.load(f)), [name])

    def assert_restored(self, session):
        self.assertIn(ssh_picker.LEAVE_SCREEN, session.output)

    def test_click_connects_that_host(self):
        session = self.start()
        session.see("40/40")
        session.see("host-00.example.com")
        session.see("2222")
        self.assertNotIn("Identity", "\n".join(session.screen()))
        self.assertNotIn("Jump Host", "\n".join(session.screen()))
        x, y = session.find("host-03")
        session.mouse(35, x, y)
        session.see("host-03.example.com")
        session.mouse(0, x, y)
        time.sleep(0.2)
        self.assertEqual(self.log(), [])  # nothing on press
        session.mouse(0, x, y, "m")
        self.assert_connected(session, "host-03")
        self.assert_restored(session)
        self.assertIn("\x1b]2;host-03\x07", session.output)

    def test_wheel_then_click(self):
        session = self.start()
        session.see("40/40")
        x, y = session.find("host-02")
        session.mouse(65, x, y)
        session.expect(lambda: "host-05" in session.screen()[y - 1])
        session.see("host-05.example.com")
        session.mouse(0, x, y)
        session.mouse(0, x, y, "m")
        self.assert_connected(session, "host-05")

    def test_filter_and_enter_without_kitty(self):
        del self.env["KITTY_WINDOW_ID"]
        session = self.start()
        session.see("40/40")
        session.send("host u@ 17")
        session.see("1/40")
        session.send("\r")
        self.assert_connected(session, "host-17", program="ssh")

    def test_escape_and_ctrl_c_close(self):
        for key in ("\x1b", "\x03"):
            session = self.start()
            session.see("40/40")
            session.send(key)
            self.assertEqual(session.wait(), 0)
            self.assert_restored(session)
            self.assertEqual(self.log(), [])

    def test_resize(self):
        session = self.start()
        session.see("Configuration Metadata")
        session.size(60, 20)
        session.expect(lambda: session.screen()[0].startswith("╭")
                       and session.screen()[19].endswith("╯"))
        self.assertNotIn("Metadata", "\n".join(session.screen()))
        session.size(200, 50)
        session.see("Configuration Metadata")
        session.send("\x1b")
        session.wait()

    def test_reconnect_prompt(self):
        self.write("codes", "255 255 0")
        session = self.start()
        session.see("40/40")
        session.send("\r")
        for count in (1, 2):
            session.expect(lambda: session.output.count("q = close") == count)
            session.send("\n")
        self.assertEqual(session.wait(), 0)
        self.assertEqual(len(self.log()), 3)

    def test_reconnect_prompt_quit(self):
        self.write("codes", "255")
        session = self.start()
        session.see("40/40")
        session.send("\r")
        session.expect(lambda: "q = close" in session.output)
        session.send("q\n")
        self.assertEqual(session.wait(), 0)
        self.assertEqual(len(self.log()), 1)

    def test_tiny_terminal(self):
        session = self.start(cols=10, rows=3)
        session.expect(lambda: "\x1b[?2026l" in session.output)
        session.size(1, 1)
        session.send("\x1b[B\x1b[6~")
        session.size(20, 4)
        session.send("\r")
        session.wait()
        self.assertEqual(len(self.log()), 1)
        self.assertNotIn("Traceback", session.output)

    def test_no_config_and_no_hosts(self):
        for args in (("-F", self.root + "/missing"),
                     ("-F", self.write("empty", "Host *\n"))):
            session = self.start(*args)
            session.expect(lambda: "Press Enter" in session.output)
            session.send("\n")
            self.assertEqual(session.wait(), 1)

    def test_signal_restores_terminal(self):
        session = self.start()
        session.see("40/40")
        os.kill(session.pid, signal.SIGTERM)
        self.assertEqual(session.wait(), 128 + signal.SIGTERM)
        self.assert_restored(session)


if __name__ == "__main__":
    unittest.main()
