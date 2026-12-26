"""Independent audit of a sandbox run. Read-only on the run log.

    .venv/bin/python scripts/audit_run.py <run_id> [--no-broker] [--no-bars]

Writes logs/<run_id>/audit.json and audit.md. Exit code 1 if any finding is critical, 2 if the log is missing.
"""
import sys

from aise.auditor import main

if __name__ == "__main__":
    sys.exit(main())
