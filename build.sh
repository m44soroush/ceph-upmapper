#!/bin/sh
# Builds dist/ceph-upmapper: one runnable file, needs only python3 >= 3.9 and the ceph CLI.
set -e
cd "$(dirname "$0")"
find src -name __pycache__ -exec rm -rf {} +
rm -rf dist && mkdir dist
python3 -m zipapp src -m 'ceph_upmapper.__main__:main' -p '/usr/bin/env python3' -c -o dist/ceph-upmapper
