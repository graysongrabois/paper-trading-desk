#!/usr/bin/env bash
# Sandbox runner. It starts STOPPED and trades only after you press Start in the Operator Console.
# First time: ./scripts/start_sandbox.sh --dry-run   (decisions and logs only, no orders)
cd "$(dirname "$0")/.."
# caffeinate keeps a Mac awake; it does not exist on the Linux server (the cockpit's Set up a session died there with "exec: caffeinate: not found")
if command -v caffeinate >/dev/null 2>&1; then
  exec caffeinate -i .venv/bin/python -m aise.live.runner "$@"
fi
exec .venv/bin/python -m aise.live.runner "$@"
