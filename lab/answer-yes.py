#!/usr/bin/env python3
"""For the demo recordings: runs a command in a terminal and answers each "[y/N]" question with y after a short
pause, the way a person would. The output is the command's own.   lab/answer-yes.py COMMAND [ARGS...]"""
import os, pty, re, sys, threading

tail = b""


def read(fd):
    global tail
    data = os.read(fd, 4096)
    tail = (tail + data)[-16:]
    if re.search(rb"\[y/N\](\x1b\[0m)? $", tail):     # the question may be colored
        tail = b""
        threading.Timer(1.5, os.write, (fd, b"y\r")).start()
    return data


sys.exit(os.waitstatus_to_exitcode(pty.spawn(sys.argv[1:], read)))
