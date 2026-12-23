#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ -x .venv/bin/python ]; then
    python=.venv/bin/python
elif [ -x runtime/bin/python3 ]; then
    python=runtime/bin/python3
elif [ -n "${SHUTTLE_PYTHON:-}" ]; then
    python=$SHUTTLE_PYTHON
else
    python=''
    for candidate in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 python3.12 python3.11 python3.10; do
        if "$candidate" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
            python=$candidate
            break
        fi
    done
    if [ -z "$python" ]; then
        printf '%s\n' 'Python 3.10+ required. Install Python 3.12 or set SHUTTLE_PYTHON.' >&2
        exit 1
    fi
fi
exec "$python" -I -X utf8 launch.py "$@"
