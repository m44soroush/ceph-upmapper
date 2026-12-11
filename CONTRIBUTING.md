# Contributing

Issues and pull requests are welcome.

- **A bug:** add the command you ran, its output (with `-v` if it changes the cluster), and `ceph versions`.
- **An idea:** open an issue first, so we can agree on it before you write code.

## Build and test

```bash
./build.sh                                               # writes dist/ceph-upmapper
for t in tests/test_*.py; do python3 -B "$t" || exit 1; done
```

The tests use a fake cluster and need no Ceph. CI runs them on Python 3.9 to 3.13.

To test on a real cluster, [lab/multi.sh](lab/multi.sh) starts a throw-away Ceph with 6 OSDs in one container, all
in RAM. [lab/try.sh](lab/try.sh) starts it with PG moves already running; `lab/try.sh shell` opens a shell there. [lab/demo.sh](lab/demo.sh) records the demo GIFs in `docs/demo/` on that lab.

## Rules for the code

- Only the Python standard library, Python 3.9 or newer.
- A command that changes the cluster shows a plan first and changes nothing without `--apply`.
- New behavior gets a test in `tests/`, and a line in [CHANGELOG.md](CHANGELOG.md).
