#!/usr/bin/env python3
"""Runs a terminal program, typing keys as things appear on its screen, and waits for it to end.

drive_tui.py SECONDS [PATTERN KEYS]... -- COMMAND...

Each step waits for a regular expression to match the screen, whose rows are joined by newlines, and
then types KEYS. Every step gets SECONDS. Prints the screen each step matched. Exits with the
command's status, or 124 if a step or the ending takes too long.
"""
import codecs
import fcntl
import os
import pty
import re
import select
import struct
import sys
import termios
import time

ROWS, COLS = 40, 120
TOKEN = re.compile(r"\x1b\[([0-9;:?<>=]*)[ -/]*([@-~])|\x1b[\]P_^X].*?(?:\x07|\x1b\\)|\x1b[ -/]*[0-~]|[\x00-\x1f\x7f]|[^\x00-\x1f\x7f]", re.S)
# The start of a sequence whose end has not arrived.
PARTIAL = re.compile(r"\x1b(?:\[[0-9;:?<>=]*[ -/]*|[\]P_^X](?:(?!\x07|\x1b\\).)*|[ -/]*)?\Z", re.S)


class Screen:
    """Just enough of a terminal to know which character is where."""

    def __init__(self):
        self.cells = [[" "] * COLS for _ in range(ROWS)]
        self.row = self.col = 0
        self.rest = ""

    def feed(self, text):
        text = self.rest + text
        partial = PARTIAL.search(text)
        self.rest = text[partial.start():] if partial else ""
        for m in TOKEN.finditer(text[:partial.start()] if partial else text):
            if m[2]:
                self.control(m[1], m[2])
            elif m[0] == "\r":
                self.col = 0
            elif m[0] == "\n":
                self.row = min(self.row + 1, ROWS - 1)
            elif m[0] == "\b":
                self.col = max(self.col - 1, 0)
            elif m[0] >= " " and m[0] != "\x7f":
                if self.col < COLS:
                    self.cells[self.row][self.col] = m[0]
                self.col += 1

    def control(self, args, final):
        if args[:1] in ("?", "<", ">", "="):
            return
        n = [int(a) if a.isdigit() else 0 for a in args.split(";")]
        one = max(n[0], 1)
        if final in "Hf":
            self.row, self.col = one - 1, max(n[1] if len(n) > 1 else 1, 1) - 1
        elif final == "A":
            self.row -= one
        elif final == "B":
            self.row += one
        elif final == "C":
            self.col += one
        elif final == "D":
            self.col -= one
        elif final == "G":
            self.col = one - 1
        elif final == "d":
            self.row = one - 1
        elif final == "X":
            self.blank(self.row, self.col, self.col + one)
        elif final == "K":
            self.blank(self.row, 0 if n[0] else self.col, self.col + 1 if n[0] == 1 else COLS)
        elif final == "J":
            for r in range(ROWS):
                if n[0] >= 2 or (r > self.row) == (n[0] == 0) and r != self.row:
                    self.blank(r, 0, COLS)
            if n[0] < 2:
                self.control(args, "K")
        self.row, self.col = min(max(self.row, 0), ROWS - 1), max(self.col, 0)

    def blank(self, row, start, end):
        for c in range(start, min(end, COLS)):
            self.cells[row][c] = " "

    def text(self):
        return "\n".join("".join(row).rstrip() for row in self.cells)


split = sys.argv.index("--")
limit, steps, command = float(sys.argv[1]), sys.argv[2:split], sys.argv[split + 1:]
steps = list(zip(steps[::2], steps[1::2]))
pid, terminal = pty.fork()
if pid == 0:
    os.environ["TERM"] = "xterm-256color"
    os.execvp(command[0], command)
fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
screen = Screen()
decoder = codecs.getincrementaldecoder("utf-8")("replace")


def pump(seconds):
    """Shows what the program writes in this time; false once it has ended."""
    until = time.time() + seconds
    while (left := until - time.time()) > 0:
        if select.select([terminal], [], [], left)[0]:
            try:
                screen.feed(decoder.decode(os.read(terminal, 65536)))
            except OSError:
                return False
    return True


def wait(done):
    deadline = time.time() + limit
    while not done():
        if not pump(0.05):
            return False
        if time.time() > deadline:
            print("timed out at this screen:", screen.text(), sep="\n")
            os.kill(pid, 9)
            sys.exit(124)
    return True


for pattern, keys in steps:
    if not wait(lambda: re.search(pattern, screen.text())):
        print("ended while waiting for", pattern, screen.text(), sep="\n")
        break
    print("=== saw", pattern, screen.text(), sep="\n")
    for key in keys:
        os.write(terminal, key.encode())
        pump(0.3)
else:
    wait(lambda: False)
sys.exit(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))
