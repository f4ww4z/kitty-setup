#!/usr/bin/env python3
"""Clickable SSH host picker for kitty. Hosts come from ~/.ssh/config."""
import argparse
import codecs
import glob
import json
import math
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import termios
import textwrap
import time
import tty
import unicodedata

__version__ = "1.0.0"
RECENT_SHOWN = 8
RECENT_KEPT = 100
ESC_DELAY = 0.03


# ---- SSH config -------------------------------------------------------------

def clean(text):
    """Strip control and format characters, so values cannot drive the terminal."""
    return "".join(c for c in str(text).replace("\t", " ")
                   if unicodedata.category(c) not in ("Cc", "Cf", "Cs"))


def tokens(value):
    """Split a config value: double quotes group words, "#" starts a comment."""
    out = []
    for token in re.findall(r'(?:"[^"]*"|[^\s"])+', value):
        if token.startswith("#"):
            break
        out.append(token.replace('"', ""))
    return out


def parse_config(path):
    """Return {alias: {key: value, "file": path}}; the first value wins, as in ssh."""
    hosts = {}

    def read(path, current, matched, stack):
        real = os.path.realpath(path)
        if real in stack or len(stack) > 16:
            return
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            return
        for line in lines:
            match = re.match(r"\s*([A-Za-z]+)(?:\s*=\s*|\s+)(.*)", line)
            if not match:
                continue
            key, raw = match.group(1).lower(), match.group(2).strip()
            values = tokens(raw)
            if not values:
                continue
            if key == "match":
                current, matched = [], True
            elif key == "host":
                matched = False
                current = [h for h in values
                           if not set(h) & set("*?!") and not h.startswith("-")
                           and h == clean(h)]
                for h in current:
                    hosts.setdefault(h, {"file": path})
            elif key == "include":
                if matched:
                    continue
                for pattern in values:
                    pattern = os.path.expanduser(pattern)
                    if not os.path.isabs(pattern):
                        pattern = os.path.join(os.path.expanduser("~/.ssh"), pattern)
                    for found in sorted(glob.glob(pattern)):
                        read(found, current, matched, stack + [real])
            else:
                # A command line keeps its quoting; other values are unquoted.
                value = raw if key == "proxycommand" else values[0]
                for h in current:
                    if key == "identityfile":
                        files = hosts[h].setdefault(key, [])
                        if value not in files:
                            files.append(value)
                    else:
                        hosts[h].setdefault(key, value)

    read(os.path.abspath(path), [], False, [])
    return hosts


def destination(name, options):
    user = options["user"] + "@" if "user" in options else ""
    host = options.get("hostname", name).replace("%h", name)
    port = options.get("port", "22")
    return clean(user + host + (":" + port if port != "22" else ""))


def resolve(name, options, config_args):
    """Details for one host from `ssh -G` (never connects), else parsed values."""
    values, identities = {}, []
    try:
        result = subprocess.run(
            ["ssh", "-G", *config_args, name], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2)
        if result.returncode == 0:
            for line in result.stdout.decode("utf-8", "replace").splitlines():
                key, _, value = line.partition(" ")
                if key == "identityfile":
                    identities.append(value)
                else:
                    values.setdefault(key, value)
    except (OSError, subprocess.SubprocessError):
        pass
    if "hostname" not in values:
        values = dict(options)
        values["hostname"] = options.get("hostname", name).replace("%h", name)
        identities = options.get("identityfile", [])
    # With none configured, ssh -G lists every default identity file.
    if len(identities) >= 3:
        identities = []
    detail = {
        "hostname": values["hostname"],
        "user": values.get("user", "(default)"),
        "port": values.get("port", "22"),
        "identity": ", ".join(i for i in identities if i.lower() != "none"),
    }
    for key in ("proxyjump", "proxycommand"):
        value = values.get(key, "")
        detail[key] = "" if value.lower() == "none" else value
    return {k: clean(v) for k, v in detail.items()}


# ---- Recent hosts -----------------------------------------------------------

def state_file():
    base = os.environ.get("XDG_STATE_HOME", "")
    if not os.path.isabs(base):
        base = os.path.expanduser("~/.local/state")
    return os.path.join(base, "kitty-ssh-recent.json")


def load_recent():
    """Return {name: unix time}, newest first. Time 0 means unknown."""
    try:
        with open(state_file(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        return {}
    if isinstance(data, list):  # old format: names only, newest first
        data = {n: 0 for n in data if isinstance(n, str)}
    if not isinstance(data, dict):
        return {}
    stamps = {n: t if isinstance(t, (int, float)) and 0 < t < math.inf else 0
              for n, t in data.items()}
    return dict(sorted(stamps.items(), key=lambda item: -item[1]))


def save_recent(name):
    old = load_recent()
    old.pop(name, None)
    recent = dict([(name, int(time.time())), *old.items()][:RECENT_KEPT])
    path = state_file()
    temp = None
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(recent, f)
        os.replace(temp, path)
    except OSError:  # history is optional; connecting matters more
        if temp and os.path.exists(temp):
            os.unlink(temp)


def ago(stamp, now):
    seconds = max(0, int(now - stamp))
    if seconds < 60:
        return "just now"
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{seconds // size}{unit} ago"


# ---- Input ------------------------------------------------------------------

CONTROL_KEYS = {"\r": "enter", "\n": "enter", "\x7f": "backspace",
                "\x08": "backspace", "\x10": "up", "\x0e": "down",
                "\x15": "clear", "\x03": "close"}
LETTER_KEYS = {"A": "up", "B": "down", "H": "home", "F": "end"}
TILDE_KEYS = {"1": "home", "7": "home", "4": "end", "8": "end",
              "5": "pgup", "6": "pgdn"}


class Decoder:
    """Turn raw terminal bytes into ("char", c), ("key", name) and
    ("mouse", button, column, row, pressed) events. Unknown sequences vanish."""

    def __init__(self):
        self.utf8 = codecs.getincrementaldecoder("utf-8")("ignore")
        self.buffer = ""

    @property
    def lone_escape(self):
        return self.buffer == "\x1b"

    def timeout(self):
        """Nothing followed a bare ESC, so it was the Esc key."""
        if not self.lone_escape:
            return []
        self.buffer = ""
        return [("key", "close")]

    def feed(self, data):
        self.buffer += self.utf8.decode(data)
        events = []
        while self.buffer:
            used, event = self._next(self.buffer)
            if not used:  # incomplete: wait for the rest
                break
            self.buffer = self.buffer[used:]
            if event:
                events.append(event)
        return events

    @staticmethod
    def _next(text):
        """Return (characters consumed, event or None)."""
        first = text[0]
        if first != "\x1b":
            if first in CONTROL_KEYS:
                return 1, ("key", CONTROL_KEYS[first])
            return 1, ("char", first) if first.isprintable() else None
        if len(text) == 1:
            return 0, None
        kind = text[1]
        if kind == "\x1b":
            return 1, ("key", "close")
        if kind == "[":
            match = re.match(r"\x1b\[([0-?]*)([ -/]*)", text)
            end = match.end()
            if end == len(text):
                return 0, None
            final = text[end]
            if not "@" <= final <= "~":
                return end, None  # broken off: reparse from here
            params = match.group(1)
            if final == "M" and not params:  # legacy mouse report, 3 more bytes
                return (end + 4, None) if len(text) >= end + 4 else (0, None)
            mouse = re.fullmatch(r"<(\d+);(\d+);(\d+)", params)
            if mouse and final in "Mm":
                button, x, y = map(int, mouse.groups())
                return end + 1, ("mouse", button, x - 1, y - 1, final == "M")
            key = None
            if final == "~":
                key = TILDE_KEYS.get(params)
            elif params in ("", "1"):
                key = LETTER_KEYS.get(final)
            return end + 1, ("key", key) if key else None
        if kind == "O":
            if len(text) < 3:
                return 0, None
            if text[2] < " ":
                return 2, None
            key = "enter" if text[2] == "M" else LETTER_KEYS.get(text[2])
            return 3, ("key", key) if key else None
        if kind in "]P_^":  # terminal replies, ended by BEL or ESC \
            end = re.compile(r"[\x00-\x1f]").search(text, 2)
            if not end:
                return 0, None
            if end.group() == "\x07":
                return end.end(), None
            if text.startswith("\x1b\\", end.start()):
                return end.start() + 2, None
            if end.group() == "\x1b" and end.end() == len(text):
                return 0, None
            return end.start(), None
        return 2, None  # Alt+key


# ---- Drawing ----------------------------------------------------------------

def rgb(colour, layer=38):
    return f"{layer};2;" + ";".join(str(int(colour[i:i + 2], 16)) for i in (0, 2, 4))


BLUE, YELLOW, RED = rgb("61afef"), rgb("e5c07b"), rgb("e06c75")
CYAN, GREEN, MAGENTA = rgb("2bbac5"), rgb("50fa7b"), rgb("d55fde")
ORANGE, OLIVE, TEXT = rgb("d19a66"), rgb("a9a97a"), rgb("abb2bf")
GREY, WHITE, DARK = rgb("7f848e"), rgb("ffffff"), rgb("33332f")
SELECTED = rgb("33332f", 48)
BOLD = "1;"


def char_width(char):
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in "WF" else 1


def cells(text):
    return sum(map(char_width, text))


def clip(text, width):
    if cells(text) <= width:
        return text
    out, used = "", 0
    for char in text:
        used += char_width(char)
        if used > width - 1:
            break
        out += char
    return out + "…" if width > 0 else ""


class Picker:
    """List state, event handling and frame drawing; no terminal I/O."""

    def __init__(self, hosts, stamps, lookup):
        recent = [n for n in stamps if n in hosts][:RECENT_SHOWN]
        self.hosts, self.stamps, self.recent = hosts, stamps, set(recent)
        self.names = recent + [n for n in hosts if n not in self.recent]
        self.search = {n: f"{n} {destination(n, hosts[n])}".casefold()
                       for n in self.names}
        self.lookup, self.cache = lookup, {}
        self.query, self.shown = "", self.names
        self.selected = self.offset = 0
        self.pressed = None
        self.resize(80, 24)

    def resize(self, cols, rows):
        self.cols, self.rows = cols, rows
        width = min(cols, max(88, cols * 55 // 100))
        height = min(rows, max(28, rows * 70 // 100))
        self.tiny = width < 24 or height < 6
        if self.tiny:
            self.box = (0, 0, cols, rows)
            self.split, self.divider = False, cols
            self.list_x, self.list_y = 0, 1
            self.list_w, self.list_h = cols, max(0, rows - 1)
        else:
            left, top = (cols - width) // 2, (rows - height) // 2
            self.box = (left, top, width, height)
            self.split = width >= 70
            self.divider = round(width * 0.47) if self.split else width - 1
            self.list_x, self.list_y = left + 1, top + 3
            self.list_w, self.list_h = self.divider - 1, height - 4
        self.pressed = None
        self.scroll_to_selected()

    def scroll_to_selected(self):
        page = max(1, self.list_h)
        self.selected = max(0, min(self.selected, len(self.shown) - 1))
        offset = min(self.offset, self.selected, max(0, len(self.shown) - page))
        self.offset = max(0, offset, self.selected - page + 1)

    def filter(self, query):
        words = query.casefold().split()
        self.query = query
        self.shown = [n for n in self.names
                      if all(w in self.search[n] for w in words)]
        self.selected = self.offset = 0

    def row_at(self, x, y):
        """Index into the shown hosts under a screen cell, or None."""
        row = y - self.list_y
        if (self.list_x <= x < self.list_x + self.list_w
                and 0 <= row < self.list_h and self.offset + row < len(self.shown)):
            return self.offset + row
        return None

    def handle(self, event):
        """Apply one event. Return ("connect", name), ("close",) or None."""
        if event[0] == "char":
            self.filter(self.query + event[1])
        elif event[0] == "mouse":
            return self.mouse(*event[1:])
        else:
            key = event[1]
            if key == "close":
                return ("close",)
            if key == "enter":
                return ("connect", self.shown[self.selected]) if self.shown else None
            if key == "backspace":
                self.filter(self.query[:-1])
            elif key == "clear":
                self.filter("")
            else:
                page = max(1, self.list_h)
                self.selected += {"up": -1, "down": 1, "pgup": -page,
                                  "pgdn": page, "home": -len(self.shown),
                                  "end": len(self.shown)}[key]
                self.scroll_to_selected()
        return None

    def mouse(self, button, x, y, down):
        button &= ~(4 | 8 | 16)  # ignore shift, alt, ctrl
        if button in (64, 65):  # wheel
            last = max(0, len(self.shown) - self.list_h)
            step = -3 if button == 64 else 3
            self.offset = max(0, min(self.offset + step, last))
            index = self.row_at(x, y)
            if index is None:
                index = max(self.offset, min(self.selected,
                                             self.offset + self.list_h - 1))
            self.selected = max(0, min(index, len(self.shown) - 1))
            return None
        index = self.row_at(x, y)
        if index is not None:
            self.selected = index
        if button == 0:
            target = None if index is None else (y, self.shown[index])
            if down:
                self.pressed = target
            else:
                pressed, self.pressed = self.pressed, None
                if target and target == pressed:
                    return ("connect", target[1])
        return None

    def details(self, name):
        if name not in self.cache:
            self.cache[name] = self.lookup(name, self.hosts[name])
        return self.cache[name]

    def render(self):
        out = ["\x1b[?2026h\x1b[0m\x1b[H\x1b[2J"]

        def put(x, y, text, style="", width=None):
            room = self.cols - x if width is None else min(width, self.cols - x)
            if 0 <= y < self.rows and x >= 0 and room > 0:
                out.append(f"\x1b[{y + 1};{x + 1}H\x1b[0;{style or '39'}m"
                           + clip(text, room))

        if not self.tiny:
            self.draw_frame(put)
        self.draw_search(put)
        self.draw_list(put)
        if self.split and self.shown:
            self.draw_details(put, self.shown[self.selected])
        out.append("\x1b[0m\x1b[?2026l")
        return "".join(out)

    def draw_frame(self, put):
        left, top, width, height = self.box
        bottom, right = top + height - 1, left + width - 1
        put(left, top, "╭" + "─" * (width - 2) + "╮", BLUE)
        put(left, bottom, "╰" + "─" * (width - 2) + "╯", BLUE)
        for y in range(top + 1, bottom):
            put(left, y, "│", BLUE)
            put(right, y, "│", BLUE)
            if self.split:
                put(left + self.divider, y, "│", BLUE)
        if self.split:
            put(left + self.divider, top, "┬", BLUE)
            put(left + self.divider, bottom, "┴", BLUE)
        for y, text, style in (
                (top, " Infrastructure Connection Directory ", BOLD + BLUE),
                (bottom, " click/enter connect · type filter · esc close ",
                 "2;" + GREY)):
            text = clip(text, width - 2)
            put(left + (width - cells(text)) // 2, y, text, style)

    def draw_search(self, put):
        count = f"{len(self.shown)}/{len(self.names)}"
        if self.tiny:
            x, y, end = 0, 0, self.cols
        else:
            x, y = self.list_x + 1, self.box[1] + 1
            end = self.box[0] + self.divider - 1
            put(x, y + 1, "─" * (end - x), BLUE)
        put(x, y, "🚀", width=end - x)
        put(x + 3, y, "Connect:", BOLD + YELLOW, end - x - 3)
        count_x = end - len(count)
        start = x + 12
        room = count_x - start - 2
        query = clean(self.query)
        while query and cells(query) > room:  # keep the end being typed
            query = query[1:]
        if start < self.cols:
            put(start, y, query, WHITE, max(0, room))
            put(start + cells(query), y, "█", TEXT, end - start - cells(query))
        if count_x > start:
            put(count_x, y, count, OLIVE)

    def draw_list(self, put):
        x, width = self.list_x, self.list_w
        overflow = len(self.shown) > self.list_h
        inner = width - 1  # the last column is the scrollbar
        if not self.shown:
            put(x + 2, self.list_y, "no matches", GREY, inner - 2)
        visible = self.shown[self.offset:self.offset + self.list_h]
        for row, name in enumerate(visible):
            y = self.list_y + row
            chosen = self.offset + row == self.selected
            back = ";" + SELECTED if chosen else ""
            if chosen:
                put(x, y, " " * inner, SELECTED, inner)
                put(x, y, "▶", RED + back, inner)
            else:
                put(x, y, "▌", DARK, inner)
            star = 2 if name in self.recent else 0
            label = clip(name, inner - 2 - star)
            put(x + 2, y, label, (BOLD + WHITE if chosen else TEXT) + back,
                inner - 2)
            if star:
                put(x + 3 + cells(label), y, "★", YELLOW + back,
                    inner - 3 - cells(label))
        if overflow and self.list_h > 0:
            total = len(self.shown)
            thumb = max(1, self.list_h * self.list_h // total)
            start = round(self.offset * (self.list_h - thumb) / (total - self.list_h))
            for row in range(self.list_h):
                on = start <= row < start + thumb
                put(x + width - 1, self.list_y + row, "┃" if on else "│",
                    BLUE if on else DARK, 1)

    def draw_details(self, put, name):
        left, top, width, height = self.box
        x = left + self.divider + 3
        room = left + width - 2 - x
        bottom = top + height - 1
        detail = self.details(name)
        y = top + 2

        def line(*parts):
            nonlocal y
            if y < bottom:
                for column, text, style in parts:
                    put(x + column, y, text, style, room - column)
            y += 1

        def rule():
            line((0, "─" * room, GREY))

        def field(icon, label, value, colour):
            line((0, icon, ""), (3, label, BOLD + colour), (16, " : ", GREY),
                 (19, value, TEXT))

        line((0, "Configuration Metadata for:", TEXT))
        line((0, "🏷️", ""), (4, clean(name), BOLD + CYAN))
        rule()
        field("🌐", "Remote IP/DNS", detail["hostname"], BLUE)
        field("👤", "Connect As", detail["user"], GREEN)
        field("🔌", "Target Port", detail["port"], MAGENTA)
        rule()
        before = y
        if detail["identity"]:
            field("🔑", "Identity", detail["identity"], YELLOW)
        if detail["proxyjump"]:
            field("🔀", "Jump Host", detail["proxyjump"], CYAN)
        if detail["proxycommand"]:
            wrapped = textwrap.wrap(detail["proxycommand"], max(1, room - 19),
                                    max_lines=3, placeholder="…")
            for index, part in enumerate(wrapped):
                if index:
                    line((19, part, TEXT))
                else:
                    field("🚇", "Proxy", part, ORANGE)
        if self.stamps.get(name):
            field("🕒", "Last Used", ago(self.stamps[name], time.time()), BLUE)
        source = self.hosts[name].get("file")
        if source:
            home = os.path.expanduser("~")
            if source.startswith(home + os.sep):
                source = "~" + source[len(home):]
            source = clean(source)
            if cells(source) > room - 19:  # keep the file name visible
                while source and cells(source) > room - 20:
                    source = source[1:]
                source = "…" + source
            field("📄", "Defined In", source, GREY)
        if y > before:
            rule()
        line((0, "$ ssh " + clean(name), GREEN))


# ---- Terminal ---------------------------------------------------------------

ENTER_SCREEN = "\x1b[?1049h\x1b[?25l\x1b[?7l\x1b[?1003h\x1b[?1006h"
LEAVE_SCREEN = "\x1b[?1006l\x1b[?1003l\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l"


def write_all(fd, text):
    data = text.encode("utf-8", "replace")
    while data:
        data = data[os.write(fd, data):]


def terminal_size(fd):
    cols, rows = os.get_terminal_size(fd)
    return (cols or 80), (rows or 24)


def event_loop(picker, fd_in, fd_out, wake):
    decoder, last = Decoder(), None
    picker.resize(*terminal_size(fd_out))
    while True:
        frame = picker.render()
        if frame != last:
            write_all(fd_out, frame)
            last = frame
        ready = select.select([fd_in, wake], [], [],
                              ESC_DELAY if decoder.lone_escape else None)[0]
        events = [] if ready else decoder.timeout()
        if wake in ready:
            os.read(wake, 1024)
            picker.resize(*terminal_size(fd_out))
            last = None
        if fd_in in ready:
            data = os.read(fd_in, 4096)
            if not data:
                return None
            events = decoder.feed(data)
        for event in events:
            action = picker.handle(event)
            if action:
                return action[1] if action[0] == "connect" else None


def pick(picker):
    """Run the full-screen picker; return a host name, or None if closed."""
    fd_in, fd_out = sys.stdin.fileno(), sys.stdout.fileno()
    saved = termios.tcgetattr(fd_in)
    wake_read, wake_write = os.pipe()
    os.set_blocking(wake_write, False)

    def stop(number, _frame):
        raise SystemExit(128 + number)

    handlers = {s: signal.signal(s, h) for s, h in (
        (signal.SIGWINCH, lambda *_: None),
        (signal.SIGTERM, stop), (signal.SIGHUP, stop))}
    old_wake = signal.set_wakeup_fd(wake_write)
    try:
        tty.setcbreak(fd_in)
        mode = termios.tcgetattr(fd_in)
        mode[3] &= ~termios.ISIG  # read ctrl+c as a key
        termios.tcsetattr(fd_in, termios.TCSANOW, mode)
        write_all(fd_out, ENTER_SCREEN)
        return event_loop(picker, fd_in, fd_out, wake_read)
    finally:
        try:
            write_all(fd_out, LEAVE_SCREEN)
            time.sleep(0.03)  # let in-flight mouse reports arrive, then drop them
            termios.tcsetattr(fd_in, termios.TCSAFLUSH, saved)
        except (OSError, termios.error):
            pass  # the terminal is already gone
        signal.set_wakeup_fd(old_wake)
        for number, handler in handlers.items():
            signal.signal(number, handler)
        os.close(wake_read)
        os.close(wake_write)


def set_title(title):
    print(f"\033]2;{clean(title)}\a", end="", flush=True)


def wait_for_enter(message):
    try:
        input(f"{message} Press Enter to close. ")
    except (EOFError, KeyboardInterrupt):
        pass


def connect(name, config_args):
    save_recent(name)
    in_kitty = os.environ.get("KITTY_WINDOW_ID") and shutil.which("kitten")
    command = ["kitten", "ssh"] if in_kitty else ["ssh"]
    while True:
        set_title(name)
        try:
            code = subprocess.call([*command, *config_args, name])
        except KeyboardInterrupt:
            return
        except OSError as error:
            wait_for_enter(f"Cannot run {command[0]}: {error.strerror}.")
            return
        if code != 255:  # 255 = ssh itself failed or the link dropped
            return
        try:
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
            if input(f"\n{name}: disconnected. Enter = reconnect, q = close: ").strip():
                return
        except (EOFError, KeyboardInterrupt, termios.error):
            return


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="ssh_picker.py",
        description="Clickable picker for the hosts in your SSH config.")
    parser.add_argument("-F", metavar="FILE", dest="config",
                        help="use this SSH config instead of ~/.ssh/config")
    parser.add_argument("--list", action="store_true",
                        help="print the hosts and exit")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)

    path = os.path.expanduser(args.config or "~/.ssh/config")
    config_args = ["-F", path] if args.config else []
    hosts = parse_config(path)
    if not hosts:
        message = (f"No hosts found in {path}." if os.path.isfile(path)
                   else f"No SSH config at {path}.")
        if args.list:
            print(message, file=sys.stderr)
        else:
            wait_for_enter(message)
        return 1
    if args.list:
        for name, options in hosts.items():
            print(name, destination(name, options))
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("ssh_picker.py needs a terminal; try --list.", file=sys.stderr)
        return 1
    set_title("SSH")
    picker = Picker(hosts, load_recent(),
                    lambda name, options: resolve(name, options, config_args))
    name = pick(picker)
    if name:
        connect(name, config_args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
