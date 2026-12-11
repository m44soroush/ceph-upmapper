#!/usr/bin/env python3
"""The one-file build (as build.sh makes it): --version and -h work, every subcommand is listed.
Run: python3 tests/test_cli.py"""
import os, subprocess, sys, tempfile, zipapp

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from ceph_upmapper import NAME, __version__

failed = False
def check(name, ok, info=""):
    global failed
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "\n" + info))
    failed |= not ok

with tempfile.TemporaryDirectory() as d:
    exe = os.path.join(d, NAME)
    zipapp.create_archive(os.path.join(HERE, "..", "src"), exe, "/usr/bin/env python3", "ceph_upmapper.__main__:main",
                          filter=lambda p: "__pycache__" not in p.parts, compressed=True)
    run = lambda *a: subprocess.run([sys.executable, exe, *a], capture_output=True, text=True)
    r = run("--version")
    check("--version prints the name and version", r.stdout.strip() == f"{NAME} {__version__}", r.stdout + r.stderr)
    r = run("-h")
    cmds = "check keep cancel-backfill remap snapshot restore drain balance remove recovery-status recovery-speed completion".split()
    check("-h lists every subcommand", r.returncode == 0 and all(c in r.stdout for c in cmds), r.stdout + r.stderr)
    helps = [run(c, "-h").stdout for c in cmds]
    check("no help text shows a raw {NAME} (a help string that is not an f-string)", not any("{NAME}" in h for h in helps))
    r = run("recovery-status", "-h")
    check("recovery-status -h is its own help", r.returncode == 0 and f"{NAME} recovery-status" in r.stdout, r.stdout + r.stderr)
    r, z = run("completion", "bash"), run("completion", "zsh")
    check("completion bash|zsh prints the scripts from inside the file",
          "complete -F _ceph_upmapper ceph-upmapper" in r.stdout and z.stdout.startswith("#compdef"), r.stderr + z.stderr)
    ini = os.path.join(tempfile.mkdtemp(), "speed.ini")
    open(ini, "w").write("[setup]\nsleep = 1\n[setup:nvme]\nsleep = 2\n")
    b = subprocess.run(["bash", "-c", r.stdout + '\nCOMP_WORDS=(ceph-upmapper recovery-speed s); COMP_CWORD=2; _ceph_upmapper; echo "${COMPREPLY[*]}"'],
                       capture_output=True, text=True, env={**os.environ, "CEPH_UPMAPPER_SPEED": ini})
    check("bash: recovery-speed completes the modes and profiles, not the class sections",
          b.stdout.split() == ["set", "setup", "show", "slow"], b.stdout + b.stderr)
    check("completion with a wrong or no shell is an error", run("completion", "fish").returncode == 2 == run("completion").returncode)
sys.exit(1 if failed else 0)
