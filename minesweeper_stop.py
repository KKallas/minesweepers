#!/usr/bin/env python3
"""Stop the shared-state Minesweeper server.

Inputs: None.

Process: Reads pid from .imp/minesweeper_server.pid and sends SIGTERM.
If the process doesn't exist, cleans up the stale pid file.

Output: Prints whether the server was stopped or was already gone."""

import os
import signal
import sys
import time
from pathlib import Path

SCRIPT_ROOT = Path(__file__).resolve().parent          # /…/minesweepers/
IMP_ROOT = SCRIPT_ROOT / "Imp"                         # /…/minesweepers/Imp/
PID_FILE = IMP_ROOT / ".imp" / "minesweeper_server.pid"
META_FILE = IMP_ROOT / ".imp" / "minesweeper_server.json"


def main() -> int:
    if not PID_FILE.exists():
        print("No Minesweeper server running (no pid file).")
        return 0

    try:
        pid = int(PID_FILE.read_text().strip())
    except (ValueError, OSError) as exc:
        print(f"Bad pid file: {exc}", file=sys.stderr)
        PID_FILE.unlink(missing_ok=True)
        return 1

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        print(f"Process {pid} already gone — cleaning pid file.")
        PID_FILE.unlink(missing_ok=True)
        META_FILE.unlink(missing_ok=True)
        return 0
    except PermissionError as exc:
        print(f"Cannot signal pid {pid}: {exc}", file=sys.stderr)
        return 1

    # Wait briefly for graceful shutdown
    for _ in range(20):
        time.sleep(0.1)
        try:
            os.kill(pid, 0)  # still alive?
        except ProcessLookupError:
            break
    else:
        # Force kill if still alive
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    PID_FILE.unlink(missing_ok=True)
    META_FILE.unlink(missing_ok=True)
    print(f"Minesweeper server (pid {pid}) stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
