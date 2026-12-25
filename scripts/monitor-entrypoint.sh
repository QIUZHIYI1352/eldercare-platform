#!/bin/sh
set -eu
set -- python monitor.py --source "${MONITOR_SOURCE:-0}" --headless
if [ "${MONITOR_SAVE:-false}" = "true" ]; then
    set -- "$@" --save
fi
if [ -n "${MONITOR_PROCESS:-}" ]; then
    set -- "$@" --process "$MONITOR_PROCESS"
fi
exec "$@"
