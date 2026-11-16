#!/bin/sh
# Invoke from the unpacked release. Python 3.11+ must already be available.
set -eu
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 "$script_dir/install.py" "$@"
