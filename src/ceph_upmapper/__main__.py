import pkgutil, sys
from . import speed, status, upmap

COMPLETION_HELP = """usage: ceph-upmapper completion bash|zsh

Prints the shell completion script. To install it:
  bash: add to ~/.bashrc:                 eval "$(ceph-upmapper completion bash)"
  zsh:  add to ~/.zshrc, after compinit:  eval "$(ceph-upmapper completion zsh)"
"""


def completion(args):
    if args in (["bash"], ["zsh"]):
        name = {"bash": "ceph-upmapper.bash", "zsh": "_ceph-upmapper"}[args[0]]
        sys.stdout.write(pkgutil.get_data(__package__, "completions/" + name).decode())   # also works in the zip file
    elif args in (["-h"], ["--help"]):
        print(COMPLETION_HELP, end="")
    else:
        sys.stderr.write(COMPLETION_HELP)
        sys.exit(2)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["recovery-status"]:
        status.main(argv[1:])
    elif argv[:1] == ["recovery-speed"]:
        speed.main(argv[1:])
    elif argv[:1] == ["completion"]:
        completion(argv[1:])
    else:
        upmap.main(argv)


if __name__ == "__main__":
    main()
