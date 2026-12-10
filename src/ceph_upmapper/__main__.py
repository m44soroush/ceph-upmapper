import sys
from . import speed, status, upmap


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["recovery-status"]:
        status.main(argv[1:])
    elif argv[:1] == ["recovery-speed"]:
        speed.main(argv[1:])
    else:
        upmap.main(argv)


if __name__ == "__main__":
    main()
